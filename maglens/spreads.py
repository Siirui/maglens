"""Which neighbouring pages are one picture printed across both, so the reader can show them as one.

    python -m maglens.spreads [--only ...] [--redo]

Looks at the page images already exported (<data dir>/dist/pages, 1600 px wide) and calls no model: the
strip along the inner edge of two neighbouring pages is compared row by row, and where both carry picture
(not paper) in matching colours that are not just one flat colour, over a good part of the page's height,
the picture runs across the gutter. It need not fill the page: a picture across the upper half, with
something else below it on each page, is a spread too. Two pages that only share a background colour, a
header band or the rules of a table are not one. The same pass tells which side the issue is bound on (whether the lower
page number sits on the right) and how much of each image is the grey band above and below the page.

The result is kept in the library's database (table `spreads`) and goes into the published one. It is
worked out once per issue, on export. Needs numpy, here only: the server never runs this.
"""
from __future__ import annotations

import argparse
import importlib.util
import math
from pathlib import Path

from . import library
from .config import load_config
from .store import Store

VERSION = 2                     # of the rules below; issues looked at with another version are looked at again
WIDTH = 1600                    # the exported size the rules were tuned on
SKIP, K, TOL = 6, 12, 20.0      # px left out at the very edge, strip width, colour tolerance (0-255)
PICTURE = 0.12                  # of the page's height: how much picture has to run across the gutter
MATCH = 0.35                    # of the gutter that carries anything: how much has to match (see is_picture)


def _strips(image: Path, trim=(0.0, 0.0)):
    """-> the mean colour of each row at the page's left edge and at its right edge: (rows, 3) each.
    `trim`: the grey band above and below the page is left out. It is the same on every page, so it would
    pass for something that runs across the gutter, and its grey next to a page's flat background colour
    for a picture."""
    import numpy as np
    from PIL import Image
    with Image.open(image) as im:
        im = im.convert("RGB")
        w, h = im.size
        y0, y1 = math.ceil(h * trim[0]) + 4, h - math.ceil(h * trim[1]) - 4
        left = np.asarray(im.crop((SKIP, y0, SKIP + K, y1)), dtype=np.float32).mean(axis=1)
        right = np.asarray(im.crop((w - SKIP - K, y0, w - SKIP, y1)), dtype=np.float32).mean(axis=1)
    return left, right


