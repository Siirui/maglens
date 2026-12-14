"""Put the text boxes where the text is. Offline, no model, macOS only.

    python -m maglens.boxfix                    # every finished page that has not been checked yet
    python -m maglens.boxfix --only popeye      # issues whose title contains this
    python -m maglens.boxfix --redo             # check every page again (after changing the rules below)
    python -m maglens.boxfix --restore          # put the model's own boxes back, and leave them (until --redo)

The model's boxes are roughly right, not exactly: on about one page in eleven the whole page comes out
stretched from top to bottom, so a box sits lower the further down the page it is; on a page of vertical
text the paragraphs may be columns away from their boxes; and one model gives the two axes the other way
round on one page in thirteen. Apple's on-device text recognition (ocr.swift, built on first use into
<data_dir>/bin/ocr) gives exact boxes for horizontal lines, and maglens.vertical gets it to read vertical
ones, a column at a time. Matched to the blocks by their text, the lines show where each block is and how
far the page is stretched: a block whose text was found takes the box of its own lines, and every box of
a stretched page is put back by that much (see fix_boxes for the rules).

The model's boxes are kept in the page's meta["bbox_model"], the recognised lines in <data_dir>/ocr/
(delete that folder to have the pages read again, e.g. after changing ocr.swift or maglens.vertical).
maglens.publish does this for new pages by itself once the helper has been built, i.e. after this module
has been run by hand once. Reading the vertical text of every page of a library takes hours the first
time: that is left to this module run by hand, which goes on where it stopped.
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
import zlib
from pathlib import Path

from . import library, render
from .config import load_config
from .store import Store

VERSION = 3                     # of the rules below; pages checked with another version are checked again
OFF = "off"                     # meta["boxfix"] of a page whose model boxes were put back on purpose
TALL = "boxfix_tall"            # meta[TALL]: the page was checked by its vertical lines too, and by which (see run)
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
    "sure", "v", "far"}]}. `sure`: the line reads like that block and like nothing else on the page; `v`: it
    is a column of vertical text (one that maglens.vertical read, or one standing by itself, which the
    helper reads with the rest of the page: three letters or more in a box that is taller than it is wide);
    `far`: it lies far from the block's box, and is the block's on its words alone."""
    nb = [(b, norm(b.get("ja", ""))) for b in blocks]
    nb = [(b, jb, grams(jb)) for b, jb in nb if jb]
    texts = [norm(ln.get("text", "")) for ln in lines]
    out: dict[str, list[dict]] = {}

    def gap(box, at) -> float:  # how far a line lies from a box (0: in it, or touching it)
        return max(0, box[0] - at[2], at[0] - box[2]) + max(0, box[1] - at[3], at[1] - box[3])
    for ln, t in zip(lines, texts):
        if len(t) < 3 or not _is_box(ln.get("bbox")):
            continue
        g = grams(t)
        lx0, ly0, lx1, ly1 = ln["bbox"]
        raws = [(1.0 if t in jb else len(g & gb) / len(g), b) for b, jb, gb in nb]
        # The boxes are off, not somewhere else entirely: a line far from a block's box is half as likely
        # its own. Not a long line that reads like that block and like no other: it is that block's wherever
        # it lies (the paragraphs of a page of vertical text can be a fifth of the page from their boxes).
        only = len(t) >= 8 and sum(raw >= 0.5 for raw, _ in raws) == 1
        scored = []             # (how well it fits a block that is near, how well it fits it at all, block, far)
        for raw, b in raws:
            far = gap(b["bbox"], ln["bbox"]) > 0.15
            scored.append((raw * 0.5 if far and not (only and raw >= 0.8) else raw, raw, b, far))
        scored.sort(key=lambda v: -v[0])
        if not scored or scored[0][0] < 0.55 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.15):
            continue            # no block it reads like, or more than one it could be
        bx0, by0, bx1, by1 = scored[0][2]["bbox"]
        if scored[0][1] < 0.9 and (lx1 - lx0 > 1.5 * (bx1 - bx0) + 0.01 or ly1 - ly0 > 1.5 * (by1 - by0) + 0.01):
            continue            # far bigger than the block's box, and not its text alone: two passages read as
                                # one line (a line of its own text that is bigger says the box was too small)
        sure = (scored[0][1] >= 0.8 and len(t) >= 4 and texts.count(t) == 1
                and all(raw < 0.5 for _, raw, _, _ in scored[1:]))
        out.setdefault(scored[0][2]["id"], []).append({"bbox": ln["bbox"], "text": t, "sure": sure,
                                                       "v": bool(ln.get("v")) or ly1 - ly0 > 1.5 * (lx1 - lx0),
                                                       "far": scored[0][3]})
    # A block that is known by one line only, far from its box, may not be there: words are printed twice
    # (a headline in letters the helper cannot read, and again, small, at the head of the page; a sentence
    # of the text, and again under a picture). Two lines that are the block's alone are a paragraph, which
    # nobody prints twice. One line is the block's when its box says so: as long as the line, or as tall,
    # and beginning where it does (one of its two measures was given wrong; a copy in other letters is not
    # that size), or holding the line once its two axes are exchanged (see _turned). Or when the page does:
    # three other blocks that are not where their boxes are, so that the boxes of this page say little,
    # and a line that can only be this block's is all there is to go by.
    boxes = {b["id"]: b["bbox"] for b, _, _ in nb}

    def own(i) -> bool:
        (lx0, ly0, lx1, ly1), box = out[i][0]["bbox"], boxes[i]
        off = [abs(a - b) for a, b in zip(out[i][0]["bbox"], box)]
        tx0, ty0, tx1, ty1 = _turn(box)
        return (max(off[0], off[2]) <= 0.015 or max(off[1], off[3]) <= 0.015
                or (tx0 - 0.01 <= (lx0 + lx1) / 2 <= tx1 + 0.01 and ty0 - 0.01 <= (ly0 + ly1) / 2 <= ty1 + 0.01))
    lone = [i for i, fs in out.items() if len(fs) == 1 and fs[0]["far"] and not own(i)]
    astray = sum(i not in lone and all(gap(boxes[i], f["bbox"]) > 0.03 for f in fs) for i, fs in out.items())
    for i in lone if astray < 3 else []:
        del out[i]
    return out


