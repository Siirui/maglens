"""Which neighbouring pages are one picture printed across both, so the reader can show them as one.

    python -m maglens.spreads [--only ...] [--redo]

Looks at the page images already exported (<data dir>/dist/pages, 1600 px wide) and calls no model: the
strip along the inner edge of two neighbouring pages is compared row by row, and where both carry picture
(not paper) in matching colours that are not just one flat colour, the picture runs across the gutter.
It need not fill the page: a picture across the upper half, with something else below it on each page, is
a spread too, and so is a band of drawing across the middle of two pages of text. Two pages that only
share a background colour are not one, nor two pages of white paper with a header band or the rules of
a table at the same height. (A band of a second colour across a coloured ground does count between two
facing pages: by the gutter alone it is the same as a headline bar or a drawing laid across the opening,
and of the pairs taken on such grounds nearly all are laid out as one, see is_spread.)

How little is enough depends on whether the two pages lie open side by side at all, and that the pictures
alone do not tell: pages of one template match their neighbour on either side. The printed page numbers
do (see facing), read from the text boxfix keeps of every page (<data dir>/ocr); between two pages that
face each other a narrow picture is enough, between two that do not nothing is.

The same pass tells which side the issue is bound on (whether the lower page number sits on the right)
and how much of each image is the grey band above and below the page.

The result is kept in the library's database (table `spreads`) and goes into the published one. It is
worked out once per issue, on export. Needs numpy, here only: the server never runs this.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import math
import re
from pathlib import Path

from . import boxfix, library
from .config import load_config
from .store import Store

VERSION = 3                     # of the rules below; issues looked at with another version are looked at again
WIDTH = 1600                    # the exported size the rules were tuned on
SKIP, K, TOL = 6, 12, 20.0      # px left out at the very edge, strip width, colour tolerance (0-255)
PICTURE = 0.12                  # of the page's height: a picture that surely runs across the gutter ...
MATCH = 0.35                    # ... and of the gutter that carries anything, how much has to match (see is_picture)
LESS, LESS_MATCH = 0.03, 0.2    # the same two, for what is enough between pages that face each other (see is_spread)
NUMBER, SWITCH, LOOSE = 1.5, 3.5, 1.0   # see facing
AGREE = 3                       # pages that have to show a numbering for it to be one (see facing)


def _strips(image: Path, trim=(0.0, 0.0)):
    """-> the mean colour of each row at the page's left edge and at its right edge: (rows, 3) each.
    `trim`: the grey band above and below the page is left out. Crops the two narrow 12 px strips before
    converting to RGB so full-page RGB conversion is avoided."""
    import numpy as np
    from PIL import Image
    with Image.open(image) as im:
        w, h = im.size
        y0, y1 = math.ceil(h * trim[0]) + 4, h - math.ceil(h * trim[1]) - 4
        left = np.asarray(im.crop((SKIP, y0, SKIP + K, y1)).convert("RGB"), dtype=np.float32).mean(axis=1)
        right = np.asarray(im.crop((w - SKIP - K, y0, w - SKIP, y1)).convert("RGB"), dtype=np.float32).mean(axis=1)
    return left, right


def _blur(x, w=5):
    import numpy as np
    k = np.ones(w) / w
    return np.stack([np.convolve(np.pad(x[:, c], w // 2, mode="edge"), k, mode="valid") for c in range(3)], axis=1)


def _ink(x):                    # not paper: darker than white, or coloured
    import numpy as np
    return (x.min(axis=1) < 232) | (np.ptp(x, axis=1) > 14)


def _rank(score) -> tuple:
    """Which of two ways to lay the strips against each other counts: the one with more picture across,
    but not at the price of the match that makes it a spread (in a photograph rows a few pixels apart
    are much alike, so several shifts come out with the same picture and a little more or less match)."""
    return is_picture(score), is_spread(score), score[1], score[0]


def gutter(a, b) -> tuple[float, float]:
    """a: right edge of the page shown on the left, b: left edge of the page shown on the right.
    -> (share of the inked gutter that matches, share of the page's height where a picture runs across:
    rows that match and are not the one flat colour most of them have. A background colour is not a
    picture, nor is a header band or the rules of a table that two white pages have at the same height.)"""
    import numpy as np
    h = min(len(a), len(b))
    a, b = _blur(a[:h]), _blur(b[:h])
    best = (0.0, 0.0)
    for s in range(-8, 9, 2):   # scans are not aligned to the pixel (see _rank)
        x, y = (a[s:], b[:h - s]) if s >= 0 else (a[:h + s], b[-s:])
        ix, iy = _ink(x), _ink(y)
        either = ix | iy
        if either.mean() < 0.02:        # paper on both sides
            continue
        match = ix & iy & (np.abs(x - y).mean(axis=1) < TOL)
        cont = float(match.sum() / either.sum())
        pict = 0.0
        if match.sum() > 12:
            flat = np.median(x[match], axis=0)
            pict = float((match & (np.abs(x - flat).mean(axis=1) > 14)).sum() / len(x))
        if _rank((cont, pict)) > _rank(best):
            best = (cont, pict)
    return best


def is_picture(score) -> bool:
    """`score`: what `gutter` made of two pages. The matched share is low on purpose: a picture often runs
    across part of the height only, and what each page has above or below it does not match. Looked at on
    the whole library (2026-11): from 0.35 up nearly all are one picture; under it, half are two
    photographs of one place that happen to share colours, and nothing tells those from the rest."""
    return score[0] >= MATCH and score[1] >= PICTURE


def is_spread(score) -> bool:
    """`score`: what `gutter` made of two pages known to face each other (see facing). Then far less is
    enough: a drawing across the middle of two pages of text takes a twentieth of their height.
    Looked at on the whole library (2026-11): of the facing pages this takes on top of the sure ones,
    most are laid out as one, some are two photographs side by side or two pages of one template (which
    lie open side by side in print as well), hardly any are unrelated. With less than this, as many
    pages that do not face each other match as pages that do: chance.
    Asking for more than one flat colour in what runs across was looked at and left: of the 89 pairs it
    would drop, nearly all are one advertisement, one headline or one feature on a coloured ground."""
    return score[0] >= LESS_MATCH and score[1] >= LESS


# A page number stands alone or next to a word ("p.023", "FUDGE 030", "page [045]"). Not "#03", "8/9", "¥034", "1.5".
# (after _NARROW: recognised text has "￥034", "８／９", "12：30" as often as the narrow forms.)
_NUMBER = re.compile(r"(?<![\d#/:,¥$+~×*\-〜–—−‐])(?<![^pP]\.)(?<!^\.)\d{1,3}(?![\d/:%~\-〜–—−‐年月日円号時分]|[.,]\d)")
_NARROW = {**{c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}, 0xFFE5: 0xA5}      # full-width letters, digits, signs; ￥


def printed_numbers(lines, trim=(0.0, 0.0)) -> set[int]:
    """What may be a page's printed number: the numbers in the short lines at its edge. `lines`: the
    page's recognised text as boxfix keeps it ({"text", "bbox": [x0, y0, x1, y1] as shares of the image}).
    Both numbers of an opening printed on one page come out both; so does a caption's number or a house
    number. What is not the page's number does not run on with the pages: facing sorts that out."""
    out: set[int] = set()
    span = max(1e-6, 1 - trim[0] - trim[1])
    for ln in lines if isinstance(lines, (list, tuple)) else ():
        try:
            t, b = str(ln.get("text") or "").strip().translate(_NARROW), ln.get("bbox") or ()
            if len(b) != 4 or not 0 < len(t) <= 14:
                continue
            x, y = (b[0] + b[2]) / 2, ((b[1] + b[3]) / 2 - trim[0]) / span
        except (AttributeError, TypeError, KeyError):   # not a line as boxfix writes them: nothing to read from it
            continue
        if min(x, 1 - x) < 0.13 or min(y, 1 - y) < 0.1:
            out.update(v for v in (int(m.group()) for m in _NUMBER.finditer(t)) if 0 < v < 600)
    return out