def _blur(x, w=5):
    import numpy as np
    k = np.ones(w) / w
    return np.stack([np.convolve(np.pad(x[:, c], w // 2, mode="edge"), k, mode="valid") for c in range(3)], axis=1)


def _ink(x):                    # not paper: darker than white, or coloured
    import numpy as np
    return (x.min(axis=1) < 232) | (np.ptp(x, axis=1) > 14)


def gutter(a, b) -> tuple[float, float]:
    """a: right edge of the page shown on the left, b: left edge of the page shown on the right.
    -> (share of the inked gutter that matches, share of the page's height where a picture runs across:
    rows that match and are not the one flat colour most of them have. A background colour, a header band,
    the rules of a table that both pages have at the same height are not a picture.)"""
    import numpy as np
    h = min(len(a), len(b))
    a, b = _blur(a[:h]), _blur(b[:h])
    best = (0.0, 0.0)
    for s in range(-8, 9, 2):   # scans are not aligned to the pixel
        x, y = (a[s:], b[:h - s]) if s >= 0 else (a[:h + s], b[-s:])
        ix, iy = _ink(x), _ink(y)
        either = ix | iy
        if either.mean() < 0.12:
            continue
        match = ix & iy & (np.abs(x - y).mean(axis=1) < TOL)
        cont = float(match.sum() / either.sum())
        if cont > best[0]:
            pict = 0.0
            if match.sum() > 20:
                flat = np.median(x[match], axis=0)
                pict = float((match & (np.abs(x - flat).mean(axis=1) > 14)).sum() / len(x))
            best = (cont, pict)
    return best


def is_picture(score) -> bool:
    """`score`: what `gutter` made of two pages. The matched share is low on purpose: a picture often runs
    across part of the height only, and what each page has above or below it does not match. Looked at on
    the whole library (2026-11): from 0.35 up nearly all are one picture; under it, half are two
    photographs of one place that happen to share colours, and nothing tells those from the rest."""
    return score[0] >= MATCH and score[1] >= PICTURE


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
    st = {n: _strips(images[n], trim) for n in order}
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


def pairs_of(sc: dict, binding: str, order: list[int]) -> list[list[int]]:
    """[[first page, second page], ...]. A page is in one spread only: the surest first. (Which pages face
    each other cannot be told from their numbers: scans leave pages out.)"""
    scs = sc[binding]
    out, used = [], set()
    for i in sorted((i for i, s in enumerate(scs) if is_picture(s)), key=lambda i: (-scs[i][1], -scs[i][0])):
        if i not in used and i + 1 not in used:
            out.append([order[i], order[i + 1]])
            used.update((i, i + 1))
    return sorted(out)


def look(pages_dir: Path, order: list[int]) -> dict | None:
    """What an issue's page images say, whichever side it turns out to be bound on:
    {"trim": [top, bottom], "w": [for right, for left], "sides": {"rb": pairs, "lb": pairs}}.
    None when an image is missing."""
    sc = scores(pages_dir, order)
    if sc is None:
        return None
    return {"trim": sc["trim"], "w": weights(sc), "sides": {k: pairs_of(sc, k, order) for k in ("rb", "lb")}}


def settle(got: dict, series: list[float]) -> dict:
    """`got` (see look) with the side the issue is bound on, and the spreads that go with it."""
    binding = binding_of(got["w"], series)
    return {**got, "binding": binding, "pairs": got["sides"][binding]}


def find(pages_dir: Path, order: list[int], series: list[float] = (0.0, 0.0)) -> dict | None:
    """-> {"binding": "rb" | "lb", "pairs": [[first page, second page], ...], "trim": [top, bottom], ...},
    or None when an image is missing. `series`: what the magazine's other issues say (see binding_of)."""
    got = look(pages_dir, order)
    return got and settle(got, [got["w"][0] + series[0], got["w"][1] + series[1]])


def run(store: Store, mags: list[dict], pages_dir: Path, redo: bool = False, say=None) -> int | None:
    """Look for spreads in every issue of `mags` not looked at yet. -> issues looked at, or None when numpy
    is not installed. An issue looked at before is not looked at again, but what the magazine's issues say
    together may by now put it on the other side: then it is turned over."""
    if importlib.util.find_spec("numpy") is None:
        return None
    from .server import inserted_pages     # the same pages the reader leaves out
    say = say or (lambda line: None)
    issues = {m["id"]: m for m in [*store.magazines(), *mags]}      # (the magazine's other issues too)
    kept = {i: store.spreads(i) or {} for i in issues}
    kept = {i: k for i, k in kept.items() if k.get("v") == VERSION and isinstance(k.get("sides"), dict)}
    looked = {}
    for m in mags:
        if m["id"] in kept and not redo:
            continue
        skip = set(inserted_pages(store, m["id"]))
        try:
            got = look(pages_dir / m["id"], [p for p in range(m["pages"]) if p not in skip])
        except Exception as e:  # noqa: BLE001 - an image that cannot be read: that issue only, and say so
            say(f"{m['title'].strip()}：页面图读不了，这一期的跨页没找（{type(e).__name__}: {e}）"[:200])
            continue
        if got is not None:     # (None: not exported yet: next time)
            looked[m["id"]] = {"v": VERSION, **got}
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
    n = run(store, mags, pages_dir, redo=a.redo, say=print)
    if n is None:
        raise SystemExit("需要 numpy：pip install numpy")
    print(f"完成：看了 {n} 期。")


if __name__ == "__main__":
    main()
