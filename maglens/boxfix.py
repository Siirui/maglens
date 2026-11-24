"""Put the text boxes where the text is. Offline, no model, macOS only.

    python -m maglens.boxfix                    # every finished page that has not been checked yet
    python -m maglens.boxfix --only popeye      # issues whose title contains this
    python -m maglens.boxfix --redo             # check every page again (after changing the rules below)
    python -m maglens.boxfix --restore          # put the model's own boxes back, and leave them (until --redo)

The model's boxes are right from side to side, but on about one page in eleven the whole page comes out
stretched from top to bottom, so a box sits lower the further down the page it is. Apple's on-device
text recognition (ocr.swift, built on first use into <data_dir>/bin/ocr) gives exact boxes for horizontal
lines. It does not read vertical Japanese, so the lines serve as anchors: matched to blocks by their
text, they show how far the page is stretched, and every box of the page is put back by that much. A
block whose text was found where its box is takes the box of its own lines (see fix_boxes for the rules).

The model's boxes are kept in the page's meta["bbox_model"], the recognised lines in <data_dir>/ocr/
(delete that folder to have the pages read again, e.g. after changing ocr.swift).
maglens.publish does this for new pages by itself once the helper has been built, i.e. after this module
has been run by hand once.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

from . import library, render
from .config import load_config
from .store import Store

VERSION = 1                     # of the rules below; pages checked with another version are checked again
OFF = "off"                     # meta["boxfix"] of a page whose model boxes were put back on purpose
SOURCE = Path(__file__).with_name("ocr.swift")
OCR_WIDTH = 2400                # the page image the lines are read from (the largest one published)

# ----------------------------------------------------------------------------------- lines -> boxes
_PUNCT = re.compile(r"[\s　・、。,.\-—–:：;；!！?？「」『』（）()\[\]【】｜|/／'\"“”‘’…~〜·]")


def norm(s: str) -> str:
    return _PUNCT.sub("", unicodedata.normalize("NFKC", s or "").lower())


def grams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else ({s} if s else set())


def match(blocks: list[dict], lines: list[dict]) -> dict[str, list[dict]]:
    """Recognised lines given to the block they are part of, by their text -> {block id: [{"bbox", "text",
    "sure"}]}. `sure`: the line reads like that block and like nothing else on the page."""
    nb = [(b, norm(b.get("ja", ""))) for b in blocks]
    nb = [(b, jb, grams(jb)) for b, jb in nb if jb]
    texts = [norm(ln.get("text", "")) for ln in lines]
    out: dict[str, list[dict]] = {}
    for ln, t in zip(lines, texts):
        if len(t) < 3 or not _is_box(ln.get("bbox")):
            continue
        g = grams(t)
        lx0, ly0, lx1, ly1 = ln["bbox"]
        scored = []             # (how well it fits a block that is near, how well it fits it at all, block)
        for b, jb, gb in nb:
            raw = 1.0 if t in jb else len(g & gb) / len(g)
            bx0, by0, bx1, by1 = b["bbox"]
            far = max(0, bx0 - lx1, lx0 - bx1) + max(0, by0 - ly1, ly0 - by1) > 0.15
            scored.append((raw * 0.5 if far else raw, raw, b))      # the boxes are off, not somewhere else entirely
        scored.sort(key=lambda v: -v[0])
        if not scored or scored[0][0] < 0.55 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.15):
            continue            # no block it reads like, or more than one it could be
        bx0, by0, bx1, by1 = scored[0][2]["bbox"]
        if scored[0][1] < 0.9 and (lx1 - lx0 > 1.5 * (bx1 - bx0) + 0.01 or ly1 - ly0 > 1.5 * (by1 - by0) + 0.01):
            continue            # far bigger than the block's box, and not its text alone: two passages read as
                                # one line (a line of its own text that is bigger says the box was too small)
        sure = (scored[0][1] >= 0.8 and len(t) >= 4 and texts.count(t) == 1
                and all(raw < 0.5 for _, raw, _ in scored[1:]))
        out.setdefault(scored[0][2]["id"], []).append({"bbox": ln["bbox"], "text": t, "sure": sure})
    return out


def _spare(lines: list[dict], found: dict[str, list[dict]]) -> list[dict]:
    """The lines that were given to no block: too short to tell (the last two letters of a paragraph), or
    reading like more than one. -> [{"bbox"}]"""
    taken = {tuple(f["bbox"]) for fs in found.values() for f in fs}
    return [{"bbox": ln["bbox"]} for ln in lines if _is_box(ln.get("bbox")) and tuple(ln["bbox"]) not in taken]


def _is_box(v) -> bool:
    return (isinstance(v, (list, tuple)) and len(v) == 4
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v))


def _union(found: list[dict]) -> list[float]:
    x0, y0, x1, y1 = zip(*(f["bbox"] for f in found))
    return [min(x0), min(y0), max(x1), max(y1)]


def _cover(found: list[dict], block: dict, each: bool = False) -> float:
    """The share of the block's text that these lines hold. `each`: counting every time the same words
    come in it (found once, words that are there three times are a third read)."""
    pairs = lambda t: Counter(t[i:i + 2] for i in range(len(t) - 1))    # noqa: E731
    want = pairs(norm(block.get("ja", "")))
    if not want or not found:
        return 0.0
    got = Counter()
    for f in found:
        got.update(pairs(f["text"]))
    got.update(a["text"][-1] + b["text"][0] for a in found for b in found if a is not b)    # where a line runs on
    if each:
        return sum(min(n, got[g]) for g, n in want.items()) / sum(want.values())
    return sum(1 for g in want if got[g]) / len(want)


def _all(found: list[dict], block: dict) -> bool:
    """Whether these lines are as good as all of the block's text: its box may be drawn in to them."""
    return _cover(found, block) >= 0.95 and _cover(found, block, each=True) >= 0.95


