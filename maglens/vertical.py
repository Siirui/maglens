"""Read vertical Japanese: the columns of a page, one at a time. Offline, no model, macOS only; needs numpy
(on the machine that translates and exports only, like maglens.spreads).

Apple's text recognition (see maglens.boxfix) reads the lines of a page that run from left to right. Text
set from top to bottom it leaves out where the columns stand close together, as body text does; a column
that stands by itself it reads. So the columns are found in the page picture (find_columns) and shown to
it one at a time: first all of them in one picture, each laid out as a line from left to right, one letter
after the other (reflow); then, each column that did not come out as words of the page, by itself in the
middle of an empty picture (alone).

What comes out are lines as the helper gives them ({"bbox", "text", "conf"}, and "v": 1), kept in
<data_dir>/ocr/vert_<issue>.jsonl (boxfix.lines_file) beside the lines the helper read from the whole
pages. maglens.boxfix gives them to the blocks by their text. A column that could not be read comes too
where it stands beside one that was, without text: the helper reports a line it cannot make out as well,
and what was seen and not read is what keeps a box from being drawn in past the last letters of a paragraph.
"""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from . import render

WIDTH = 2400            # the page picture the columns are looked for in (as maglens.boxfix.OCR_WIDTH)
HALF = 2                # ... at half its size
BLOCK = 24              # the paper's shade is taken from squares of this many (half size) pixels
CONTRAST = 60           # ink: this much darker than the paper around it (lighter, on dark paper)
SMALL, LARGE = (5, 22), (23, 48)    # a column's width in half size pixels: letters of 10 to 96 pixels
MAX_PIECES = 6000       # more parts than this in a page: a pattern, a photo; nothing to tell letters by
MAX_COLUMNS = 400       # more columns than this in a page are not all text (the most a page of this library
                        # has is 274): the tallest are read, and the page is one that was not read to the end
PER_PICTURE = 25        # columns laid out in one picture (fewer are read better, more are faster)


class Stuck(RuntimeError):
    """The helper is of no use: it gives nothing back, page after page, not even for the page as it is."""