def _spare(lines: list[dict], found: dict[str, list[dict]]) -> list[dict]:
    """The lines that were given to no block: too short to tell (the last two letters of a paragraph), or
    reading like more than one. -> [{"bbox", "n": how many letters, "blank": a column that was seen and
    not read (maglens.vertical says about how many letters it holds)}]"""
    taken = {tuple(f["bbox"]) for fs in found.values() for f in fs}
    out = []
    for ln in lines:
        if not _is_box(ln.get("bbox")) or tuple(ln["bbox"]) in taken:
            continue
        text = norm(ln["text"]) if isinstance(ln.get("text"), str) else ""
        blank = not text and bool(ln.get("v"))
        n = ln.get("n") if blank else len(text)
        out.append({"bbox": ln["bbox"], "n": n if isinstance(n, int) and not isinstance(n, bool) else 0, "blank": blank})
    return out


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


# Not the model's idea of where the text is: a block the admin drew on the page itself (ids given by
# server.region) is left as drawn, and the whole page standing in for a box the model left out says nothing
# about where the page's boxes are.
def _drawn(b: dict) -> bool:
    return str(b["id"]).startswith("r")


def _whole(b: dict) -> bool:
    return list(b["bbox"]) == [0, 0, 1, 1]


def _turn(bb) -> list[float]:
    return [bb[1], bb[0], bb[3], bb[2]]