def _says(score) -> float:
    """How much a gutter speaks for its two pages facing each other (in the units of NUMBER and SWITCH)."""
    cont, pict = score
    if cont >= 0.6 and pict >= 0.3:
        return 4.0
    if is_picture(score):
        return 2.5
    return 1.0 if cont >= 0.5 and pict >= 0.05 else 0.0


def facing(numbers: list[set[int]] | None, scs: list) -> list[bool]:
    """For every two pages that follow each other: do they lie open side by side?

    A leaf carries an odd number on its front and the next even one on its back, so two pages face each
    other when the first carries an even number and the second the one after it, whichever side the issue
    is bound on. `numbers[i]`: the numbers found at the edge of the i-th page (see printed_numbers), none
    when no text was recognised. Few pages show their number, and scans leave pages out and put pages
    in, so one pass along the issue settles for every page how far its number is from its place: the
    distance most pages around it agree on (NUMBER for each page that shows it), changing where enough
    pages say so (SWITCH: about three; a distance fewer than AGREE pages show is nobody's numbering, though
    one leaf on or back from a real one is always possible). A number that is not the page's own does not
    keep in step, and one page's number weighs less than a sure spread: where both numbers of an opening
    are printed on one page and only the higher one was read, it speaks for the wrong page.
    The pictures have a say too (`scs`, see _says): a sure spread speaks against the numbering that would
    part it. That decides where the numbers are silent: among the advertisements before the first numbered
    page and after the last (LOOSE: one sure spread turns it), and in an issue without any numbers, where
    a sure spread stands unless the gutters on both sides of it are sure too (three in a row cannot all
    be: the two outer ones outweigh the one between them).
    A stretch nothing speaks for (no page of it shows a number in step, no sure spread lies in it) is a
    guess, and no two pages of it are said to face each other. The cover faces nothing."""
    n = len(scs) + 1
    numbers = [vs or () for vs in numbers] if numbers and len(numbers) == n else [()] * n
    says = [_says(s) for s in scs]
    if says:
        says[0] = 0.0
    total = Counter(v - i for i, vs in enumerate(numbers) for v in vs)
    real = {d for d, c in total.items() if c >= AGREE}
    states = sorted(real | {d + k for d in real for k in (-1, 1)} | {0, 1})      # (a page left out, or put in)
    told = [i for i, vs in enumerate(numbers) if any(v - i in real for v in vs)]
    first, last = (told[0], told[-1]) if told else (n, -1)
    best = {d: (NUMBER if d in numbers[0] else 0.0) + (0.01 if d % 2 else 0.0) for d in states}     # (pages 2|3 face)
    back: list[dict[int, int]] = [{}]
    for i in range(1, n):
        here = {v - i for v in numbers[i]}
        top = max(best, key=best.get)
        move = best[top] - (SWITCH if first < i <= last else LOOSE) - says[i - 1]
        now, came = {}, {}
        for d in states:
            stay = best[d] - (0.0 if (i - 1 + d) % 2 == 0 else says[i - 1])
            now[d], came[d] = (stay, d) if stay >= move or d == top else (move, top)
            if d in here:
                now[d] += NUMBER
        best = now
        back.append(came)
    d = max(best, key=best.get)
    path = [0] * n
    for i in range(n - 1, 0, -1):
        path[i] = d
        d = back[i][d]
    path[0] = d
    face = [i > 0 and path[i] == path[i + 1] and (i + path[i]) % 2 == 0 for i in range(n - 1)]
    i = 0
    while i < n:                # each stretch of one numbering: does anything speak for it?
        j = i
        while j + 1 < n and path[j + 1] == path[i]:
            j += 1
        if not any(path[i] + k in numbers[k] for k in range(i, j + 1)) and not any(face[k] and is_picture(scs[k]) for k in range(i, j)):
            face[i:j] = [False] * (j - i)
        i = j + 1
    return face