def _fit(pts: list[tuple[float, float]]) -> tuple[float, float]:
    """true = a * model + b, not thrown by a few wrong matches. Bunched points: a alone (b = 0)."""
    xs = [p[0] for p in pts]
    if len(pts) >= 4 and max(xs) - min(xs) >= 0.3:
        slopes = [(q[1] - p[1]) / (q[0] - p[0]) for i, p in enumerate(pts) for q in pts[i + 1:]
                  if abs(q[0] - p[0]) > 0.12]
        if slopes:
            a = statistics.median(slopes)
            return a, statistics.median(t - a * m for m, t in pts)
    ratios = [t / m for m, t in pts if m > 0.15]
    return (statistics.median(ratios), 0.0) if ratios else (1.0, 0.0)


def fix_boxes(blocks: list[dict], lines: list[dict]) -> tuple[dict[str, list[float]], dict]:
    """-> ({block id: corrected box} for the boxes that move, what was found out about the page)

    Three things move a box, each only on evidence that is hard to get by accident:
    1. the whole page is stretched from top to bottom: blocks found for sure say so, and say the same, and
       it brings the lines into the boxes (a block whose own lines are where its box was stays there);
    2. lines of the block lie where the box (after 1) is: the box is drawn around them (drawn in only when
       nearly all of its text was read; otherwise it may grow, not shrink);
    3. the block was found for sure somewhere else: lines that read like it and like nothing else on the
       page, when the lines at the box hold less of its text than they do, or too little to go by.
    From side to side the model's boxes are right; nothing is fitted there."""
    twice = Counter(str(b.get("id")) for b in blocks)       # two blocks with one id: no telling them apart later
    blocks = [b for b in blocks if b.get("id") and twice[str(b["id"])] == 1 and _is_box(b.get("bbox"))]
    found = match(blocks, lines)
    spare = _spare(lines, found)
    # Not the model's idea of where the text is: a block the admin drew on the page itself (ids given by
    # server.region) is left as drawn, and the whole page standing in for a box the model left out says
    # nothing about a stretch.
    drawn = lambda b: str(b["id"]).startswith("r")      # noqa: E731
    whole = lambda b: list(b["bbox"]) == [0, 0, 1, 1]   # noqa: E731
    sure = {}                   # where a block is, by lines that can be nothing else: (box, share of its text,
    for b in blocks:            # whether that is as good as all of it)
        fs = [f for f in found.get(b["id"], []) if f["sure"]]
        if fs and _cover(fs, b) >= 0.8:
            sure[b["id"]] = (_union(fs), _cover(fs, b), _all(fs, b))
    mid = lambda bb: (bb[1] + bb[3]) / 2        # noqa: E731
    pts = [(mid(b["bbox"]), mid(sure[b["id"]][0])) for b in blocks
           if b["id"] in sure and not drawn(b) and not whole(b)]
    a, c = _fit(pts) if pts else (1.0, 0.0)
    before = statistics.median(abs(t - m) for m, t in pts) if pts else 0.0
    left = [abs(t - (a * m + c)) for m, t in pts]
    after = statistics.median(left) if left else 0.0
    # Under 1% of the page nobody sees it. And the blocks have to agree, or it is not the page that is off:
    # most of them roughly, and at least two that are well apart on the page closely.
    close = [m for (m, _), v in zip(pts, left) if v < 0.006]
    agree = (len(close) >= 2 and max(close) - min(close) >= 0.2
             and sum(v < 0.012 for v in left) >= 0.6 * len(left))
    ok = bool(agree and before > 0.01 and after < 0.5 * before and 0.8 < a < 1.2)

    def borne_out(a, c):        # by all the lines given to blocks: (how many lie in their block's box, how
        inside, out = 0, 0.0    # far out the others are)
        for b in blocks:
            if drawn(b) or whole(b):
                continue
            y0, y1 = a * b["bbox"][1] + c, a * b["bbox"][3] + c
            for f in found.get(b["id"], []):
                inside += y0 <= mid(f["bbox"]) <= y1
                out += max(0.0, y0 - mid(f["bbox"]), mid(f["bbox"]) - y1)
        return inside, -out
    # ... and a few blocks whose boxes are simply taller than their text can look like a stretch: the page
    # is only put right when that brings the lines into the boxes, more of them or the same ones nearer
    ok = ok and borne_out(a, c) > borne_out(1.0, 0.0)
    if not ok:
        a, c = 1.0, 0.0
    stats = {"blocks": len(blocks), "anchors": len(pts), "moved": 0,
             "y": {"a": round(a, 4), "b": round(c, 4), "before": round(before, 4), "after": round(after, 4),
                   "applied": ok}}
    out = {}
    for blk in blocks:
        if drawn(blk):
            continue
        x0, y0, x1, y1 = blk["bbox"]
        sa, sc = (1.0, 0.0) if whole(blk) else (a, c)
        fs = found.get(blk["id"], [])
        at = lambda bb: [f for f in fs if bb[0] - 0.03 <= (f["bbox"][0] + f["bbox"][2]) / 2 <= bb[2] + 0.03    # noqa: E731
                         and bb[1] - 0.02 <= mid(f["bbox"]) <= bb[3] + 0.02]
        want = [x0, sa * y0 + sc, x1, sa * y1 + sc]             # 1.
        near = at(want)
        if (sa, sc) != (1.0, 0.0) and _cover(at(blk["bbox"]), blk) > _cover(near, blk):
            sa, sc = 1.0, 0.0   # its own lines are where the model put it: this one was right
            want, near = [x0, y0, x1, y1], at(blk["bbox"])

        def placed():           # 3. (not if it would come out far bigger)
            u, _, whole = sure[blk["id"]]
            w, h = x1 - x0, (y1 - y0) * sa
            if (u[2] - u[0]) * (u[3] - u[1]) > 2.5 * w * h + 0.0005:
                return None
            if whole:
                return u
            cx, cy = (u[0] + u[2]) / 2, (u[1] + u[3]) / 2       # part of it was not read: keep the size it had
            return [min(u[0], cx - w / 2), min(u[1], cy - h / 2), max(u[2], cx + w / 2), max(u[3], cy + h / 2)]

        tight = None
        here = _cover(near, blk)
        if blk["id"] in sure and (here < 0.8 or sure[blk["id"]][1] > here + 0.02):
            tight = placed()    # the lines at the box hold too little of it, or less than lines elsewhere that
                                # can only be its own (a box a line or two off still catches most of its lines)
        if tight is None and here >= 0.8:                       # 2.
            # nobody's lines that lie wholly in the box are its own too (not one that only reaches into it:
            # a neighbouring column read as one tall line; and not when the box is the whole page)
            inside = [] if whole(blk) else [
                sp for sp in spare if want[0] - 0.005 <= sp["bbox"][0] and sp["bbox"][2] <= want[2] + 0.005
                and want[1] - 0.005 <= sp["bbox"][1] and sp["bbox"][3] <= want[3] + 0.005]
            tight = _union(near + inside)
            if not _all(near, blk):             # part of it was not read: the box may grow, not shrink
                tight = [min(tight[0], want[0]), min(tight[1], want[1]), max(tight[2], want[2]), max(tight[3], want[3])]
        if tight:               # with a little air around the letters
            want = [tight[0] - 0.004, tight[1] - 0.003, tight[2] + 0.004, tight[3] + 0.003]
        bb = [round(min(1.0, max(0.0, v)), 4) for v in want]
        if bb != [round(v, 4) for v in blk["bbox"]] and bb[0] < bb[2] and bb[1] < bb[3]:
            out[blk["id"]] = bb
    stats["moved"] = len(out)
    return out, stats