def _turned(blocks: list[dict], lines: list[dict]) -> set:
    """The ids of the blocks whose box was given as [y0, x0, y1, x1] (the order one of the models is used to,
    and falls back into now and then: for a whole page, or for some of its blocks). Only when the page's
    lines say so.

    A witness is a block that holds lines of its own with the two axes exchanged and none as given, in a
    box that is then the size of those lines: none of them wider or taller than it, and one as long as it
    is, the way a line runs. The size, because a box that is in the wrong place altogether holds lines of
    its block by accident when it is turned (paragraphs given one and the same band across the page:
    turned, it is a strip down the page that catches a few of their columns; big boxes laid anyhow over
    columns of body text).

    The page: at least three blocks hold lines of their own that way and none as given, one of them a
    witness; three times as many blocks hold more of their lines that way as hold fewer; and those gain
    more than twice the lines the others lose. Gained and lost block by block: a block that holds as many
    either way says nothing (body text nearly as wide as it is tall lies over most of itself when it is
    turned, and counted line by line it would outweigh every caption of the page). Then every block is
    turned but those that hold more of their lines as they were given (answers put together from two
    passes). One that holds as many either way lies across the page's diagonal, where a box and the same
    box turned have a corner in common: it goes with the page, as a block without lines does (of the 74
    such blocks in the library none was given another way than its page, as far as their lines tell).
    Unless those lines are of a size with the box as given and twice as wide, or as tall, as the box
    turned: that one was given the right way round. How wide and how tall, not where: a box that is a
    line off its text, turned, lies beside the line, and the same box as it was given, the wrong way
    round, across it.

    Some of its blocks, on a page that does not pass as a whole (as many blocks given one way as the
    other): five witnesses. Then the blocks that hold more of their lines that way, none wider or taller
    than the box turned, are turned and the others stay as they were given, those nobody read a line of
    too: there is no telling which way round they are.

    The pages of the model that never exchanges the axes are the control: see docs/DEVLOG.md, item 83,
    for what they say about each of these numbers."""
    cand = [b for b in blocks if not _drawn(b) and not _whole(b)]
    if len(cand) < 3:
        return set()

    def held(bs):               # {block id: its lines that lie in its box}
        found = match(bs, lines)
        return {b["id"]: [f for f in found.get(b["id"], [])
                          if b["bbox"][0] - 0.01 <= (f["bbox"][0] + f["bbox"][2]) / 2 <= b["bbox"][2] + 0.01
                          and b["bbox"][1] - 0.01 <= (f["bbox"][1] + f["bbox"][3]) / 2 <= b["bbox"][3] + 0.01]
                for b in bs}

    def size(fs):               # how wide and how tall these lines are, taken together
        x0, y0, x1, y1 = zip(*(f["bbox"] for f in fs))
        return max(x1) - min(x0), max(y1) - min(y0)
    given = held(cand)
    other = held([dict(b, bbox=_turn(b["bbox"])) for b in cand])
    more = {i: len(other[i]) - len(given[i]) for i in given}        # lines in the box turned than as given
    yes, no = sum(n > 0 for n in more.values()), sum(n < 0 for n in more.values())
    gain, loss = sum(n for n in more.values() if n > 0), -sum(n for n in more.values() if n < 0)
    only = [b for b in cand if other[b["id"]] and not given[b["id"]]]       # lines that way and none as given

    def fits(b) -> bool:        # the lines its box holds turned are no wider and no taller than it is then
        w, h = size(other[b["id"]])
        return w <= 1.2 * (b["bbox"][3] - b["bbox"][1]) + 0.01 and h <= 1.2 * (b["bbox"][2] - b["bbox"][0]) + 0.01

    def long(b) -> bool:        # ... and one of them is as long as it is then, the way the line runs
        return any(f["bbox"][3] - f["bbox"][1] >= 0.6 * (b["bbox"][2] - b["bbox"][0]) if f["v"]
                   else f["bbox"][2] - f["bbox"][0] >= 0.6 * (b["bbox"][3] - b["bbox"][1]) for f in other[b["id"]])
    witnesses = sum(fits(b) and long(b) for b in only)
    if len(only) >= 3 and witnesses and yes >= 3 * no and gain >= 2 * loss + 3:      # the page
        def right(b) -> bool:   # as many either way, and they are of the size of the box as given
            w, h = size(given[b["id"]] + other[b["id"]])
            bw, bh = b["bbox"][2] - b["bbox"][0], b["bbox"][3] - b["bbox"][1]
            return w <= 1.2 * bw and h <= 1.2 * bh and (w > 2 * bh or h > 2 * bw)
        return {b["id"] for b in cand
                if more[b["id"]] > 0 or (more[b["id"]] == 0 and not (given[b["id"]] and right(b)))}
    if witnesses < 5:
        return set()
    return {b["id"] for b in cand if more[b["id"]] > 0 and fits(b)}         # some of its blocks


# Lines that reach further than this are not one block the size of a box that wide and that tall: far bigger
# taken together (3. of fix_boxes puts no box there), or far wider, or far taller (4. moves none there).
def _far_bigger(u: list[float], w: float, h: float) -> bool:
    return (u[2] - u[0]) * (u[3] - u[1]) > 2.5 * w * h + 0.0005


def _far_longer(u: list[float], w: float, h: float) -> bool:
    return u[2] - u[0] > 1.6 * w + 0.02 or u[3] - u[1] > 1.6 * h + 0.02


def _one_place(blocks: list[dict], found: dict[str, list[dict]]) -> None:
    """Take out of `found` the lines of a block that are not where the block is, when the lines that are
    surely its own lie too far apart to be one block the size of its box: words are printed twice (a
    sentence of the text again under a picture, or in big letters across the page), and a paragraph runs on
    in another part of the page. A long line that reads like one block only is that block's wherever it
    lies (see match), and 3. and 4. of fix_boxes go by all the lines of a block: with one such line far
    away, a box that is a few lines off its text would stay there.

    The lines far from the box, and the others. The block is where its box is when the lines there hold as
    much of its text as those far away, or more: the lines far away are nobody's. It is far from its box
    when the lines there hold more of it, and lie where 4. or 3. can put the box (no wider and no taller
    than it by much; or not much bigger, and holding enough of the text to go by): the others are nobody's.
    Else there is no telling, and nothing is taken out.

    By the box as it was given: how far the page is stretched is not known yet (that is worked out from
    where the blocks are found)."""
    for b in blocks:
        fs = found.get(b["id"], [])
        mine = [f for f in fs if f["sure"]]
        here, away = [f for f in mine if not f["far"]], [f for f in mine if f["far"]]
        w, h = b["bbox"][2] - b["bbox"][0], b["bbox"][3] - b["bbox"][1]
        if not (here and away and _far_bigger(_union(mine), w, h)):
            continue
        there = _union(away)
        if _cover(here, b) >= _cover(away, b):
            far = False
        elif not _far_longer(there, w, h) or (_cover(away, b) >= 0.8 and not _far_bigger(there, w, h)):
            far = True
        else:
            continue
        found[b["id"]] = [f for f in fs if f["far"] == far]