def _trim(images: list[Path]) -> list[float]:
    """The flat band the page images carry above and below the page itself (how the scan was put on its
    canvas: the same on every page of an issue) -> [top, bottom] as shares of the image height.
    It is what nearly every page has. The paper's own white margin is not it: most pages have one, pages
    with a picture to the edge do not, and cutting it off would cut into those."""
    import numpy as np
    from PIL import Image
    tops, bots = [], []
    for f in images[::3]:
        with Image.open(f) as im:
            a = np.asarray(im.convert("L"), dtype=np.float32)
        h, mean, sd = a.shape[0], a.mean(axis=1), a.std(axis=1)

        def band(rows):
            ref, k = mean[rows[0]], 0
            for i in rows:
                if sd[i] >= 5 or abs(mean[i] - ref) >= 4:
                    break
                k += 1
            return k / h
        tops.append(band(range(h)))
        bots.append(band(range(h - 1, -1, -1)))

    def low(xs):                # (not the least: one page of another size, slipped in, does not count)
        return sorted(xs)[len(xs) // 10] if xs else 0.0
    t, b = low(tops), low(bots)
    if t + b > 0.4:             # blank pages only: nothing to go by
        return [0.0, 0.0]
    return [round(t + 0.001, 4) if t else 0.0, round(b + 0.001, 4) if b else 0.0]


def scores(pages_dir: Path, order: list[int]) -> dict | None:
    """`order`: the issue's pages in reading order (inserted promo pages left out). `pages_dir`: where its
    images are. -> {"trim": [top, bottom], "rb": [...], "lb": [...]}: for every two pages that follow each
    other, what `gutter` makes of them if the issue is bound on the right (the lower page number sits on
    the right) and if it is bound on the left. None when an image is missing (not exported yet)."""
    images = {n: pages_dir / f"{n:04d}_{WIDTH}.webp" for n in order}
    if not order or not all(f.exists() for f in images.values()):
        return None
    trim = _trim(list(images.values()))
    with ThreadPoolExecutor(max_workers=4) as pool:
        st = dict(zip(order, pool.map(lambda n: _strips(images[n], trim), order)))
    rb, lb = [], []
    for a, b in zip(order, order[1:]):
        rb.append(gutter(st[b][1], st[a][0]))
        lb.append(gutter(st[a][1], st[b][0]))
    return {"trim": trim, "rb": rb, "lb": lb}


def weights(sc: dict) -> list[float]:
    """How much speaks for the issue being bound on the right, and on the left: the pictures that run on
    one way only. (Pages of one template run on either way, which says nothing.)"""
    both = list(zip(sc["rb"], sc["lb"]))
    return [round(sum(r[0] for r, l in both if is_picture(r) and not is_picture(l)), 2),
            round(sum(l[0] for r, l in both if is_picture(l) and not is_picture(r)), 2)]


def binding_of(own: list[float], series: list[float]) -> str:
    """An issue with pictures enough of its own says which side it is bound on; one with few goes by the
    other issues of the magazine (a magazine does not change sides). Most are bound on the right."""
    for rb, lb in (own, series):
        if max(rb, lb) >= 2 and max(rb, lb) >= 2 * min(rb, lb):
            return "lb" if lb > rb else "rb"
    return "lb" if series[1] > 1.5 * series[0] and series[1] >= 1 else "rb"


def pairs_of(sc: dict, binding: str, order: list[int], numbers: list[set[int]] | None = None) -> list[list[int]]:
    """[[first page, second page], ...]: the pages that face each other (see facing) and have a picture
    across their gutter (see is_spread). A page faces one other page, so it is in one spread only.
    `numbers`: what is printed at the edge of each page of `order`, when the pages' text is at hand."""
    scs = sc[binding]
    return [[order[i], order[i + 1]] for i, face in enumerate(facing(numbers, scs)) if face and is_spread(scs[i])]


def look(pages_dir: Path, order: list[int], lines: dict[int, list[dict]] | None = None) -> dict | None:
    """What an issue's page images say, whichever side it turns out to be bound on:
    {"trim": [top, bottom], "w": [for right, for left], "sides": {"rb": pairs, "lb": pairs}}.
    `lines`: {page: its recognised text} as boxfix keeps it. None when an image is missing."""
    sc = scores(pages_dir, order)
    if sc is None:
        return None
    numbers = [printed_numbers(lines.get(n), sc["trim"]) for n in order] if lines else None
    return {"trim": sc["trim"], "w": weights(sc),
            "sides": {k: pairs_of(sc, k, order, numbers) for k in ("rb", "lb")}}


def settle(got: dict, series: list[float]) -> dict:
    """`got` (see look) with the side the issue is bound on, and the spreads that go with it."""
    binding = binding_of(got["w"], series)
    return {**got, "binding": binding, "pairs": got["sides"][binding]}


def find(pages_dir: Path, order: list[int], series: list[float] = (0.0, 0.0),
         lines: dict[int, list[dict]] | None = None) -> dict | None:
    """-> {"binding": "rb" | "lb", "pairs": [[first page, second page], ...], "trim": [top, bottom], ...},
    or None when an image is missing. `series`: what the magazine's other issues say (see binding_of).
    `lines`: see look."""
    got = look(pages_dir, order, lines)
    return got and settle(got, [got["w"][0] + series[0], got["w"][1] + series[1]])


def run(store: Store, mags: list[dict], pages_dir: Path, redo: bool = False, say=None,
        data_dir: Path | None = None) -> int | None:
    """Look for spreads in every issue of `mags` not looked at yet. -> issues looked at, or None when numpy
    is not installed. An issue looked at before is not looked at again, but what the magazine's issues say
    together may by now put it on the other side: then it is turned over. `data_dir`: where boxfix keeps
    the pages' recognised text (the printed page numbers are read from it, see facing). What is kept of an
    issue says how much text there was ("text": the size of that file), and when there is more or other
    text by now (pages read since, or read again) the issue is looked at again."""
    if importlib.util.find_spec("numpy") is None:
        return None
    from .server import inserted_pages     # the same pages the reader leaves out
    say = say or (lambda line: None)
    issues = {m["id"]: m for m in [*store.magazines(), *mags]}      # (the magazine's other issues too)
    kept = {i: store.spreads(i) or {} for i in issues}
    kept = {i: k for i, k in kept.items() if k.get("v") == VERSION and isinstance(k.get("sides"), dict)}
    looked = {}
    for m in mags:
        lines, text = None, 0
        try:
            text = boxfix.lines_file(data_dir, m["id"]).stat().st_size if data_dir is not None else 0
        except OSError:             # no text of this issue (yet)
            pass
        if m["id"] in kept and not redo and kept[m["id"]].get("text", 0) == text:
            continue
        if text:
            try:
                lines = boxfix.cached_lines(boxfix.lines_file(data_dir, m["id"]))
            except OSError as e:    # that file only: the issue is looked at by its pictures (and again next time)
                text = 0
                say(f"{m['title'].strip()}：页面文字读不了，这一期只按照片找跨页（{type(e).__name__}: {e}）"[:200])
        skip = set(inserted_pages(store, m["id"]))
        try:
            got = look(pages_dir / m["id"], [p for p in range(m["pages"]) if p not in skip], lines)
        except Exception as e:  # noqa: BLE001 - an image that cannot be read: that issue only, and say so
            say(f"{m['title'].strip()}：页面图读不了，这一期的跨页没找（{type(e).__name__}: {e}）"[:200])
            continue
        if got is not None:     # (None: not exported yet: next time)
            looked[m["id"]] = {"v": VERSION, **got, "text": text}
    known = {**kept, **looked}
    series: dict[str, list[float]] = {}
    for i, got in known.items():
        tot = series.setdefault(issues[i]["series"], [0.0, 0.0])
        tot[0] += got["w"][0]
        tot[1] += got["w"][1]
    for i, got in known.items():
        now = settle(got, series[issues[i]["series"]])
        if i in looked or now["binding"] != got.get("binding"):
            store.set_spreads(i, now)
            say(f"{issues[i]['title'].strip()}：{len(now['pairs'])} 个跨页" + ("（左翻）" if now["binding"] == "lb" else "")
                + ("" if i in looked else "（按同系列其他期改了装订方向）"))
    return len(looked)


def main(argv=None):
    ap = argparse.ArgumentParser(description="找出哪些相邻两页是同一张照片（跨页）。只看已导出的页面图，不调用模型")
    ap.add_argument("--dir", help="杂志目录（默认读 config.toml）")
    ap.add_argument("--data-dir", help="数据目录（默认读 config.toml）")
    ap.add_argument("--pages", help="已导出的页面图目录（默认 <数据目录>/dist/pages）")
    ap.add_argument("--only", nargs="*", help="只处理标题包含这些字样的杂志")
    ap.add_argument("--redo", action="store_true", help="找过的也重新找一遍")
    a = ap.parse_args(argv)
    cfg = load_config(library_dir=a.dir, data_dir=a.data_dir)
    store = Store(cfg.db_path, recover=False)
    mags = library.scan_all(cfg, store)
    if a.only:
        mags = [m for m in mags if any(s.lower() in m["title"].lower() for s in a.only)]
    pages_dir = Path(a.pages).expanduser() if a.pages else cfg.data_dir / "dist" / "pages"
    n = run(store, mags, pages_dir, redo=a.redo, say=print, data_dir=cfg.data_dir)
    if n is None:
        raise SystemExit("需要 numpy：pip install numpy")
    print(f"完成：看了 {n} 期。")


if __name__ == "__main__":
    main()