def restore(data: dict) -> bool:
    """Put the model's own boxes back. -> whether any box changed"""
    meta = data.get("meta") or {}
    model = meta.pop("bbox_model", None) or {}
    meta.pop("boxfix", None)
    for b in data.get("blocks") or []:
        if isinstance(b, dict) and str(b.get("id")) in model:
            b["bbox"] = model[str(b["id"])]
    return bool(model)


def apply(data: dict, lines: list[dict]) -> dict:
    """Correct the boxes of one page in place, from the model's own boxes whatever was done to them before.
    -> what was found out about the page (see fix_boxes)"""
    restore(data)
    blocks = [b for b in data.get("blocks") or [] if isinstance(b, dict)]
    meta = data["meta"] = data.get("meta") or {}
    # Where maglens.reflow put cut paragraphs together, several share the box of the column they start in
    # and one runs on into the next column: no telling from those where a box belongs. The boxes are worked
    # out for the blocks as the model gave them (kept in meta["blocks_cut"]), each with its own text, and a
    # paragraph gets the box of the block it starts in ("b6.2" starts in "b6").
    cut = meta.get("blocks_cut")
    cut = [b for b in cut if isinstance(b, dict)] if isinstance(cut, list) else []
    ids = sorted({str(b.get("id")) for b in cut}, key=len, reverse=True)
    of = {str(b.get("id")): next((i for i in ids if str(b.get("id")) == i or str(b.get("id")).startswith(i + ".")), None)
          for b in blocks} if cut else {}
    fixed, stats = fix_boxes(cut + [b for b in blocks if of[str(b.get("id"))] is None] if cut else blocks, lines)
    fixed = {str(k): v for k, v in fixed.items()}                                       # (as JSON keeps keys)
    meta["boxfix"] = VERSION
    moved = [b for b in blocks if (of.get(str(b.get("id"))) or str(b.get("id"))) in fixed]
    if moved:
        meta["bbox_model"] = {str(b["id"]): b["bbox"] for b in moved}
        for b in moved:
            b["bbox"] = fixed[of.get(str(b["id"])) or str(b["id"])]
    return stats