def _towards(box: list[float], near: list[dict], mine: list[dict], whole: list[dict] = (),
             others: list[dict] = ()) -> list[float] | None:
    """4. (see fix_boxes): `box` changed the least that takes these lines in. `near`: the block's lines at
    the box; `mine`: the lines that are surely its own, wherever they lie; `whole`: all the lines given to
    it, when together they hold nearly all of its text; `others`: lines that are surely other blocks'.

    Along its lines a block is as wide as they are; lines that were not read are before or after those that
    were (above or under them; to the left or right of columns). That way the box is made bigger, towards
    the lines: what it held stays in it, for the text that was not read is as likely there as anywhere.
    Not when the lines are further from it than it is tall (wide): then it was in the wrong place, and is
    moved, keeping its size (or as big as the lines, when they are bigger). Either way it ends where
    another block's lines begin: a block is in one piece.
    None: the lines are in it as it is, or lie too far apart to be one block the size of this box (the same
    words in two places)."""
    def moved(lines):
        if not lines:
            return None
        u = _union(lines)
        if _far_longer(u, box[2] - box[0], box[3] - box[1]):
            return None
        new = list(box)
        for lo, hi, air in ((0, 2, 0.004), (1, 3, 0.003)):
            size = box[hi] - box[lo]
            before, after = box[lo] - u[lo], u[hi] - box[hi]    # how far they reach out of it at either end
            if before <= 0.006 and after <= 0.006:
                continue        # in it, near enough
            if (before > 0.006 and after > 0.006) or u[hi] - u[lo] + 2 * air >= size:
                new[lo], new[hi] = u[lo] - air, u[hi] + air     # as wide (as tall) as the lines
            elif before > 0.006:
                new[lo], new[hi] = u[lo] - air, u[lo] - air + size
            else:
                new[lo], new[hi] = u[hi] + air - size, u[hi] + air
        if new == list(box):
            return None
        columns = sum(f.get("v", False) for f in lines) * 2 > len(lines)
        (lo, hi, air), (olo, ohi) = ((0, 2, 0.004), (1, 3)) if columns else ((1, 3, 0.003), (0, 2))
        mid = lambda bb, i, j: (bb[i] + bb[j]) / 2      # noqa: E731
        if max(u[lo] - box[hi], box[lo] - u[hi]) <= box[hi] - box[lo]:
            new[lo], new[hi] = min(new[lo], box[lo]), max(new[hi], box[hi])
        beside = [o["bbox"] for o in others             # other blocks' lines, as far as the box reaches sideways
                  if min(box[olo], new[olo]) <= mid(o["bbox"], olo, ohi) <= max(box[ohi], new[ohi])]
        new[hi] = max(u[hi] + air, min([new[hi]] + [o[lo] - 0.002 for o in beside if u[hi] < mid(o, lo, hi) <= new[hi]]))
        new[lo] = min(u[lo] - air, max([new[lo]] + [o[hi] + 0.002 for o in beside if new[lo] <= mid(o, lo, hi) < u[lo]]))
        return new
    # one short line away from the box is too little to go by: two lines, or eight letters, or the lines
    # given to it holding its text from beginning to end
    far = [f for f in mine if f not in near]
    if not (len(mine) >= 2 or sum(len(f["text"]) for f in mine) >= 8):
        far = []
    far += [f for f in whole if f not in near and f not in far]
    return (far and moved(near + far)) or moved(near)