# ---------------------------------------------------------------------------------- page -> columns
def ink_mask(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """-> (where the ink is, where the paper is dark), both shaped like `gray` (0-255, half size)."""
    h, w = gray.shape
    hh, ww = -(-h // BLOCK) * BLOCK, -(-w // BLOCK) * BLOCK
    pad = np.pad(gray, ((0, hh - h), (0, ww - w)), mode="edge")
    sq = pad.reshape(hh // BLOCK, BLOCK, ww // BLOCK, BLOCK).transpose(0, 2, 1, 3).reshape(hh // BLOCK, ww // BLOCK, -1)
    paper = np.repeat(np.repeat(np.median(sq, axis=2), BLOCK, axis=0), BLOCK, axis=1)[:h, :w]
    dark = paper < 128
    return np.where(dark, gray - paper, paper - gray) > CONTRAST, dark


def _smear(mask: np.ndarray, k: int) -> np.ndarray:
    """Every ink pixel drawn out `k` pixels up and down: the letters of a column run into one another."""
    c = np.cumsum(np.pad(mask, ((k + 1, k), (0, 0))).astype(np.int32), axis=0)
    return (c[2 * k + 1:] - c[:-(2 * k + 1)]) > 0


def _find(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _parts(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    """The boxes (x0, y0, x1, y1; the far edges not included) of the parts of a mask that hang together."""
    h = mask.shape[0]
    d = np.diff(np.pad(mask, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    ys, xs = np.nonzero(d == 1)                 # where a run of ink starts in its row ...
    xe = np.nonzero(d == -1)[1]                 # ... and ends (in the same order: row by row, left to right)
    n = len(ys)
    if not n:
        return []
    first = np.searchsorted(ys, np.arange(h + 2)).tolist()
    s, e = xs.tolist(), xe.tolist()
    parent = list(range(n))
    for y in range(h - 1):                      # runs of one row and the next that touch (corners too)
        i, j, i1, j1 = first[y], first[y + 1], first[y + 1], first[y + 2]
        while i < i1 and j < j1:
            if s[j] <= e[i] and e[j] >= s[i]:
                a, b = _find(parent, i), _find(parent, j)
                if a != b:
                    parent[b] = a
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    root = np.fromiter((_find(parent, i) for i in range(n)), dtype=np.int64, count=n)
    ids, inv = np.unique(root, return_inverse=True)
    x0 = np.full(len(ids), 1 << 30, dtype=np.int64)
    y0 = np.full(len(ids), 1 << 30, dtype=np.int64)
    x1 = np.zeros(len(ids), dtype=np.int64)
    y1 = np.zeros(len(ids), dtype=np.int64)
    np.minimum.at(x0, inv, xs)
    np.maximum.at(x1, inv, xe)
    np.minimum.at(y0, inv, ys)
    np.maximum.at(y1, inv, ys + 1)
    return list(zip(x0.tolist(), y0.tolist(), x1.tolist(), y1.tolist()))


def _join(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """Pieces of one column put together: one above the other, no further apart than a letter and a bit
    (after a comma or a full stop a column has a gap of nearly a letter)."""
    boxes = sorted(boxes)
    parent = list(range(len(boxes)))
    for i, a in enumerate(boxes):
        aw = a[2] - a[0]
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            if b[0] >= a[2]:
                break                   # sorted by their left edge: none of the rest is above or below it
            bw = b[2] - b[0]
            if min(a[2], b[2]) - max(a[0], b[0]) < 0.6 * min(aw, bw) or max(aw, bw) > 1.7 * min(aw, bw):
                continue
            if max(a[1], b[1]) - min(a[3], b[3]) <= 1.25 * max(aw, bw):
                parent[_find(parent, j)] = _find(parent, i)
    out: dict[int, list[int]] = {}
    for i, b in enumerate(boxes):
        o = out.setdefault(_find(parent, i), list(b))
        o[0], o[1], o[2], o[3] = min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])
    return [tuple(o) for o in out.values()]


def _beside(a, b) -> bool:
    """Whether two columns stand next to each other: no further apart than a column and a bit, and side by
    side for half the height of the shorter one."""
    gap = max(a[0] - b[2], b[0] - a[2])
    return (0 < gap <= 1.3 * max(a[2] - a[0], b[2] - b[0])
            and min(a[3], b[3]) - max(a[1], b[1]) >= 0.5 * min(a[3] - a[1], b[3] - b[1]))


def _after(s, c) -> bool:
    """Whether `s`, shorter than the column `c`, stands where the column after it begins: next to it on the
    left, as wide, and as high up (text set from top to bottom runs on to the left)."""
    cw = c[2] - c[0]
    return (0 < c[0] - s[2] <= 1.3 * cw and abs(s[1] - c[1]) <= 0.6 * cw
            and 0.5 * cw <= s[2] - s[0] <= 1.4 * cw and s[3] - s[1] < c[3] - c[1])


def _under(s, boxes) -> bool:
    """Whether something stands right under `s` in its column, no further down than three letters."""
    sw = s[2] - s[0]
    return any(min(s[2], b[2]) - max(s[0], b[0]) >= 0.5 * min(sw, b[2] - b[0]) and 0 <= b[1] - s[3] <= 3 * sw
               for b in boxes)


def find_columns(gray: np.ndarray, taken=()) -> tuple[list[dict], bool]:
    """The columns of vertical text in a page (grey, at half size) -> ([{"box": (x0, y0, x1, y1) in pixels
    of `gray`, "dark": on dark paper}], from right to left; whether these are all there are: not when
    there was too much on the page to look through, see MAX_PIECES and MAX_COLUMNS). `taken`: boxes (as
    shares of the page) of the lines that have been read already; what lies in them is not looked at.
    With "short": True, what is too short to be a column by itself (a letter or two) and stands right
    after one with nothing under it: the end of a paragraph. Nothing to read it by; where it is, is worth
    knowing. (With the rest of a column under it, it is that column's head: the name of who speaks, a
    number; the paragraph before it ended in the column before.)"""
    h, w = gray.shape
    ink, dark = ink_mask(gray.astype(np.float32))
    for x0, y0, x1, y1 in taken:
        ink[max(0, int(y0 * h) - 1):int(y1 * h) + 2, max(0, int(x0 * w) - 1):int(x1 * w) + 2] = False
    read = [(x0 * w, y0 * h, x1 * w, y1 * h) for x0, y0, x1, y1 in taken]
    out, whole = [], True
    for k, (lo, hi) in ((4, SMALL), (9, LARGE)):        # large letters have wider gaps: a longer smear
        pieces = []
        for x0, y0, x1, y1 in _parts(_smear(ink, k)):
            y0, y1 = min(y0 + k, h), max(y1 - k, 0)     # (the smear made it 2k taller)
            if lo <= x1 - x0 <= hi and y1 - y0 >= 0.5 * (x1 - x0):
                pieces.append((x0, y0, x1, y1))
        if len(pieces) > MAX_PIECES:
            whole = False
            continue
        cols, short = [], []
        joined = _join(pieces)
        for x0, y0, x1, y1 in joined:
            bw, bh = x1 - x0, y1 - y0
            if not (lo <= bw <= hi and bh >= 0.7 * bw):
                continue
            part = ink[y0:y1, x0:x1]
            if not (0.06 <= part.mean() <= 0.6 and part.any(axis=1).mean() >= 0.5):
                continue                # a rule, a frame, a strip of a photo
            col = {"box": (x0, y0, x1, y1), "dark": bool(dark[y0:y1, x0:x1].mean() > 0.5)}
            (cols if bh >= max(2.6 * bw, 28) else short).append(col)        # three letters tall, or not
        out += cols + [{**s, "short": True} for s in short
                       if any(_after(s["box"], c["box"]) for c in cols) and not _under(s["box"], joined + read)]
    cols = [c for c in out if not c.get("short")]
    if len(cols) > MAX_COLUMNS:
        keep = {id(c) for c in sorted(cols, key=lambda c: c["box"][1] - c["box"][3])[:MAX_COLUMNS]}
        out, whole = [c for c in out if c.get("short") or id(c) in keep], False
    out.sort(key=lambda c: (-c["box"][0], c["box"][1]))
    return out, whole


# ------------------------------------------------------------------------------ columns -> pictures
def _pitch(profile: np.ndarray, width: int) -> int:
    """How far apart the letters of a column are (about as far as the column is wide), from how much ink
    each of its rows holds."""
    p = profile.astype(np.float32) - profile.mean()
    lo, hi = max(3, int(width * 0.8)), min(len(p) - 1, int(width * 1.9))
    if hi <= lo:
        return max(3, int(width * 1.15))
    ac = np.correlate(p, p, "full")[len(p) - 1:]
    return lo + int(np.argmax(ac[lo:hi + 1]))


def _cells(rows: np.ndarray, pitch: int) -> list[tuple[int, int]]:
    """A column cut into its letters: every `pitch` rows, at a row without ink if there is one close by."""
    ys = np.nonzero(rows)[0]
    if not len(ys):
        return []
    top, end = int(ys[0]), int(ys[-1]) + 1
    cuts, y = [top], top
    while y + pitch < end - pitch * 0.4:
        want = y + pitch
        near = [c for c in range(want - pitch // 4, want + pitch // 4 + 1) if 0 < c < len(rows) and not rows[c]]
        y = min(near, key=lambda c: abs(c - want)) if near else want
        cuts.append(y)
    cuts.append(end)
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if b > a]


def _strip(page: Image.Image, col: dict, pad: int = 3) -> Image.Image:
    """The column as it is in the page picture, dark letters on white."""
    x0, y0, x1, y1 = (v * HALF for v in col["box"])
    im = page.crop((max(0, x0 - pad), max(0, y0 - pad), min(page.width, x1 + pad), min(page.height, y1 + pad))).convert("L")
    return Image.eval(im, lambda v: 255 - v) if col["dark"] else im


def reflow(page: Image.Image, ink: np.ndarray, cols: list[dict]) -> tuple[Image.Image, list[tuple[int, int, int]]]:
    """These columns in one picture, each as a line from left to right -> (picture, [(column, y0, y1)])."""
    lines = []
    for n, col in enumerate(cols):
        x0, y0, x1, y1 = col["box"]
        part = ink[y0:y1, x0:x1]
        cells = _cells(part.any(axis=1), _pitch(part.sum(axis=1), x1 - x0))
        if not cells:
            continue
        strip = _strip(page, col, pad=0)
        cw = strip.width + 4
        ch = max(b - a for a, b in cells) * HALF + 4
        gap = max(2, strip.width // 5)
        ln = Image.new("L", (len(cells) * (cw + gap) + gap, ch + 6), 255)
        for i, (a, b) in enumerate(cells):
            piece = strip.crop((0, a * HALF, strip.width, b * HALF))
            ln.paste(piece, (gap + i * (cw + gap) + 2, 3 + (ch - piece.height) // 2))
        lines.append((n, ln))
    if not lines:
        return Image.new("L", (8, 8), 255), []
    out = Image.new("L", (max(ln.width for _, ln in lines) + 80, sum(ln.height * 2 for _, ln in lines) + 60), 255)
    where, y = [], 30
    for n, ln in lines:
        out.paste(ln, (40, y))
        where.append((n, y, y + ln.height))
        y += ln.height * 2
    return out, where


def alone(page: Image.Image, ink: np.ndarray, col: dict, letter: int) -> Image.Image:
    """The column by itself in the middle of an empty square picture, its letters `letter` pixels apart:
    the size at which the helper takes it for a line that runs from top to bottom."""
    x0, y0, x1, y1 = col["box"]
    part = ink[y0:y1, x0:x1]
    scale = letter / max(1, _pitch(part.sum(axis=1), x1 - x0) * HALF)
    strip = _strip(page, col)
    strip = strip.resize((max(1, round(strip.width * scale)), max(1, round(strip.height * scale))), Image.LANCZOS)
    side = max(strip.height + 80, 300)
    out = Image.new("L", (side, side), 255)
    out.paste(strip, ((side - strip.width) // 2, (side - strip.height) // 2))
    return out


# -------------------------------------------------------------------------------- pictures -> lines
def _recognise(exe: Path, images: list[Path], wait: float = 120) -> dict[str, list[dict]] | None:
    """One run of the helper -> {image path: its lines} for the images it read; None: it did not come back
    within `wait` seconds, or cannot be run."""
    try:
        res = subprocess.run([str(exe), *map(str, images)], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=wait)
    except (subprocess.TimeoutExpired, OSError):
        return None
    out = {}
    for line in res.stdout.split("\n"):
        try:
            r = json.loads(line)
            out[r["path"]] = [ln for ln in r["lines"] if isinstance(ln.get("text"), str) and len(ln["bbox"]) == 4]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def read_columns(exe: Path, page: Image.Image, taken, known) -> tuple[list[dict], bool] | None:
    """The vertical lines of a page picture -> ([{"bbox" (shares of the page), "text", "conf", "v": 1}],
    whether every column was tried: all there are, see find_columns, and the helper was heard for each);
    None when the helper gave nothing back for any picture of this page.
    `taken`: the boxes of the lines read already. `known(text)`: whether these are words of the page as
    the model read it: a column that does not come out as such is tried the other way, and has no text if
    it still does not (a strip of a photo, a row of dots; or letters the helper could not make out).

    The columns without text ("text": "", and "n": about how many letters they hold) are those that stand
    beside one that was read, and what stands right after one and is too short to be read at all.
    The helper not coming back once is the machine being busy, or asleep: it is asked again. Twice, and
    the rest of the page is left (what was read is kept, and the page is one to try again). Pictures it
    leaves out of what it gives back for several (it went down on the way, and never saw those after the
    one it went down over) are shown to it again one at a time; three of those in a row that give nothing
    either, and the rest of the page is left as well."""
    small = page.convert("L").resize((max(1, page.width // HALF), max(1, page.height // HALF)), Image.BOX)
    gray = np.asarray(small, dtype=np.float32)
    found, whole = find_columns(gray, taken)
    cols = [c for c in found if not c.get("short")]
    if not cols:
        return [], whole
    ink, _ = ink_mask(gray)
    got: dict[int, tuple[str, float]] = {}
    heard = False               # the helper read a picture of this page (whatever it made of it)
    left = False                # ... and the rest of the page was left (see above)

    def ask(files: list[Path]) -> dict[str, list[dict]]:
        nonlocal left
        res = _recognise(exe, files)
        if res is None:
            res = _recognise(exe, files)
        left = left or res is None
        return res or {}
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(0, len(cols), PER_PICTURE):      # 1. as lines from left to right
            pic, where = reflow(page, ink, cols[i:i + PER_PICTURE])
            if not where:
                continue
            f = Path(tmp) / f"r{i}.png"
            pic.save(f)
            res = ask([f])
            if left:
                break
            if str(f) not in res:
                continue        # a picture it makes nothing of: its columns are tried by themselves
            heard = True
            parts: dict[int, list[dict]] = {}
            for ln in res[str(f)]:
                cy = (ln["bbox"][1] + ln["bbox"][3]) / 2 * pic.height
                n = next((n for n, y0, y1 in where if y0 - 3 <= cy <= y1 + 3), None)
                if n is not None:
                    parts.setdefault(i + n, []).append(ln)
            for n, lns in parts.items():
                text = "".join(ln["text"] for ln in sorted(lns, key=lambda ln: ln["bbox"][0]))
                if known(text):
                    got[n] = (text, min(float(ln.get("conf") or 0) for ln in lns))
        for letter in (20, 15):                         # 2. by itself, at the sizes it is read best
            files = {}
            for n in range(len(cols)) if not left else ():
                if n not in got:
                    f = Path(tmp) / f"a{letter}_{n}.png"
                    alone(page, ink, cols[n], letter).save(f)
                    files[str(f)] = n
            for j in range(0, len(files), 40):
                part = list(files)[j:j + 40]
                res = ask([Path(f) for f in part])
                gone = 0        # pictures in a row that give nothing back even by themselves
                for f in part:  # those it left out of what it gave back: each by itself
                    if left:
                        break
                    if f not in res:
                        one = ask([Path(f)])
                        res.update(one)
                        gone = 0 if one else gone + 1
                        left = left or gone >= 3
                heard = heard or bool(res)
                for f, lns in res.items():
                    tall = [ln for ln in lns if ln["bbox"][3] - ln["bbox"][1] > 2 * (ln["bbox"][2] - ln["bbox"][0])]
                    text = "".join(ln["text"] for ln in sorted(tall, key=lambda ln: ln["bbox"][1]))
                    if f in files and text and known(text):
                        got[files[f]] = (text, min(float(ln.get("conf") or 0) for ln in tall))
                if left:
                    break
    if not heard:
        return None

    def line(box, text, conf, **more) -> dict:
        x0, y0, x1, y1 = box
        return {"bbox": [round(x0 * HALF / page.width, 5), round(y0 * HALF / page.height, 5),
                         round(x1 * HALF / page.width, 5), round(y1 * HALF / page.height, 5)],
                "text": text, "conf": conf, "v": 1, **more}
    out = [line(cols[n]["box"], text, conf) for n, (text, conf) in sorted(got.items())]
    read = [cols[n]["box"] for n in got]
    for n, col in enumerate(cols):                      # seen and not read, beside one that was
        if n not in got and any(_beside(col["box"], b) for b in read):
            x0, y0, x1, y1 = col["box"]
            part = ink[y0:y1, x0:x1]
            out.append(line(col["box"], "", 0.0, n=len(_cells(part.any(axis=1), _pitch(part.sum(axis=1), x1 - x0)))))
    for col in found:                                   # ... and the letter or two after one
        x0, y0, x1, y1 = col["box"]
        if col.get("short") and any(_after(col["box"], b) for b in read):
            out.append(line(col["box"], "", 0.0, n=max(1, round((y1 - y0) / (1.1 * (x1 - x0))))))
    return out, whole and not left


def _letters(lines) -> int:
    """How much of a page these lines are: the letters that were read."""
    return sum(len(str(ln.get("text") or "")) for ln in lines)


def read_pages(exe: Path, mag: dict, todo: dict[int, tuple[list, object, object]], pages_dir: Path, cache: Path,
               partly: set | None = None, had: dict[int, list[dict]] | None = None) -> dict[int, list[dict]]:
    """Read the vertical lines of these pages and write them down -> {page: lines} for the pages read now.
    `todo`: {page: (taken, known, at)}: the first two as read_columns takes them; `at` says which
    translation of the page `known` is from (when it was made) and is written down with the lines, which
    are only good for that one. Pages whose picture cannot be had (not published, and no PDF to render)
    are left out and tried again next time.

    A page that could not be read to the end is written down with what was read of it and not tried again
    (until boxfix --redo) when that is the page's doing: its picture makes no sense (a damaged file, a page
    that cannot be rendered), or holds more than can be looked through; or the helper gave nothing back for
    its columns, or twice did not come back, and is seen to work all the same (it still reads the page as
    it is). Such pages are added to `partly`. When it does not read the page as it is either, or there is
    no room or no memory for the pictures (the page's, or those its columns are shown in), or the machine
    will not open the page's picture (too many files open, a disk that gives no answer), nothing is written
    down about the page (it is tried again next time), and three such pages in a row raise Stuck (what was
    read so far in .lines): so it would be with every page.

    `had`: {page: lines}: what is written down of pages that were not read to the end and are tried again
    (boxfix --redo). Where less of such a page is read this time (fewer letters: a column that was seen
    and not read is a line too), and again not to the end, what was read of it before stands: nothing is
    written down, and those lines are given back."""
    out: dict[int, list[dict]] = {}
    if not todo:
        return out
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists() and cache.stat().st_size and not cache.read_bytes().endswith(b"\n"):
        with cache.open("a", encoding="utf-8") as fh:   # a record cut off by an interrupted run: end its line
            fh.write("\n")
    pdf = Path(mag["path"]) if mag.get("path") else None
    silent = 0
    with cache.open("a", encoding="utf-8") as fh:
        for n, (taken, known, at) in sorted(todo.items()):
            f = pages_dir / mag["id"] / f"{n:04d}_{WIDTH}.webp"
            if not f.exists() and not (pdf and pdf.exists()):
                continue
            lines, done, ours = [], False, False        # ours: what went wrong is not this page's doing
            page = None
            try:
                page = (Image.open(f) if f.exists() else Image.open(io.BytesIO(render.render_png(pdf, n, WIDTH)))).convert("RGB")
            except MemoryError:         # no memory for the picture: nothing to do with the page
                ours = True
            except OSError as e:        # the machine would not open it (too many files open, a disk that gives no
                ours = e.errno is not None      # answer) and says which it was; a picture that makes no sense has no such number
            except Exception:   # noqa: BLE001 - a picture that makes no sense, a damaged page: that page only
                pass
            try:
                if page is not None:
                    lines, done = read_columns(exe, page, taken, known) or ([], False)
                    if not done:
                        with tempfile.TemporaryDirectory() as tmp:      # the page's doing, or the helper's?
                            whole = Path(tmp) / "page.png"
                            page.save(whole)
                            ours = str(whole) not in (_recognise(exe, [whole], 60) or {})
            except (OSError, MemoryError):      # no room for the pictures, no memory: nothing to do with the page
                ours = True
            except Exception:   # noqa: BLE001 - a page the reading trips over: that page only
                lines, done = [], False
            if ours:
                silent += 1
                if silent >= 3:
                    e = Stuck()
                    e.lines = out
                    raise e
                continue
            silent = 0
            if not done and partly is not None:
                partly.add(n)
            if not done and _letters(lines) < _letters((had or {}).get(n, ())):
                out[n] = had[n]         # less of it than was read before: that stands, as it is written down
                continue
            out[n] = lines
            fh.write(json.dumps({"page": n, "lines": lines, "at": at, **({} if done else {"skip": True})},
                                ensure_ascii=False) + "\n")
            fh.flush()
    return out