# --------------------------------------------------------------------------------- pages -> lines
def _mark(data: dict):
    """What was done to the page's boxes: VERSION, OFF or None (nothing yet)."""
    meta = data.get("meta")
    mark = meta.get("boxfix") if isinstance(meta, dict) else None
    return mark if isinstance(mark, (int, str)) else None


def restore_all(store: Store, mags: list[dict]) -> int:
    """Put the model's boxes back on every page of `mags` and mark the pages to be left alone (publish
    would correct them again otherwise). -> pages whose boxes changed"""
    n = 0
    for m in mags:
        for r in store.all_pages(m["id"]):
            try:
                was = Store.marks(r["data"])
                changed = restore(r["data"])
                r["data"]["meta"] = {**(r["data"].get("meta") or {}), "boxfix": OFF}
            except Exception:   # noqa: BLE001 - a row that is not what it should be: that row only
                continue
            n += bool(store.set_page_data(m["id"], r["page"], r["data"], r["updated"], was)) and changed
    return n


def helper(data_dir: Path, build: bool = True) -> Path | None:
    """The text recognition helper, built if need be. None: not here (not a Mac, no Swift compiler, or
    `build` is off and it has never been built)."""
    exe = data_dir / "bin" / "ocr"
    if exe.exists() and (not build or exe.stat().st_mtime >= SOURCE.stat().st_mtime):
        return exe
    had = exe if exe.exists() else None         # an older build still does the job
    if not build or sys.platform != "darwin" or not shutil.which("swiftc"):
        return had
    exe.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=exe.parent) as tmp:    # its own, should two runs build at once
            subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(Path(tmp) / "ocr")], check=True)
            (Path(tmp) / "ocr").replace(exe)
    except (OSError, subprocess.SubprocessError):
        return had
    return exe


def lines_file(data_dir: Path, mag_id: str) -> Path:
    """Where the recognised lines of an issue's pages are kept."""
    return data_dir / "ocr" / f"ocr_{mag_id}.jsonl"