def fix_boxes(blocks: list[dict], lines: list[dict]) -> tuple[dict[str, list[float]], dict]:
    """-> ({block id: corrected box} for the boxes that move, what was found out about the page)

    Five things move a box, each only on evidence that is hard to get by accident:
    0. the boxes of the page, or of some of its blocks, were given with the two axes exchanged: see
       _turned;
    1. the whole page is stretched from top to bottom: blocks found for sure say so, and say the same, and
       it brings the lines into the boxes (a block whose own lines are where its box was stays there);
    2. lines of the block lie where the box (after 1) is: the box is drawn around them (drawn in only when
       nearly all of its text was read; otherwise it may grow, not shrink);
    3. the block was found for sure somewhere else: lines that read like it and like nothing else on the
       page, when the lines at the box hold less of its text than they do, or too little to go by (the
       same words in two places: see _one_place);
    4. too little of the block was read for 2 and 3, but lines of its own reach out of the box or lie
       beside it: the box is moved the least that takes them in (see _towards), and 2 is tried there."""
    twice = Counter(str(b.get("id")) for b in blocks)       # two blocks with one id: no telling them apart later
    blocks = [b for b in blocks if b.get("id") and twice[str(b["id"])] == 1 and _is_box(b.get("bbox"))]
    given = {b["id"]: b["bbox"] for b in blocks}
    turned = _turned(blocks, lines)                             # 0.
    blocks = [dict(b, bbox=_turn(b["bbox"])) if b["id"] in turned else b for b in blocks]
    found = match(blocks, lines)
    _one_place(blocks, found)
    spare = _spare(lines, found)
    drawn, whole = _drawn, _whole
    sure = {}                   # where a block is, by lines that can be nothing else: (box, share of its text,
    for b in blocks:            # whether that is as good as all of it, whether they are columns side by side)
        fs = [f for f in found.get(b["id"], []) if f["sure"]]
        if fs and _cover(fs, b) >= 0.8:
            sure[b["id"]] = (_union(fs), _cover(fs, b), _all(fs, b), len(fs) > 1 and all(f["v"] for f in fs))
    mid = lambda bb: (bb[1] + bb[3]) / 2        # noqa: E731
    # How far down the page a block is and how far down it was said to be: by its middle. Columns that
    # stand side by side by their top and their bottom, each for itself: a block is as tall as its columns
    # however many of them were read, and a box that is simply taller than its text (half a shift, by its
    # middle) then gives one that is in place and one that is not, where a page that is off gives two that
    # are off alike. One column by itself (a heading, which the helper reads with the rest of the page) is
    # a line like any other, by its middle: read in part it is as tall as the part, and by its two ends it
    # would be of another kind than every line beside it, with none to bear it out (see below).
    pts, kinds = [], []
    for b in blocks:
        if b["id"] in sure and not drawn(b) and not whole(b):
            u, columns = sure[b["id"]][0], sure[b["id"]][3]
            pts += [(b["bbox"][1], u[1]), (b["bbox"][3], u[3])] if columns else [(mid(b["bbox"]), mid(u))]
            kinds += ["top", "bottom"] if columns else ["middle"]
    a, c = _fit(pts) if pts else (1.0, 0.0)
    before = statistics.median(abs(t - m) for m, t in pts) if pts else 0.0
    left = [abs(t - (a * m + c)) for m, t in pts]
    after = statistics.median(left) if left else 0.0
    # Under 1% of the page nobody sees it. And the blocks have to agree, or it is not the page that is off:
    # most of them roughly, and at least two that are well apart on the page closely. Two of a kind: the
    # top and the bottom of columns that stand side by side are well apart and say nothing (boxes a little
    # taller than their text at both ends fit a page that is squeezed exactly); the tops of two tiers do.
    close = [(k, m) for (m, _), k, v in zip(pts, kinds, left) if v < 0.006]
    apart = any(max(ms) - min(ms) >= 0.2 for ms in ([m for k, m in close if k == kind] for kind in set(kinds)) if ms)
    agree = apart and sum(v < 0.012 for v in left) >= 0.6 * len(left)
    # Pages come out stretched by as much as a quarter (beyond 0.7 and 1.3 it is something else). More
    # than a fifth is believed when the blocks that lines were found for hold seven tenths of the page's
    # text: a few blocks that are far out and a few that are in place fit a page squeezed by a quarter as
    # well, and the blocks nobody has read a line of go where the others say, unseen (columns of body text
    # before the page's vertical text is read, or that could not be read: boxes that were right, moved off
    # their text). On the two pages of the library where that happened they held about half of the text
    # and more; on six of the seven that are squeezed, a quarter of it at most.
    text = lambda bs: sum(len(norm(b.get("ja", ""))) for b in bs if not drawn(b) and not whole(b))    # noqa: E731
    heard = text(b for b in blocks if found.get(b["id"])) >= 0.7 * text(blocks)
    lo, hi = (0.7, 1.3) if heard else (0.8, 1.2)
    ok = bool(agree and before > 0.01 and after < 0.5 * before and lo < a < hi)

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
    stats = {"blocks": len(blocks), "anchors": len(pts), "moved": 0, "turned": len(turned),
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
            u, _, whole, _ = sure[blk["id"]]
            w, h = x1 - x0, (y1 - y0) * sa
            if _far_bigger(u, w, h):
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
        if tight is None and here < 0.8 and not whole(blk):     # 4.
            there = _towards(want, near, [f for f in fs if f["sure"]], fs if _cover(fs, blk) >= 0.8 else (),
                             [f for i, of in found.items() if i != blk["id"] for f in of if f["sure"]])
            if there:
                want, near = there, at(there)
                here = _cover(near, blk)
        if tight is None and here >= 0.8:                       # 2.
            # nobody's lines that lie wholly in the box are its own too (not one that only reaches into it:
            # a neighbouring column read as one tall line; not when the box is the whole page; and not one
            # that holds more letters than there are left of the block's text that were not read). A
            # column that was seen and not read only right beside columns of its own: the letter or two
            # a paragraph ends in, which are too few to be read (those of the paragraph before it, which
            # a box that is too wide holds too, stand beside that one's columns).
            room = len(norm(blk.get("ja", ""))) * (1 - _cover(near, blk, each=True)) + 3
            beside = lambda bb: any(                                                    # noqa: E731
                f["v"] and max(bb[0] - f["bbox"][2], f["bbox"][0] - bb[2]) <= 1.5 * (bb[2] - bb[0])
                and min(bb[3], f["bbox"][3]) > max(bb[1], f["bbox"][1]) for f in near)
            inside = [] if whole(blk) else [
                sp for sp in spare if sp["n"] <= room and (not sp["blank"] or beside(sp["bbox"]))
                and want[0] - 0.005 <= sp["bbox"][0] and sp["bbox"][2] <= want[2] + 0.005
                and want[1] - 0.005 <= sp["bbox"][1] and sp["bbox"][3] <= want[3] + 0.005]
            tight = _union(near + inside)
            if not _all(near, blk):             # part of it was not read: the box may grow, not shrink
                tight = [min(tight[0], want[0]), min(tight[1], want[1]), max(tight[2], want[2]), max(tight[3], want[3])]
        if tight:               # with a little air around the letters
            want = [tight[0] - 0.004, tight[1] - 0.003, tight[2] + 0.004, tight[3] + 0.003]
        bb = [round(min(1.0, max(0.0, v)), 4) for v in want]
        if bb != [round(v, 4) for v in given[blk["id"]]] and bb[0] < bb[2] and bb[1] < bb[3]:
            out[blk["id"]] = bb
    stats["moved"] = len(out)
    return out, stats


def restore(data: dict) -> bool:
    """Put the model's own boxes back. -> whether any box changed"""
    meta = data.get("meta") or {}
    model = meta.pop("bbox_model", None) or {}
    meta.pop("boxfix", None)
    meta.pop(TALL, None)
    for b in data.get("blocks") or []:
        if isinstance(b, dict) and str(b.get("id")) in model:
            b["bbox"] = model[str(b["id"])]
    return bool(model)


def apply(data: dict, lines: list[dict], tall: str | bool = False) -> dict:
    """Correct the boxes of one page in place, from the model's own boxes whatever was done to them before.
    `tall`: the page's vertical lines are among `lines` (it has been read for them, whether it has any, and
    whether it was read to the end), and which they are (_stamp): written down with the page, which is
    then not checked again for them.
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
    if tall:
        meta[TALL] = tall if isinstance(tall, str) else 1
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


def lines_file(data_dir: Path, mag_id: str, tall: bool = False) -> Path:
    """Where the recognised lines of an issue's pages are kept (`tall`: its vertical lines, which
    maglens.vertical reads)."""
    return data_dir / "ocr" / f"{'vert' if tall else 'ocr'}_{mag_id}.jsonl"


def cached_lines(cache: Path, at: dict | None = None) -> dict[int, list[dict]]:
    """The lines written down for each page. `at`: {page: when it was translated}, for lines that are good
    for one translation of a page only (the vertical ones: maglens.vertical keeps a column where it reads
    as words of the page, as the model read it then): those written down for another are left out."""
    return {page: r["lines"] for page, r in _records(cache, at)}


def _records(cache: Path, at: dict | None):
    """What is written down in a lines file, in the order it was written: (page, record). Of a page written
    down more than once the last counts. `at`: as cached_lines takes it."""
    if not cache.exists():
        return
    # (errors: a record cut off in the middle of a character is one bad line, not a bad file)
    for line in cache.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            r = json.loads(line)
            page = int(r["page"]) if "page" in r else int(Path(r["path"]).name[:4])
            good = isinstance(r["lines"], list) and (at is None or (page in at and r.get("at") == at[page]))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue            # a line cut off by an interrupted run
        if good:
            yield page, r


def skipped(cache: Path, at: dict | None = None) -> set[int]:
    """The pages whose lines (cached_lines, with the same `at`) are written down with "skip": the helper
    could make nothing of the page as it is (its own lines), or the page's vertical text was not read to
    the end (what was read of it is used). boxfix --redo has them tried again."""
    out: set[int] = set()
    for page, r in _records(cache, at):
        (out.add if r.get("skip") else out.discard)(page)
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


def _known(blocks) -> object:
    """-> whether a text is words of this page as the model read it (text -> bool): more than half of it."""
    have: set[str] = set()
    for b in blocks if isinstance(blocks, list) else []:
        if isinstance(b, dict) and isinstance(b.get("ja"), str):
            have |= grams(norm(b["ja"]))

    def known(text) -> bool:
        t = norm(text) if isinstance(text, str) else ""
        g = grams(t)
        return len(t) >= 3 and len(g & have) >= 0.55 * len(g)
    return known


def _stamp(lines: list[dict]) -> str:
    """Which vertical lines these are: how many, and a checksum of what they say and where they lie. Kept
    with the page whose boxes were worked out from them (meta[TALL])."""
    rows = sorted((str(ln.get("text") or ""), *(round(float(v), 4) for v in ln["bbox"]))
                  for ln in lines if isinstance(ln, dict) and _is_box(ln.get("bbox")))
    return f"{len(rows)}:{zlib.crc32(repr(rows).encode('utf-8')):08x}"


def _tall(data: dict):
    """Which vertical lines the page's boxes were worked out with (_stamp). None: without any."""
    meta = data.get("meta")
    return (meta.get(TALL) or None) if isinstance(meta, dict) else None