def cached_lines(cache: Path) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    if cache.exists():      # (errors: a record cut off in the middle of a character is one bad line, not a bad file)
        for line in cache.read_text(encoding="utf-8", errors="replace").split("\n"):
            try:
                r = json.loads(line)
                out[int(r["page"]) if "page" in r else int(Path(r["path"]).name[:4])] = r["lines"]
            except (ValueError, KeyError, TypeError):
                continue        # a line cut off by an interrupted run
    return out


def forget_unread(cache: Path):
    """Drop what was written down about pages the helper could not read, so that they are tried again."""
    if not cache.exists():
        return
    kept, dropped = [], 0
    for line in cache.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            unread = bool(json.loads(line).get("skip"))
        except (ValueError, AttributeError):
            unread = False
        dropped += unread
        if line.strip() and not unread:
            kept.append(line + "\n")
    if dropped:
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text("".join(kept), encoding="utf-8")
        tmp.replace(cache)


class Stuck(RuntimeError):
    """The helper is of no use, whatever the page: it cannot be run, does not come back (one page takes it
    well under a second), or no longer reads a page it has read before."""


def _recognise(exe: Path, images: dict[str, int], wait: float) -> dict[int, list[dict]] | None:
    """One run of the helper over these images -> {page: lines} for those it read (a page without text is
    read too: no lines); None: it did not come back within `wait` seconds."""
    try:
        res = subprocess.run([str(exe), *images], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=wait)
    except subprocess.TimeoutExpired:
        return None
    except OSError:
        raise Stuck() from None     # not a program this machine can run
    out = {}
    for line in res.stdout.split("\n"):
        try:
            r = json.loads(line)
            out[images[r["path"]]] = r["lines"]
        except (ValueError, KeyError, TypeError):
            continue
    return out


def read_lines(exe: Path, mag: dict, pages: list[int], pages_dir: Path, cache: Path) -> dict[int, list[dict]]:
    """Recognise the text lines of these pages (those not in the cache yet). Pages whose image cannot be
    had (not published, and no PDF to render) are left out, and tried again next time.

    A page the helper gives nothing for (an image it cannot open, or one it dies or twice hangs on) is written
    down as having no lines and not tried again (until --redo), once the helper is seen to work: it read
    another page of the same batch, or still reads one it read before. When it does not, or hangs on three
    pages in a row, that is the helper's doing and raises Stuck (what was read so far in .lines), with
    nothing written down about those pages. With nothing to tell by, the issue is left for another time."""
    have = cached_lines(cache)
    todo = [n for n in pages if n not in have]
    if not todo:
        return have
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists() and cache.stat().st_size and not cache.read_bytes().endswith(b"\n"):
        with cache.open("a", encoding="utf-8") as fh:   # a record cut off by an interrupted run: end its line
            fh.write("\n")
    pdf = Path(mag["path"]) if mag.get("path") else None
    image = lambda n: pages_dir / mag["id"] / f"{n:04d}_{OCR_WIDTH}.webp"      # noqa: E731
    with tempfile.TemporaryDirectory() as tmp, cache.open("a", encoding="utf-8") as fh:
        def keep(got: dict[int, list[dict]], **more):
            for n, ls in got.items():
                have[n] = ls
                fh.write(json.dumps({"page": n, "lines": ls, **more}, ensure_ascii=False) + "\n")
            fh.flush()

        for i in range(0, len(todo), 24):
            images = {}
            for n in todo[i:i + 24]:
                f = image(n)
                if not f.exists() and pdf and pdf.exists():
                    try:
                        f = Path(tmp) / f"{n:04d}.png"
                        f.write_bytes(render.render_png(pdf, n, OCR_WIDTH))
                    except Exception:   # noqa: BLE001 - a damaged page: that page only
                        continue
                if f.exists():
                    images[str(f)] = n
            if not images:
                continue
            try:
                got = _recognise(exe, images, 60 + 5 * len(images))
                keep(got or {})
                works = bool(got)       # it has read a page of this batch
                unread, hung = [], 0
                for f, n in images.items():     # one by one: which page is it; the others are read
                    if n in have:
                        continue
                    one = got if len(images) == 1 else _recognise(exe, {f: n}, 30)
                    if one is None:     # slow once is not hung
                        one = _recognise(exe, {f: n}, 30)
                    if one:
                        keep(one)
                        works, hung = True, 0
                        continue
                    unread.append(n)
                    hung = hung + 1 if one is None else 0
                    if hung >= 3:
                        raise Stuck()
                if unread and not works:
                    known = next((n for n, ls in have.items() if ls and image(n).exists()), None)
                    if known is None:
                        break           # no page it has read before to try it on: no telling whose doing it is
                    if not _recognise(exe, {str(image(known)): known}, 30):
                        raise Stuck()
                keep({n: [] for n in unread}, skip=True)
            except Stuck as e:
                e.lines = have
                raise
            for f in Path(tmp).glob("*.png"):
                f.unlink()
    return have