def run(data_dir: Path, store: Store, mags: list[dict], pages_dir: Path, build: bool = True, redo: bool = False,
        say=None, tall: str = "new") -> int | None:
    """Correct the boxes of every finished page of `mags` that has not been checked with these rules.
    -> pages whose boxes moved, or None when text recognition is not available here.

    `tall`: whose vertical text is read now (maglens.vertical; a second or two a page, and it needs
    numpy): "new", pages that have never been checked (what an export does for a new issue); "all", every
    page whose vertical text has not been read yet, checked before or not (run by hand: hours for a library
    the first time, and it goes on where it stopped); "", none. Vertical lines read before are used
    whichever it is: a page checked without them, or with others, is checked again once they are there
    (meta[TALL] says which it was checked with), so a run that was stopped between reading a page and
    correcting it loses nothing.
    A page whose vertical text was read for another saving of it (translated again; a block drawn by hand
    added to it) is read again whichever it is: those lines are of no use for it as it is now.
    A page whose vertical text was to be read now and could not be (there is no numpy here; reading came
    to nothing; its picture is not at hand) is corrected by the lines that were read, as it would have been
    without: one that has never been checked is not marked as checked then, so that the next run reads it
    (an export reads only what has never been checked). When reading vertical text comes to nothing three
    pages in a row (vertical.Stuck), no more of it is read in this run, and the issues that are left are
    gone through all the same, by the lines there are. A page the helper could not read as it is has no
    lines at all, and is not shown to it again column by column.
    A page whose boxes were worked out with vertical lines (meta[TALL]) is not corrected again without
    any: where there are none for it as it is now (they are for another saving of it and it could not be
    read again; their file is gone, and this run does not read the page), it is left as it is until it
    has been read. Corrected by the other lines alone, its vertical text would lose what they did for it.

    `redo`: pages that were checked are checked again, and those the helper could not read are tried
    again. The ones whose vertical text was not read to the end only where it is read again now ("all",
    and numpy is there), and what was read of them before is kept: it stands, and is used, where they are
    not read again, when they cannot be read this time, and when less of them is (vertical.read_pages)."""
    exe = helper(data_dir, build)
    if exe is None:
        return None
    vertical = None
    if tall:
        try:
            from . import vertical      # numpy: on the machine that translates and exports
        except ImportError:
            if say:
                say("本机没装 numpy，竖排文字这次不读（横排照常校正）")
    total, weary = 0, False     # weary: reading vertical text came to nothing, and is left for another run
    for m in mags:
        cache, vcache = lines_file(data_dir, m["id"]), lines_file(data_dir, m["id"], tall=True)
        reads = bool(vertical) and tall == "all"
        if redo:
            forget_unread(cache)
        pages = [r for r in store.all_pages(m["id"]) if isinstance(r["data"], dict)]
        at = {r["page"]: r["updated"] for r in pages}
        upright = cached_lines(vcache, at)
        again = skipped(vcache, at) if redo and reads else set()            # not read to the end: tried again
        # read for another saving of the page (a block drawn by hand since, say): read again
        stale = {page for page, _ in _records(vcache, None)} - upright.keys() if tall else set()
        rows = [r for r in pages if redo or _mark(r["data"]) not in (VERSION, OFF)
                or (_mark(r["data"]) == VERSION and (_tall(r["data"]) != _stamp(upright[r["page"]])
                                                     if r["page"] in upright else reads or r["page"] in stale))]
        if not rows:
            continue
        stuck = False
        try:
            lines = read_lines(exe, m, [r["page"] for r in rows], pages_dir, cache)
        except Stuck as e:      # use what was read, then stop: it would be the same with every issue
            lines, stuck = e.lines, True
        # the helper makes nothing of these as they are: they are not shown to it again column by column
        unreadable = skipped(cache) if tall else set()
        want, todo = set(), {}  # the pages whose vertical text is to be read now; what the reader is told of each
        for r in rows if tall else []:
            n = r["page"]
            if (n in upright and n not in again) or n not in lines or n in unreadable \
                    or not (reads or _mark(r["data"]) is None or n in stale):
                continue
            want.add(n)
            if vertical:        # (without numpy there is no reading them here: they are for a run that can)
                known = _known(r["data"].get("blocks"))
                todo[n] = ([ln["bbox"] for ln in lines[n] if isinstance(ln, dict) and _is_box(ln.get("bbox"))
                            and known(ln.get("text"))], known, r["updated"])
        fresh, partly = {}, set()
        if todo and not stuck and not weary:
            if say and len(todo) >= 20:
                say(f"{m['title'].strip()}：读 {len(todo)} 页的竖排文字，每页一两秒……")
            try:
                fresh = vertical.read_pages(exe, m, todo, pages_dir, vcache, partly=partly,
                                            had={n: upright[n] for n in again & todo.keys()})
            except vertical.Stuck as e:     # the rest is corrected by the lines there are, and read another time
                fresh, weary = e.lines, True
                if say:
                    say("读竖排文字时文字识别没有反应（或者内存、磁盘出了问题），这一次不再读竖排，各页先按已有的行校正")
            upright.update(fresh)
        checked = moved = boxes = stretched = odd = unread = later = kept = 0
        for r in rows:
            n = r["page"]
            if n not in lines:
                unread += 1     # no image, or it could not be read: try again next time
                continue
            wait = n in want and n not in upright       # its vertical text was to be read now, and could not be
            later += wait
            stamp = _stamp(upright[n]) if n in upright else False
            if _mark(r["data"]) == VERSION and not redo and not (stamp and _tall(r["data"]) != stamp):
                continue        # checked, and there is nothing new to check it by
            if _tall(r["data"]) and n not in upright:
                kept += not wait        # worked out with vertical lines, and there are none for the page as it is
                continue                # now (a block drawn by hand since; their file is gone): left as it is
                                        # until it has been read again
            was = Store.marks(r["data"])
            try:
                st = apply(r["data"], lines[n] + upright.get(n, []), tall=stamp)
                if wait and was[0] is None:
                    del r["data"]["meta"]["boxfix"]     # not checked yet: the next run reads it, and checks it
            except Exception:   # noqa: BLE001 - a page that is not what it should be: that page only
                odd += 1
                continue
            if not store.set_page_data(m["id"], n, r["data"], r["updated"], was):
                continue        # translated again, or its boxes put back, meanwhile: next time
            checked += 1
            moved += st["moved"] > 0
            boxes += st["moved"]
            stretched += st["y"]["applied"]
        total += moved
        if say:
            say(f"{m['title'].strip()}：查了 {checked} 页，{stretched} 页整页偏了，挪了 {moved} 页上的 {boxes} 个框"
                + (f"；{unread} 页的图没读出来，下次再试" if unread else "")
                + (f"；{later} 页的竖排这次没读成，下次再读（还没校正过的先按横排的行校正）" if later else "")
                + (f"；{kept} 页按竖排校正过、现在没有它的竖排行，先不动（python -m maglens.boxfix 会重读）" if kept else "")
                + (f"；{len(partly)} 页的竖排没读全（--redo 再试）" if partly else "")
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
    n = run(cfg.data_dir, store, mags, pages_dir, redo=a.redo, say=print, tall="all")
    if n is None:
        raise SystemExit("这台机器上用不了：需要 macOS 和 Swift 编译器（xcode-select --install）。")
    print(f"完成：{n} 页的框挪了位置。上线要再跑一次导出和同步（deploy/sync.sh）。")


if __name__ == "__main__":
    main()