def run(data_dir: Path, store: Store, mags: list[dict], pages_dir: Path, build: bool = True, redo: bool = False,
        say=None) -> int | None:
    """Correct the boxes of every finished page of `mags` that has not been checked with these rules.
    -> pages whose boxes moved, or None when text recognition is not available here."""
    exe = helper(data_dir, build)
    if exe is None:
        return None
    total = 0
    for m in mags:
        rows = [r for r in store.all_pages(m["id"]) if isinstance(r["data"], dict)
                and (redo or _mark(r["data"]) not in (VERSION, OFF))]
        if not rows:
            continue
        stuck = False
        cache = lines_file(data_dir, m["id"])
        if redo:
            forget_unread(cache)
        try:
            lines = read_lines(exe, m, [r["page"] for r in rows], pages_dir, cache)
        except Stuck as e:      # use what was read, then stop: it would be the same with every issue
            lines, stuck = e.lines, True
        checked = moved = boxes = stretched = odd = 0
        for r in rows:
            if r["page"] not in lines:
                continue        # no image, or it could not be read: try again next time
            was = Store.marks(r["data"])
            try:
                st = apply(r["data"], lines[r["page"]])
            except Exception:   # noqa: BLE001 - a page that is not what it should be: that page only
                odd += 1
                continue
            if not store.set_page_data(m["id"], r["page"], r["data"], r["updated"], was):
                continue        # translated again, or its boxes put back, meanwhile: next time
            checked += 1
            moved += st["moved"] > 0
            boxes += st["moved"]
            stretched += st["y"]["applied"]
        total += moved
        if say:
            unread = sum(r["page"] not in lines for r in rows)
            say(f"{m['title'].strip()}：查了 {checked} 页，{stretched} 页整页偏了，挪了 {moved} 页上的 {boxes} 个框"
                + (f"；{unread} 页的图没读出来，下次再试" if unread else "")
                + (f"；{odd} 页的数据不对，没动" if odd else ""))
        if stuck:
            if say:
                say("文字识别用不了或没有反应，这次先到这里")
            break
    return total


def main(argv=None):
    ap = argparse.ArgumentParser(description="用本机文字识别校正文字框的位置（不调用模型，只能在 Mac 上跑）")
    ap.add_argument("--dir", help="杂志目录（默认读 config.toml）")
    ap.add_argument("--data-dir", help="数据目录（默认读 config.toml）")
    ap.add_argument("--pages", help="已导出的页面图目录（默认 <数据目录>/dist/pages；没有图的页现从 PDF 渲染）")
    ap.add_argument("--only", nargs="*", help="只处理标题包含这些字样的杂志")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--redo", action="store_true", help="查过的页（和恢复过的页）也重新查一遍")
    how.add_argument("--restore", action="store_true", help="恢复成模型原来给的框，以后不再自动校正")
    a = ap.parse_args(argv)
    cfg = load_config(library_dir=a.dir, data_dir=a.data_dir)
    store = Store(cfg.db_path, recover=False)   # may run beside a translation batch: its pages are not ours
    mags = library.scan_all(cfg, store)
    if a.only:
        mags = [m for m in mags if any(s.lower() in m["title"].lower() for s in a.only)]
    if a.restore:
        print(f"恢复了 {restore_all(store, mags)} 页；这些页以后不再自动校正，要重新校正加 --redo")
        return
    pages_dir = Path(a.pages).expanduser() if a.pages else cfg.data_dir / "dist" / "pages"
    n = run(cfg.data_dir, store, mags, pages_dir, redo=a.redo, say=print)
    if n is None:
        raise SystemExit("这台机器上用不了：需要 macOS 和 Swift 编译器（xcode-select --install）。")
    print(f"完成：{n} 页的框挪了位置。上线要再跑一次导出和同步（deploy/sync.sh）。")


if __name__ == "__main__":
    main()
