"""Vertical text read a column at a time (maglens.vertical). No text recognition here: a stand-in says what
the helper would."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

pytest.importorskip("numpy")
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from maglens import boxfix, vertical  # noqa: E402
from maglens.store import Store  # noqa: E402

W, H = 800, 1200                # a page picture (the columns are looked for at half this size)
LETTER, PITCH = 20, 26          # a letter and the distance from one to the next, in its pixels


def column(d, x, y, n, commas=(), ink=0):
    """`n` letters one under the other from (x, y); `commas`: places that hold a comma (a small mark at the
    top right of the letter's place, and a gap of nearly a letter under it)."""
    for i in range(n):
        if i in commas:
            d.rectangle([x + 13, y + i * PITCH, x + LETTER - 1, y + i * PITCH + 6], fill=ink)
            continue
        d.rectangle([x, y + i * PITCH, x + LETTER - 1, y + i * PITCH + LETTER - 1], fill=ink)
        d.rectangle([x + 4, y + i * PITCH + 4, x + 15, y + i * PITCH + 15], fill=255 - ink)     # mostly paper, as letters are


def page(dark=False):
    """Three columns of twelve letters at x = 600, 560, 520 (the middle one with a comma in it), a line of
    letters from left to right, a rule and a grey photo."""
    paper, ink = (0, 255) if dark else (255, 0)
    im = Image.new("L", (W, H), paper)
    d = ImageDraw.Draw(im)
    for n, x in enumerate((600, 560, 520)):
        column(d, x, 200, 12, commas=(5,) if n == 1 else (), ink=ink)
    for i in range(12):                                             # horizontal text: not a column
        d.rectangle([100 + i * PITCH, 800, 100 + i * PITCH + LETTER - 1, 819], fill=ink)
    d.rectangle([300, 200, 302, 600], fill=ink)                     # a rule
    d.rectangle([80, 200, 240, 520], fill=120)                      # a photo
    return im


def half(im):
    return np.asarray(im.resize((W // 2, H // 2), Image.BOX), dtype=np.float32)


def test_the_columns_of_a_page_are_found():
    cols, whole = vertical.find_columns(half(page()))
    assert [c["box"][0] * 2 for c in cols] == [600, 560, 520] and whole     # from right to left
    for c in cols:
        x0, y0, x1, y1 = (v * 2 for v in c["box"])
        assert (x1 - x0, y0, y1) == (LETTER, 200, 200 + 11 * PITCH + LETTER) and not c["dark"]
    # what has been read already is not looked at again
    taken = [[590 / W, 190 / H, 630 / W, 520 / H]]
    assert [c["box"][0] * 2 for c in vertical.find_columns(half(page()), taken)[0]] == [560, 520]
    # white letters on black
    cols, _ = vertical.find_columns(half(page(dark=True)))
    assert [c["box"][0] * 2 for c in cols] == [600, 560, 520] and all(c["dark"] for c in cols)
    # a page of photos has none
    noise = np.random.default_rng(1).integers(0, 255, (H // 2, W // 2)).astype(np.float32)
    assert vertical.find_columns(noise) == ([], True)
    # the letter or two a paragraph ends in, after its last column: too short to read, worth knowing of
    im = page()
    column(ImageDraw.Draw(im), 480, 200, 2)
    column(ImageDraw.Draw(im), 400, 700, 2)             # two letters by themselves: nothing
    cols, _ = vertical.find_columns(half(im))
    assert [(c["box"][0] * 2, bool(c.get("short"))) for c in cols] == [(600, False), (560, False), (520, False), (480, True)]
    # ... not with the rest of a column under them: the name of who speaks, at the head of the next paragraph
    column(ImageDraw.Draw(im), 480, 280, 8)
    cols, _ = vertical.find_columns(half(im))
    assert [(c["box"][0] * 2, c["box"][1] * 2, bool(c.get("short"))) for c in cols][3:] == [(480, 280, False)]
    # (whether that column is to be read yet or was read with the rest of the page)
    cols, _ = vertical.find_columns(half(im), [[470 / W, 270 / H, 510 / W, 500 / H]])
    assert [(c["box"][0] * 2, bool(c.get("short"))) for c in cols] == [(600, False), (560, False), (520, False)]


def test_a_page_that_holds_more_than_can_be_looked_through(tmp_path, monkeypatch):
    """A pattern, a photo of cloth: thousands of strips that are no letters. The page is not given up for
    having them (its text is there too): the tallest columns are read, and the page is written down as one
    that was not read to the end, which is said, and which boxfix --redo has read again."""
    im = page()
    for x in (480, 640):                                # two more columns, half as tall, on either side
        column(ImageDraw.Draw(im), x, 200, 6)
    monkeypatch.setattr(vertical, "MAX_COLUMNS", 3)
    cols, whole = vertical.find_columns(half(im))
    assert [c["box"][0] * 2 for c in cols] == [600, 560, 520] and not whole
    monkeypatch.setattr(vertical, "MAX_COLUMNS", 5)
    cols, whole = vertical.find_columns(half(im))
    assert [c["box"][0] * 2 for c in cols] == [640, 600, 560, 520, 480] and whole
    monkeypatch.setattr(vertical, "MAX_PIECES", 3)      # too many pieces to put together: nothing to go by
    assert vertical.find_columns(half(im)) == ([], False)

    monkeypatch.undo()
    monkeypatch.setattr(vertical, "MAX_COLUMNS", 3)
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    monkeypatch.setattr(vertical, "_recognise", stand_in(["ひとりで読めた縦書きの行"] * 3))
    got, done = vertical.read_columns(Path("ocr"), im.convert("RGB"), [], known)
    assert [round(ln["bbox"][0] * W) for ln in got] == [600, 560, 520] and not done
    (tmp_path / "pages" / "x").mkdir(parents=True)
    im.save(tmp_path / "pages" / "x" / f"0000_{vertical.WIDTH}.webp", lossless=True)
    cache, partly = boxfix.lines_file(tmp_path, "x", tall=True), set()
    got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {0: ([], known, 5.0)}, tmp_path / "pages", cache, partly)
    assert len(got[0]) == 3 and partly == {0} and '"skip": true' in cache.read_text()
    assert boxfix.cached_lines(cache, {0: 5.0}) == got and boxfix.skipped(cache, {0: 5.0}) == {0}     # --redo: again


def test_a_column_is_cut_into_its_letters():
    gray = half(page())
    ink, _ = vertical.ink_mask(gray)
    x0, y0, x1, y1 = vertical.find_columns(gray)[0][0]["box"]
    part = ink[y0:y1, x0:x1]
    pitch = vertical._pitch(part.sum(axis=1), x1 - x0)
    assert pitch == PITCH // 2
    cells = vertical._cells(part.any(axis=1), pitch)
    assert len(cells) == 12 and all(8 <= b - a <= 14 for a, b in cells)


def test_columns_laid_out_as_lines_and_by_themselves():
    im = page()
    gray = half(im)
    ink, _ = vertical.ink_mask(gray)
    cols, _ = vertical.find_columns(gray)
    pic, where = vertical.reflow(im, ink, cols)
    assert [n for n, _, _ in where] == [0, 1, 2]
    assert all(b0 > a1 for (_, _, a1), (_, b0, _) in zip(where, where[1:]))     # one under the other, apart
    for _, y0, y1 in where:                     # each line holds its column's letters, left to right
        row = np.asarray(pic)[y0:y1].min(axis=0) < 128
        assert 11 <= int(np.diff(row.astype(np.int8)).clip(0).sum()) <= 13
    one = vertical.alone(im, ink, cols[0], 20)
    assert one.width == one.height
    rows = np.nonzero((np.asarray(one) < 128).any(axis=1))[0]
    assert abs((rows[-1] - rows[0]) / 12 - 20) < 2      # its letters 20 pixels apart


def stand_in(texts, seen=None):
    """A helper that reads every line of a laid out picture as the next of `texts` (top to bottom), and a
    column by itself as "ひとりで読めた縦書きの行"."""
    def recognise(exe, images, wait=120):
        out = {}
        for f in images:
            if seen is not None:
                seen.append(Path(f).name)
            a = np.asarray(Image.open(f).convert("L")) < 128
            if Path(f).name.startswith("r"):
                rows = a.any(axis=1)
                edges = np.nonzero(np.diff(np.concatenate([[0], rows.astype(np.int8), [0]])))[0]
                out[str(f)] = [{"text": texts[i], "conf": 0.5, "bbox": [0.05, y0 / a.shape[0], 0.9, y1 / a.shape[0]]}
                               for i, (y0, y1) in enumerate(zip(edges[::2], edges[1::2]))]
            else:
                ys, xs = np.nonzero(a)
                out[str(f)] = [{"text": "ひとりで読めた縦書きの行", "conf": 1.0,
                                "bbox": [xs.min() / a.shape[1], ys.min() / a.shape[0], xs.max() / a.shape[1], ys.max() / a.shape[0]]}]
        return out
    return recognise


def test_columns_are_read_one_way_or_the_other(monkeypatch):
    known = boxfix._known([{"ja": "右の列に書いてある文章です。ひとりで読めた縦書きの行。左の列も同じように読めました"}])
    seen = []
    monkeypatch.setattr(vertical, "_recognise", stand_in(["右の列に書いてある文章です", "よめないもじ", "左の列も同じように読めました"], seen))
    got, whole = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert whole and [ln["text"] for ln in got] == ["右の列に書いてある文章です", "ひとりで読めた縦書きの行", "左の列も同じように読めました"]
    assert [round(ln["bbox"][0] * W) for ln in got] == [600, 560, 520] and all(ln["v"] == 1 for ln in got)
    assert all(abs(ln["bbox"][1] * H - 200) < 1 and abs(ln["bbox"][3] * H - 506) < 1 for ln in got)
    assert seen == ["r0.png", "a20_1.png"]      # only the column that did not come out as words of the page

    # a helper that gives nothing back, or does not come back, is not a page without vertical text
    monkeypatch.setattr(vertical, "_recognise", lambda exe, images, wait=120: {})
    assert vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known) is None
    monkeypatch.setattr(vertical, "_recognise", lambda exe, images, wait=120: None)
    assert vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known) is None
    assert vertical.read_columns(Path("ocr"), Image.new("RGB", (W, H), "white"), [], known) == ([], True)

    # the picture of the columns laid out as lines is one it makes nothing of: each is tried by itself
    both = stand_in([])
    monkeypatch.setattr(vertical, "_recognise",
                        lambda exe, images, wait=120: {} if Path(images[0]).name.startswith("r") else both(exe, images))
    got, whole = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert whole and [ln["text"] for ln in got] == ["ひとりで読めた縦書きの行"] * 3


def test_a_column_that_is_seen_and_not_read_comes_without_text(monkeypatch):
    """Where it stands beside one that was read: letters the helper could not make out, or the end of a
    paragraph (boxfix keeps them in the block's box). Not a strip of a photo somewhere else."""
    known = boxfix._known([{"ja": "右の列に書いてある文章です"}])
    monkeypatch.setattr(vertical, "_recognise", stand_in(["右の列に書いてある文章です", "よめないもじ", "よめないもじ"]))
    got, whole = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert whole and [(round(ln["bbox"][0] * W), ln["text"]) for ln in got] == [(600, "右の列に書いてある文章です"), (560, "")]
    assert got[1]["n"] == 12 and got[1]["v"] == 1       # (the third does not stand beside one that was read)

    im = page()
    column(ImageDraw.Draw(im), 480, 200, 2)             # two letters after the last column
    known = boxfix._known([{"ja": "右の列に書いてある文章です。ひとりで読めた縦書きの行。左の列も同じように読めました"}])
    seen = []
    monkeypatch.setattr(vertical, "_recognise", stand_in(["右の列に書いてある文章です", "よめないもじ", "左の列も同じように読めました"], seen))
    got, whole = vertical.read_columns(Path("ocr"), im.convert("RGB"), [], known)
    assert [(round(ln["bbox"][0] * W), bool(ln["text"])) for ln in got] == [(600, True), (560, True), (520, True), (480, False)]
    assert got[3]["n"] == 2 and abs(got[3]["bbox"][3] * H - 246) < 1 and seen == ["r0.png", "a20_1.png"]    # never shown to it
    # ... not when the column before it was not read: nothing says it is text
    monkeypatch.setattr(vertical, "_recognise", stand_in(["右の列に書いてある文章です", "よめないもじ", "よめないもじ"]))
    got, _ = vertical.read_columns(Path("ocr"), im.convert("RGB"), [], boxfix._known([{"ja": "右の列に書いてある文章です"}]))
    assert [round(ln["bbox"][0] * W) for ln in got] == [600, 560]


def test_a_helper_that_is_slow_once_is_asked_again(monkeypatch):
    """The machine was busy, or asleep, in a run that takes hours: not a page without vertical text. Twice,
    and the page is left with what was read of it, to be tried again (--redo)."""
    known = boxfix._known([{"ja": "右の列に書いてある文章です。ひとりで読めた縦書きの行。左の列も同じように読めました"}])
    reads = stand_in(["右の列に書いてある文章です", "よめないもじ", "左の列も同じように読めました"])
    asked = []

    def slow(*bad):
        def recognise(exe, images, wait=120):
            asked.append(Path(images[0]).name)
            return None if len(asked) in bad else reads(exe, images)
        return recognise
    monkeypatch.setattr(vertical, "_recognise", slow(1, 3))             # once for each picture
    got, whole = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert whole and len(got) == 3 and asked == ["r0.png", "r0.png", "a20_1.png", "a20_1.png"]
    asked.clear()
    monkeypatch.setattr(vertical, "_recognise", slow(2, 3))             # twice for the column by itself
    got, whole = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert not whole and [round(ln["bbox"][0] * W) for ln in got if ln["text"]] == [600, 520]
    assert asked == ["r0.png", "a20_1.png", "a20_1.png"]                # and it is not asked a third time


def test_a_helper_that_goes_down_over_a_picture_is_shown_the_rest_again(monkeypatch):
    """Of several pictures it gives back those before the one it went down over, and nothing says that it
    did: the columns after that one were never looked at, which is not a page read to the end. Those it
    left out are shown to it one at a time."""
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    im = page()
    for x in (480, 440, 400, 360):                      # seven columns
        column(ImageDraw.Draw(im), x, 200, 12)
    reads = stand_in(["よめないもじ"] * 7)
    asked = []

    def down_over(*bad):
        def recognise(exe, images, wait=120):
            names = [Path(f).name for f in images]
            asked.append(names)
            return reads(exe, images[:next((i for i, n in enumerate(names) if n in bad), len(names))])
        return recognise
    monkeypatch.setattr(vertical, "_recognise", down_over("a20_1.png", "a20_3.png", "a20_5.png"))
    got, whole = vertical.read_columns(Path("ocr"), im.convert("RGB"), [], known)
    assert whole and len(got) == 7 and all(ln["text"] for ln in got)
    assert asked == [["r0.png"], [f"a20_{n}.png" for n in range(7)]] + [[f"a20_{n}.png"] for n in range(1, 7)] \
        + [["a15_1.png", "a15_3.png", "a15_5.png"]]     # (those three give nothing by themselves either, at that size)

    # ... not for ever: nothing back for three in a row, each by itself, and it is not these pictures.
    # What was read is kept; the page is one that was not read to the end
    laid_out = stand_in(["ひとりで読めた縦書きの行"] + ["よめないもじ"] * 6)

    def one_and_no_more(exe, images, wait=120):         # of the columns by themselves, the first and no other
        asked.append([Path(f).name for f in images])
        return laid_out(exe, images) if Path(images[0]).name.startswith("r") else \
            reads(exe, [f for f in images if Path(f).name == "a20_1.png"])
    asked.clear()
    monkeypatch.setattr(vertical, "_recognise", one_and_no_more)
    got, whole = vertical.read_columns(Path("ocr"), im.convert("RGB"), [], known)
    assert not whole and [round(ln["bbox"][0] * W) for ln in got if ln["text"]] == [600, 560]
    assert asked == [["r0.png"], [f"a20_{n}.png" for n in range(1, 7)], ["a20_2.png"], ["a20_3.png"], ["a20_4.png"]]


def test_pages_are_read_once_and_written_down(tmp_path, monkeypatch):
    (tmp_path / "pages" / "x").mkdir(parents=True)
    for n in (0, 1, 3):
        page().save(tmp_path / "pages" / "x" / f"{n:04d}_{vertical.WIDTH}.webp")
    (tmp_path / "pages" / "x" / f"0004_{vertical.WIDTH}.webp").write_bytes(b"not a picture")
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    monkeypatch.setattr(vertical, "_recognise", stand_in(["よめないもじ"] * 3))
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    assert cache.name == "vert_x.jsonl" and cache.parent == boxfix.lines_file(tmp_path, "x").parent
    todo = {n: ([], known, 5.0) for n in (0, 1, 2, 4)}  # 2: no picture; 4: one that cannot be opened
    partly = set()
    got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", cache, partly)
    assert sorted(got) == [0, 1, 4] and len(got[0]) == 3 and got[4] == [] and partly == {4}
    assert boxfix.cached_lines(cache) == got            # as the helper's own lines are kept
    # ... with the translation they are words of: read for another one, they are not this page's lines
    assert boxfix.cached_lines(cache, {0: 5.0, 1: 6.0}) == {0: got[0]}
    cache.write_text(cache.read_text() + '{"page": 3, "lin')     # a record cut off by an interrupted run
    assert sorted(vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {3: ([], known, 5.0)}, tmp_path / "pages", cache)) == [3]
    assert sorted(boxfix.cached_lines(cache)) == [0, 1, 3, 4]
    assert boxfix.skipped(cache, {n: 5.0 for n in range(5)}) == {4}     # --redo has it tried again: the picture
    assert boxfix.skipped(cache, {n: 6.0 for n in range(5)}) == set()   # that could not be opened

    monkeypatch.setattr(vertical, "_recognise", lambda exe, images, wait=120: {})
    with pytest.raises(vertical.Stuck) as e:            # nothing back three pages in a row: of no use today
        vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {n: ([], known, 5.0) for n in (0, 1, 3)}, tmp_path / "pages",
                            tmp_path / "ocr" / "vert_y.jsonl")
    assert e.value.lines == {} and boxfix.cached_lines(tmp_path / "ocr" / "vert_y.jsonl") == {}


def test_a_page_the_helper_makes_nothing_of_is_not_tried_for_ever(tmp_path, monkeypatch):
    """Its columns give nothing, laid out or by themselves, but the helper still reads the page as it is: the
    page's doing. It is written down as having no vertical lines; boxfix --redo has it tried again."""
    (tmp_path / "pages" / "x").mkdir(parents=True)
    for n in (0, 1, 2, 3):
        page().save(tmp_path / "pages" / "x" / f"{n:04d}_{vertical.WIDTH}.webp")
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    asked = []

    def only_whole_pages(exe, images, wait=120):
        asked.append([Path(f).name for f in images])
        return {str(f): [] for f in images if Path(f).name == "page.png"}
    monkeypatch.setattr(vertical, "_recognise", only_whole_pages)
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    todo = {n: ([], known, 5.0) for n in (0, 1, 2, 3)}
    assert vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", cache) == {n: [] for n in todo}
    assert boxfix.cached_lines(cache) == {n: [] for n in todo} and '"skip": true' in cache.read_text()
    assert asked[-1] == ["page.png"]
    assert boxfix.skipped(cache, {n: 5.0 for n in todo}) == set(todo)   # boxfix --redo has them tried again
    cache.unlink()

    # a page it did not come back for twice, after reading some of it: what was read is kept, and used
    reads = stand_in(["ひとりで読めた縦書きの行", "よめないもじ", "よめないもじ"])

    def hangs_on_columns(but=("r", "p")):
        return lambda exe, images, wait=120: (reads(exe, images) if Path(images[0]).name.startswith("r")
                                              else {str(images[0]): []} if Path(images[0]).name[0] in but else None)
    monkeypatch.setattr(vertical, "_recognise", hangs_on_columns())
    got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {0: ([], known, 5.0)}, tmp_path / "pages", cache)
    assert [ln["text"] for ln in got[0]] == ["ひとりで読めた縦書きの行", ""] and '"skip": true' in cache.read_text()
    assert boxfix.cached_lines(cache, {0: 5.0}) == got and boxfix.skipped(cache, {0: 5.0}) == {0}
    cache.unlink()
    # ... unless it no longer reads the page as it is either: its own doing, and the page is for another day
    monkeypatch.setattr(vertical, "_recognise", hangs_on_columns(but=("r",)))
    assert vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {0: ([], known, 5.0)}, tmp_path / "pages", cache) == {}
    assert boxfix.cached_lines(cache) == {}


def test_trouble_that_is_not_the_pages_is_not_written_down_as_the_pages(tmp_path, monkeypatch):
    """No room for the pictures the columns are shown in, no memory: so it would be with every page, and
    written down as the page's it would never be read again. Nothing is written down, the page is tried
    again next time, and after three such pages in a row the run stops. What the reading trips over in one
    page is that page's: written down, and said."""
    (tmp_path / "pages" / "x").mkdir(parents=True)
    for n in range(5):
        page().save(tmp_path / "pages" / "x" / f"{n:04d}_{vertical.WIDTH}.webp")
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    monkeypatch.setattr(vertical, "_recognise", stand_in(["ひとりで読めた縦書きの行"] * 3))
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    todo = {n: ([], known, 5.0) for n in range(5)}
    reads, calls = vertical.read_columns, iter(range(5))
    fails = {1: OSError(28, "No space left on device"), 3: ValueError("a page like no other")}

    def read_columns(exe, page, taken, known):
        n = next(calls)
        if n in fails:
            raise fails[n]
        return reads(exe, page, taken, known)
    monkeypatch.setattr(vertical, "read_columns", read_columns)
    partly = set()
    got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", cache, partly)
    assert sorted(got) == [0, 2, 3, 4] and len(got[0]) == 3 and got[3] == [] and partly == {3}
    assert sorted(boxfix.cached_lines(cache)) == [0, 2, 3, 4]           # page 1 is for the next run
    assert cache.read_text().count('"skip": true') == 1

    def no_memory(exe, page, taken, known):
        raise MemoryError
    monkeypatch.setattr(vertical, "read_columns", no_memory)
    other = tmp_path / "ocr" / "vert_y.jsonl"
    with pytest.raises(vertical.Stuck) as e:
        vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", other, partly)
    assert e.value.lines == {} and boxfix.cached_lines(other) == {} and partly == {3}

    # ... and so when there is no room to ask the helper what it makes of the page as it is
    monkeypatch.setattr(vertical, "read_columns", lambda exe, page, taken, known: None)

    def no_room(self, *a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(Image.Image, "save", no_room)
    with pytest.raises(vertical.Stuck):
        vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", other)
    assert boxfix.cached_lines(other) == {}


def test_a_picture_the_machine_will_not_open_is_not_a_page_without_vertical_text(tmp_path, monkeypatch):
    """A page picture that makes no sense (a damaged file, one that was cut off) is that page's doing: it is
    written down as not read to the end, and tried again by boxfix --redo only. No memory for the picture, or
    a machine that will not open it (too many files open): so it would be with every page. Written down, such
    a page would pass for one that holds no vertical text, and never be read: nothing is written down about
    it, and three such pages in a row stop the reading."""
    (tmp_path / "pages" / "x").mkdir(parents=True)
    at = lambda n: tmp_path / "pages" / "x" / f"{n:04d}_{vertical.WIDTH}.webp"     # noqa: E731
    for n in range(6):
        page().save(at(n))
    at(1).write_bytes(b"not a picture")
    at(2).write_bytes(at(2).read_bytes()[:120])         # cut off
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    monkeypatch.setattr(vertical, "_recognise", stand_in(["ひとりで読めた縦書きの行"] * 3))
    todo = {n: ([], known, 5.0) for n in range(6)}
    opens = Image.open
    fails = {3: MemoryError(), 5: OSError(24, "Too many open files")}

    def open_(f, *a, **k):
        n = int(Path(f).name[:4]) if Path(f).name[:4].isdigit() else None
        if n in fails:
            raise fails[n]
        return opens(f, *a, **k)
    monkeypatch.setattr(Image, "open", open_)
    cache, partly = boxfix.lines_file(tmp_path, "x", tall=True), set()
    got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", cache, partly)
    assert sorted(got) == [0, 1, 2, 4] and got[1] == got[2] == [] and len(got[0]) == len(got[4]) == 3
    assert partly == {1, 2} == boxfix.skipped(cache, {n: 5.0 for n in todo})
    assert sorted(boxfix.cached_lines(cache)) == [0, 1, 2, 4]           # pages 3 and 5 are for the next run

    fails.update({n: MemoryError() for n in (0, 1, 2)})
    other = tmp_path / "ocr" / "vert_y.jsonl"
    with pytest.raises(vertical.Stuck) as e:
        vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", other, partly)
    assert e.value.lines == {} and boxfix.cached_lines(other) == {} and partly == {1, 2}
    fails.clear()
    fails.update({n: OSError(5, "Input/output error") for n in (2, 3, 4)})
    with pytest.raises(vertical.Stuck) as e:            # the pages read before it are written down, and given
        vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", other, partly)
    assert sorted(e.value.lines) == [0, 1] == sorted(boxfix.cached_lines(other))


WORDS = "縦書きの本文がここに入ります"
FAR, AT = [0.2, 0.2, 0.3, 0.6], [0.696, 0.197, 0.724, 0.603]       # where the model put the block, and where it is


def issue(tmp_path, monkeypatch, marks, no_picture=()):
    """An issue "x" with one page for each of `marks` (its meta["boxfix"]), each holding one block of vertical
    text that is far from its box; a helper that reads no line from left to right, and maglens.vertical
    standing in for it: every page has the one column but those in `no_picture`.
    -> (store, the issue, the pages asked for at each call, page -> where its box is now)"""
    store = Store(tmp_path / "maglens.sqlite3")
    store.upsert_magazine({"id": "x", "path": "", "title": "x", "series": "x", "pages": len(marks), "aspect": 0.7, "mtime": 0})
    for n, mark in enumerate(marks):
        block = {"id": "v1", "type": "body", "ja": WORDS, "zh": "译文", "bbox": FAR}
        store.save_page("x", n, {"blocks": [block], "meta": {"boxfix": mark} if mark else {}}, 0.0, "m", "v1")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ocr").write_text("")
    monkeypatch.setattr(boxfix, "read_lines", lambda exe, mag, pages, pages_dir, cache: {n: [] for n in pages})
    asked = []

    def read_pages(exe, mag, todo, pages_dir, cache, stop_after=None, partly=None, had=None):
        asked.append(sorted(todo))
        got = {}
        cache.parent.mkdir(parents=True, exist_ok=True)
        with cache.open("a") as fh:
            for n, (_, known, at) in sorted(todo.items()):
                if n in no_picture:
                    continue
                text = store.page("x", n)["data"]["blocks"][0]["ja"]
                assert known(text)
                got[n] = [{"text": text, "conf": 1.0, "bbox": [0.7, 0.2, 0.72, 0.6], "v": 1}]
                fh.write(boxfix.json.dumps({"page": n, "lines": got[n], "at": at}) + "\n")
                if n == stop_after:
                    break
        return got
    monkeypatch.setattr(vertical, "read_pages", read_pages)
    return store, store.magazine("x"), asked, lambda n: store.page("x", n)["data"]["blocks"][0]["bbox"]


def test_an_export_reads_new_pages_and_a_run_by_hand_the_rest(tmp_path, monkeypatch):
    """Vertical text takes a second or two a page: an export reads it for pages it has never checked; the
    module run by hand reads it for every page that has not been read, and goes on where it stopped."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, boxfix.VERSION, None], no_picture=[2])
    mark = lambda n: boxfix._mark(store.page("x", n)["data"])       # noqa: E731
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731

    assert run() == 1                                   # as an export does
    assert asked == [[0, 2]] and box(0) == AT and box(1) == box(2) == FAR
    assert store.page("x", 0)["data"]["meta"][boxfix.TALL].startswith("1:")        # checked by one vertical line
    assert boxfix.TALL not in store.page("x", 1)["data"]["meta"]
    assert mark(2) is None                              # could not be read this time: not checked, so not forgotten
    assert run() == 0 and asked == [[0, 2], [2]]        # ... and tried again by the next export; the others not
    assert run(tall="all") == 1                         # by hand: the page an earlier export checked without them
    assert asked[2:] == [[1, 2]] and box(1) == AT
    assert run(tall="all") == 0 and asked[3:] == [[2]]
    # what has been read is used whichever it is
    assert run(tall="", redo=True) == 2 and asked[4:] == []
    assert box(0) == box(1) == AT and box(2) == FAR


def test_a_run_that_was_stopped_goes_on_where_it_stopped(tmp_path, monkeypatch):
    """Hours of reading are stopped now and then. What was read and not yet used is used by the next run,
    by hand or an export, without being read again."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [boxfix.VERSION] * 3)     # an export has checked them
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    reads = vertical.read_pages

    def stopped(exe, mag, todo, pages_dir, cache, partly=None, had=None):
        reads(exe, mag, todo, pages_dir, cache, stop_after=1)
        raise KeyboardInterrupt
    monkeypatch.setattr(vertical, "read_pages", stopped)
    with pytest.raises(KeyboardInterrupt):
        run(tall="all")
    assert asked == [[0, 1, 2]] and box(0) == box(1) == box(2) == FAR
    monkeypatch.setattr(vertical, "read_pages", reads)
    assert run() == 2 and asked[1:] == []               # an export: the two that were read, and nothing is read
    assert box(0) == box(1) == AT and box(2) == FAR
    assert run() == 0
    assert run(tall="all") == 1 and asked[1:] == [[2]] and box(2) == AT
    assert run(tall="all") == 0 and asked[1:] == [[2]]


def test_lines_read_again_are_used_though_the_run_stopped_before_it_used_them(tmp_path, monkeypatch):
    """A page corrected by its vertical lines says which they were. When others are written down for it
    (read to the end after --redo, or because the file was lost) and the run stops before it gets to the
    page, the next run sees that the page was worked out from other lines."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    assert run() == 2 and box(1) == AT
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    rows = [boxfix.json.loads(ln) for ln in cache.read_text().splitlines()]
    rows[1]["lines"][0]["bbox"] = [0.5, 0.2, 0.52, 0.6]            # the column is found elsewhere this time
    cache.write_text("".join(boxfix.json.dumps(r) + "\n" for r in rows))
    assert run() == 1 and asked == [[0, 1]]                         # an export will do: nothing is read
    assert box(0) == AT and box(1) == [0.496, 0.197, 0.524, 0.603]
    assert run() == 0 and run(tall="all") == 0 and asked == [[0, 1]]


def test_a_new_page_whose_vertical_text_could_not_be_read_is_corrected_by_the_rest(tmp_path, monkeypatch):
    """... by the lines that were read from left to right, as it always was: the boxes are no worse for
    the vertical text being asked for. It is not marked as checked, and its vertical text is read by the
    next run."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None], no_picture=[1])
    flat = {"text": WORDS, "conf": 1.0, "bbox": [0.21, 0.3, 0.29, 0.32]}       # (as if it were printed in its box)
    monkeypatch.setattr(boxfix, "read_lines", lambda exe, mag, pages, pages_dir, cache: {n: [flat] for n in pages})
    meta = lambda n: store.page("x", n)["data"]["meta"]            # noqa: E731
    said = []
    boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, say=said.append)
    assert "1 页的竖排这次没读成" in said[-1] and "图没读出来" not in said[-1]
    assert box(1) == [0.206, 0.297, 0.294, 0.323] and meta(1)["bbox_model"] == {"v1": FAR}
    assert "boxfix" not in meta(1) and boxfix.TALL not in meta(1)
    boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False)
    assert asked == [[0, 1], [1]] and "boxfix" not in meta(1)      # tried again by the next export
    assert boxfix.restore_all(store, [mag]) == 2 and box(1) == FAR  # ... and it can be put back like any other

    # A page that was checked before (by older rules here) is checked by these, and marked: a run by hand
    # reads the vertical text of every page that has none written down, checked or not
    (tmp_path / "2").mkdir()
    store, mag, asked, box = issue(tmp_path / "2", monkeypatch, [1], no_picture=[0])
    monkeypatch.setattr(boxfix, "read_lines", lambda exe, mag, pages, pages_dir, cache: {n: [flat] for n in pages})
    assert boxfix.run(tmp_path / "2", store, [mag], tmp_path / "pages", build=False, tall="all") == 1
    assert box(0) == [0.206, 0.297, 0.294, 0.323] and boxfix._mark(store.page("x", 0)["data"]) == boxfix.VERSION
    assert boxfix.run(tmp_path / "2", store, [mag], tmp_path / "pages", build=False, tall="all") == 0 and asked == [[0], [0]]


def test_the_stamp_of_a_page_s_vertical_lines():
    """How many, what they say and where they lie; not the order they were read in."""
    a = {"text": "縦書きの一行目", "conf": 1.0, "bbox": [0.7, 0.2, 0.72, 0.6], "v": 1}
    b = {"text": "縦書きの二行目", "conf": 0.5, "bbox": (0.66, 0.2, 0.68, 0.6), "v": 1}
    one = boxfix._stamp([a, b])
    assert one.startswith("2:") and boxfix._stamp([]).startswith("0:") and boxfix._stamp([]) != boxfix._stamp([a])
    assert one == boxfix._stamp([b, a]) == boxfix._stamp(boxfix.json.loads(boxfix.json.dumps([a, b])))
    assert one != boxfix._stamp([a, dict(b, text="縦書きの三行目")]) != boxfix._stamp([a, dict(b, bbox=[0.66, 0.2, 0.68, 0.5])])
    assert len({one, boxfix._stamp([a, dict(b, text="縦書きの三行目")]), boxfix._stamp([a, dict(b, bbox=[0.66, 0.2, 0.68, 0.5])])}) == 3


def test_a_page_translated_again_is_read_again(tmp_path, monkeypatch):
    """A column is kept where it reads as words of the page: of the page as it was translated then."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    assert run() == 2 and asked == [[0, 1]]
    again = {"id": "v1", "type": "body", "ja": "訳し直して見つかった縦書きの段落", "zh": "译文", "bbox": FAR}
    store.save_page("x", 1, {"blocks": [again], "meta": {}}, 0.0, "m", "v2")
    assert run() == 1 and asked[1:] == [[1]] and box(1) == AT
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    at = {r["page"]: r["updated"] for r in store.all_pages("x")}
    assert [ls[0]["text"] for ls in boxfix.cached_lines(cache, at).values()] == [WORDS, "訳し直して見つかった縦書きの段落"]
    assert run() == 0 and run(tall="all") == 0 and asked[2:] == []


def test_a_page_whose_vertical_text_could_not_be_read_is_left_for_the_next_run(tmp_path, monkeypatch):
    """Marked as checked it would never be read: an export reads only what has never been checked."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None, None])
    mark = lambda n: boxfix._mark(store.page("x", n)["data"])       # noqa: E731
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    reads = vertical.read_pages

    def stuck(exe, mag, todo, pages_dir, cache, partly=None, had=None):     # the helper stops answering after the first page
        e = vertical.Stuck()
        e.lines = reads(exe, mag, todo, pages_dir, cache, stop_after=0)
        raise e
    monkeypatch.setattr(vertical, "read_pages", stuck)
    said = []
    assert run(say=said.append) == 1
    assert "不再读竖排" in said[-2] and "2 页的竖排这次没读成" in said[-1]
    assert box(0) == AT and box(1) == box(2) == FAR and mark(1) is mark(2) is None
    monkeypatch.setattr(vertical, "read_pages", reads)
    assert run() == 2 and asked[1:] == [[1, 2]] and box(1) == box(2) == AT

    # ... nor is a page checked without it when the helper gives up before its vertical text is asked for
    store.save_page("x", 2, store.page("x", 2)["data"] | {"meta": {}}, 0.0, "m", "v1")

    def gives_up(exe, mag, pages, pages_dir, cache):
        e = boxfix.Stuck()
        e.lines = {n: [] for n in pages}
        raise e
    monkeypatch.setattr(boxfix, "read_lines", gives_up)
    assert run() == 0 and asked[2:] == [] and mark(2) is None


def test_pages_that_were_not_read_to_the_end_are_said(tmp_path, monkeypatch):
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    reads = vertical.read_pages

    def half(exe, mag, todo, pages_dir, cache, partly=None, had=None):
        partly.add(1)           # (as maglens.vertical does for a page it wrote down with what it had)
        return reads(exe, mag, todo, pages_dir, cache)
    monkeypatch.setattr(vertical, "read_pages", half)
    said = []
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, say=said.append) == 2
    assert "1 页的竖排没读全" in said[-1] and "--redo" in said[-1]
    said.clear()
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, say=said.append) == 0 and said == []


def test_redo_keeps_what_was_read_of_a_page_where_it_cannot_be_read_again(tmp_path, monkeypatch):
    """--redo tries the pages again that were not read to the end. Where vertical text is not read (not
    asked for, or no numpy), what was read of such a page stays, and is used."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    tall = lambda n: boxfix.TALL in store.page("x", n)["data"]["meta"]      # noqa: E731
    assert run() == 2 and asked == [[0, 1]]
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    rows = [boxfix.json.loads(ln) for ln in cache.read_text().splitlines()]
    cache.write_text("".join(boxfix.json.dumps(r | ({"skip": True} if r["page"] == 1 else {})) + "\n" for r in rows))

    for how in ("", "new"):                                                  # not asked for, or for new pages only
        assert run(tall=how, redo=True) == 2 and asked == [[0, 1]]
        assert box(1) == AT and tall(1) and '"skip": true' in cache.read_text()
    import maglens
    with monkeypatch.context() as m:                                         # no numpy
        m.delattr(maglens, "vertical")
        m.setitem(sys.modules, "maglens.vertical", None)
        assert run(tall="all", redo=True) == 2 and asked == [[0, 1]]
        assert box(1) == AT and tall(1) and '"skip": true' in cache.read_text()
    assert run(tall="all", redo=True) == 2 and asked == [[0, 1], [1]]        # where it can be read: again
    assert box(1) == AT and tall(1) and boxfix.skipped(cache, {r["page"]: r["updated"] for r in store.all_pages("x")}) == set()

    # ... nor is a page that has never been checked read again there: one that a run read, not to the end,
    # and was stopped before it corrected it
    (tmp_path / "2").mkdir()
    store, mag, asked, box = issue(tmp_path / "2", monkeypatch, [None])
    reads = vertical.read_pages

    def stopped(exe, mag, todo, pages_dir, cache, partly=None, had=None):
        reads(exe, mag, todo, pages_dir, cache)
        cache.write_text(cache.read_text().replace('"at"', '"skip": true, "at"'))
        raise KeyboardInterrupt
    monkeypatch.setattr(vertical, "read_pages", stopped)
    with pytest.raises(KeyboardInterrupt):
        boxfix.run(tmp_path / "2", store, [mag], tmp_path / "pages", build=False)
    monkeypatch.setattr(vertical, "read_pages", reads)
    assert boxfix.skipped(boxfix.lines_file(tmp_path / "2", "x", tall=True), {0: store.all_pages("x")[0]["updated"]}) == {0}
    assert boxfix.run(tmp_path / "2", store, [mag], tmp_path / "pages", build=False, redo=True) == 1
    assert asked == [[0]] and box(0) == AT


def test_redo_keeps_what_was_read_of_a_page_until_it_is_read_again(tmp_path, monkeypatch):
    """--redo has the pages tried again that were not read to the end. What was read of them stays where it
    is until they are read: a helper that is of no use that day, a picture that is gone, lose nothing."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None, None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    stamps = lambda: [store.page("x", n)["data"]["meta"].get(boxfix.TALL) for n in range(4)]            # noqa: E731
    where = lambda: {r["page"]: r["updated"] for r in store.all_pages("x")}                              # noqa: E731
    assert run() == 4
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    rows = [boxfix.json.loads(ln) for ln in cache.read_text().splitlines()]
    cache.write_text("".join(boxfix.json.dumps(r | ({"skip": True} if r["page"] else {})) + "\n" for r in rows))
    was, written = stamps(), cache.read_text()
    assert boxfix.skipped(cache, where()) == {1, 2, 3}                  # all but the first: not read to the end
    reads, handed = vertical.read_pages, []

    def hangs(exe, mag, todo, pages_dir, cache, partly=None, had=None):     # the helper does not come back
        asked.append(sorted(todo))
        handed.append(had)
        e = vertical.Stuck()
        e.lines = {}
        raise e
    monkeypatch.setattr(vertical, "read_pages", hangs)
    said = []
    assert run(tall="all", redo=True, say=said.append) == 4 and asked[1:] == [[1, 2, 3]]
    assert handed == [{n: rows[n]["lines"] for n in (1, 2, 3)}]             # what was read of them is handed on
    assert [box(n) for n in range(4)] == [AT] * 4 and stamps() == was and cache.read_text() == written
    assert "没读成" not in said[-2]                                         # (they are not without vertical lines)

    def gone(exe, mag, todo, pages_dir, cache, partly=None, had=None):      # no picture of them to be had this time
        asked.append(sorted(todo))
        return {}
    monkeypatch.setattr(vertical, "read_pages", gone)
    assert run(tall="all", redo=True) == 4 and asked[2:] == [[1, 2, 3]]
    assert [box(n) for n in range(4)] == [AT] * 4 and stamps() == was and cache.read_text() == written

    # Without --redo they are not read again, though every page is checked again (other rules)
    monkeypatch.setattr(vertical, "read_pages", reads)
    monkeypatch.setattr(boxfix, "VERSION", boxfix.VERSION + 1)
    assert run(tall="all") == 4 and asked[3:] == [] and cache.read_text() == written
    # A page translated again since has no lines to keep: it is read as any page that has none
    store.save_page("x", 2, {"blocks": [{"id": "v1", "type": "body", "ja": WORDS, "zh": "译文", "bbox": FAR}], "meta": {}},
                    0.0, "m", "v2")
    monkeypatch.setattr(vertical, "read_pages", lambda *a, had=None, **k: handed.append(had) or reads(*a, **k))
    assert run(tall="all", redo=True) == 4 and asked[3:] == [[1, 2, 3]] and sorted(handed[-1]) == [1, 3]
    assert boxfix.skipped(cache, where()) == set() and [box(n) for n in range(4)] == [AT] * 4


def test_a_page_tried_again_keeps_what_was_read_of_it_when_less_is_read(tmp_path, monkeypatch):
    """boxfix --redo has the pages tried again that were not read to the end, and hands on what was read of
    them. Not read to the end this time either, and less of it: nothing is written down, and what was read
    before stands. Decided page by page as they are read, so that a run that is stopped loses nothing."""
    (tmp_path / "pages" / "x").mkdir(parents=True)
    page().save(tmp_path / "pages" / "x" / f"0000_{vertical.WIDTH}.webp")
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    old = {"text": "ひとりで読めた縦書きの行", "conf": 1.0, "bbox": [0.1, 0.1, 0.12, 0.5], "v": 1}

    def read(had):
        partly = set()
        got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {0: ([], known, 5.0)}, tmp_path / "pages", cache,
                                  partly, had=had)
        return got, partly, boxfix.cached_lines(cache, {0: 5.0}), boxfix.skipped(cache, {0: 5.0})
    lays = stand_in(["ひとりで読めた縦書きの行", "よめないもじ", "よめないもじ"])

    def no_answer(but):         # (as above: two lines of the page are read, and it is not read to the end)
        return lambda exe, images, wait=120: (lays(exe, images) if Path(images[0]).name.startswith("r")
                                              else {str(images[0]): []} if Path(images[0]).name[0] in but else None)
    monkeypatch.setattr(vertical, "_recognise", no_answer(("r", "p")))
    # (what is read of it now: one column, and one that is seen and not read, a line without text)
    blank = {"text": "", "conf": 0.0, "bbox": [0.2, 0.1, 0.22, 0.5], "v": 1}
    assert read({0: [old] * 2}) == ({0: [old] * 2}, {0}, {}, set())         # two columns were read before: they stand
    long = dict(old, text=old["text"] * 2)
    assert read({0: [long]}) == ({0: [long]}, {0}, {}, set())               # ... and so does one that held more
    got, partly, written, unfinished = read({0: [old, blank, blank]})       # one: as much is read now, and it is newer
    assert [ln["text"] for ln in got[0]] == [old["text"], ""] and got[0] != [old, blank, blank][:2]
    assert written == got and partly == unfinished == {0}
    assert read({0: [old] * 2}) == ({0: [old] * 2}, {0}, written, {0}) and len(cache.read_text().splitlines()) == 1
    assert read(None) == (got, {0}, written, {0}) and len(cache.read_text().splitlines()) == 2     # (not tried again: as ever)
    # Read to the end, that is what the page holds, though it is fewer lines
    monkeypatch.setattr(vertical, "_recognise", stand_in(["ひとりで読めた縦書きの行"] * 3))
    got, partly, written, unfinished = read({0: [old] * 9})
    assert len(got[0]) == 3 and written == got and partly == unfinished == set()
    # The helper is of no use: nothing is read of the page, nothing written, nothing given back
    monkeypatch.setattr(vertical, "_recognise", no_answer(("r",)))
    assert read({0: [old] * 9}) == ({}, set(), written, set())


def test_when_vertical_text_cannot_be_read_the_issues_that_are_left_are_still_corrected(tmp_path, monkeypatch):
    """Reading vertical text coming to nothing (the helper hangs on the columns, no room for the pictures
    they are shown in) is no reason to leave the other issues as they are: they are gone through by the
    lines there are, as they were before vertical text was read at all. No more of it is read in that run."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    store.upsert_magazine({"id": "y", "path": "", "title": "y", "series": "x", "pages": 2, "aspect": 0.7, "mtime": 0})
    for n, mark in enumerate((None, 1)):                            # a new page, and one checked by older rules
        block = {"id": "v1", "type": "body", "ja": WORDS, "zh": "译文", "bbox": FAR}
        store.save_page("y", n, {"blocks": [block], "meta": {"boxfix": mark} if mark else {}}, 0.0, "m", "v1")
    flat = {"text": WORDS, "conf": 1.0, "bbox": [0.21, 0.3, 0.29, 0.32]}       # (as if it were printed in its box)
    monkeypatch.setattr(boxfix, "read_lines", lambda exe, mag, pages, pages_dir, cache: {n: [flat] for n in pages})
    reads = vertical.read_pages

    def stuck(exe, mag, todo, pages_dir, cache, partly=None, had=None):
        asked.append(sorted(todo))
        e = vertical.Stuck()
        e.lines = {}
        raise e
    monkeypatch.setattr(vertical, "read_pages", stuck)
    mags = [store.magazine("x"), store.magazine("y")]
    page = lambda m, n: store.page(m, n)["data"]                    # noqa: E731
    said = []
    assert boxfix.run(tmp_path, store, mags, tmp_path / "pages", build=False, say=said.append) == 4
    assert asked == [[0, 1]]                                        # asked for one issue, and not again for the next
    assert "不再读竖排" in said[0] and len(said) == 3 and "先到这里" not in "".join(said)
    assert said[1].startswith("x：查了 2 页") and "2 页的竖排这次没读成" in said[1]
    assert said[2].startswith("y：查了 2 页") and "1 页的竖排这次没读成" in said[2]
    assert [page(m, n)["blocks"][0]["bbox"] for m in "xy" for n in (0, 1)] == [[0.206, 0.297, 0.294, 0.323]] * 4
    # the pages that have never been checked are not marked: the next export reads their vertical text
    assert [boxfix._mark(page(m, n)) for m in "xy" for n in (0, 1)] == [None, None, None, boxfix.VERSION]
    monkeypatch.setattr(vertical, "read_pages", reads)
    boxfix.run(tmp_path, store, mags, tmp_path / "pages", build=False)
    assert asked[1:] == [[0, 1], [0]] and [boxfix._mark(page(m, n)) for m in "xy" for n in (0, 1)] == [boxfix.VERSION] * 4


def test_a_page_the_helper_cannot_read_is_not_shown_to_it_again_column_by_column(tmp_path, monkeypatch):
    """Its record says so (skip, and no lines). What the helper makes of the page as it is is how
    maglens.vertical tells a page's doing from the helper's own: of such a page that says nothing, and it
    would be taken for a helper that is of no use, run after run."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None, None])
    cache = boxfix.lines_file(tmp_path, "x")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(boxfix.json.dumps({"page": 1, "lines": [], "skip": True}) + "\n")
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    assert boxfix.skipped(cache) == {1}
    assert run() == 2 and asked == [[0, 2]]
    assert box(1) == FAR and boxfix._mark(store.page("x", 1)["data"]) == boxfix.VERSION     # left as it is, as ever
    assert run() == 0 and run(tall="all") == 0 and asked == [[0, 2]]
    assert run(tall="all", redo=True) == 3 and asked == [[0, 2], [1]]       # --redo: tried again, and then read


def draw(store, n):
    """A block drawn by hand on page `n` of the issue "x", as server.region adds it: the page is saved again,
    as checked as it was."""
    data = store.page("x", n)["data"]
    data["blocks"].append({"id": "r1", "type": "other", "bbox": [0.1, 0.8, 0.3, 0.9], "ja": "手で囲んだところ",
                           "zh": "手画的一块", "supplement": True})
    store.save_page("x", n, data, 0.0, "m", "v1", add_cost=True)


def test_a_page_saved_again_since_its_vertical_text_was_read_is_read_again(tmp_path, monkeypatch):
    """A block drawn by hand is added to a page: the page is saved, as checked as it was, and the vertical
    lines written down for it are no longer its own (they go with one saving of the page). An export reads
    them again though the page has been checked: else the next rules would correct it without them."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    draw = lambda n: globals()["draw"](store, n)                    # noqa: E731
    assert run() == 2 and asked == [[0, 1]]
    draw(1)
    assert boxfix._mark(store.page("x", 1)["data"]) == boxfix.VERSION and box(1) == AT
    assert run() == 0 and asked == [[0, 1], [1]] and box(1) == AT       # read again by the next export
    assert run() == 0 and asked == [[0, 1], [1]]                        # ... once
    # When the rules change before it is read again, it is corrected by its vertical lines like the others
    draw(0)
    monkeypatch.setattr(boxfix, "VERSION", boxfix.VERSION + 1)
    assert run() == 2 and asked[2:] == [[0]] and box(0) == box(1) == AT
    assert all(store.page("x", n)["data"]["meta"][boxfix.TALL] for n in (0, 1))


def test_on_a_machine_without_numpy_what_was_read_is_still_used(tmp_path, monkeypatch):
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    assert run() == 2
    store.save_page("x", 1, store.page("x", 1)["data"] | {"meta": {}}, 0.0, "m", "v1")     # translated again
    import maglens
    monkeypatch.delattr(maglens, "vertical")
    monkeypatch.setitem(sys.modules, "maglens.vertical", None)
    said = []
    assert run(tall="all", redo=True, say=said.append) == 1 and asked == [[0, 1]]
    assert "numpy" in said[0] and box(0) == AT
    # The page that has never been checked is corrected by what can be read here, and is not marked: the
    # next run that can read its vertical text does, an export too (which reads nothing that is marked).
    assert boxfix._mark(store.page("x", 1)["data"]) is None and "1 页的竖排这次没读成" in said[-1]
    assert run() == 0 and boxfix._mark(store.page("x", 1)["data"]) is None and asked == [[0, 1]]
    monkeypatch.setattr(maglens, "vertical", vertical, raising=False)
    monkeypatch.setitem(sys.modules, "maglens.vertical", vertical)
    assert run() == 0 and asked == [[0, 1], [1]] and box(1) == AT
    assert boxfix._mark(store.page("x", 1)["data"]) == boxfix.VERSION and store.page("x", 1)["data"]["meta"][boxfix.TALL]


def test_a_page_whose_vertical_lines_are_gone_is_left_as_it_is_until_it_is_read_again(tmp_path, monkeypatch):
    """The file of an issue's vertical lines is deleted (it lies among what looks like a cache). Its pages
    stay as they are. When the rules change, an export does not read old pages, and by the other lines alone
    every box of vertical text would go back to where the model put it, with the page marked as up to date:
    they are left as they are, and said, until a run by hand has read them again."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    page = lambda n: store.page("x", n)["data"]                     # noqa: E731
    assert run() == 2 and box(0) == box(1) == AT
    boxfix.lines_file(tmp_path, "x", tall=True).unlink()
    was = [page(0), page(1)]
    assert run() == 0 and [page(0), page(1)] == was                 # nothing to do: nothing is said, or read
    monkeypatch.setattr(boxfix, "VERSION", boxfix.VERSION + 1)
    said = []
    assert run(say=said.append) == 0 and [page(0), page(1)] == was and asked == [[0, 1]]
    assert "查了 0 页" in said[-1] and "2 页按竖排校正过、现在没有它的竖排行，先不动" in said[-1] and "没读成" not in said[-1]
    import maglens
    with monkeypatch.context() as mp:                               # by hand, on a machine without numpy
        mp.delattr(maglens, "vertical")
        mp.setitem(sys.modules, "maglens.vertical", None)
        assert run(tall="all", redo=True) == 0 and [page(0), page(1)] == was
    assert run(tall="") == 0 and [page(0), page(1)] == was          # (and where no vertical text is read at all)
    said = []
    assert run(tall="all", say=said.append) == 2 and asked == [[0, 1], [0, 1]] and box(0) == box(1) == AT
    assert all(boxfix._mark(page(n)) == boxfix.VERSION and page(n)["meta"][boxfix.TALL] for n in (0, 1))
    assert "查了 2 页" in said[-1] and "先不动" not in said[-1]
    # A page that was corrected without vertical lines has none to lose: it is corrected by the new rules
    # with the lines there are, whether its vertical text has been read or not.
    data = page(0)
    del data["meta"][boxfix.TALL]
    assert store.set_page_data("x", 0, data, store.all_pages("x")[0]["updated"], Store.marks(data))
    boxfix.lines_file(tmp_path, "x", tall=True).unlink()
    monkeypatch.setattr(boxfix, "VERSION", boxfix.VERSION + 1)
    said = []
    run(say=said.append)
    assert boxfix._mark(page(0)) == boxfix.VERSION and box(0) == FAR and "查了 1 页" in said[-1] and "1 页按竖排" in said[-1]
    assert boxfix._mark(page(1)) == boxfix.VERSION - 1 and box(1) == AT


def test_without_numpy_only_pages_that_could_be_read_wait_for_it(tmp_path, monkeypatch):
    """A new page stays unmarked on a machine without numpy, for a run that can read its vertical text. Not one
    the helper cannot read as it is: there is nothing to read column by column either, here or anywhere."""
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None])
    cache = boxfix.lines_file(tmp_path, "x")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(boxfix.json.dumps({"page": 1, "lines": [], "skip": True}) + "\n")
    import maglens
    monkeypatch.delattr(maglens, "vertical")
    monkeypatch.setitem(sys.modules, "maglens.vertical", None)
    said = []
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, say=said.append) == 0 and asked == []
    assert [boxfix._mark(store.page("x", n)["data"]) for n in (0, 1)] == [None, boxfix.VERSION]
    assert "numpy" in said[0] and "1 页的竖排这次没读成" in said[-1]


def test_a_page_saved_again_is_left_as_it_is_until_its_vertical_text_is_read_again(tmp_path, monkeypatch):
    """A block drawn by hand since the page's vertical text was read: the lines that are written down are for
    the earlier saving, and its boxes were worked out with them. Where it is to be corrected again (--redo,
    new rules) and cannot be read again (reading comes to nothing, its picture is not at hand, there is no
    numpy), it is left as it is: corrected without them, its vertical text would go back to where the model
    put it, and stay there until a later run read the page."""
    gone = set()
    store, mag, asked, box = issue(tmp_path, monkeypatch, [None, None], no_picture=gone)
    run = lambda **how: boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, **how)      # noqa: E731
    page = lambda n: store.page("x", n)["data"]                     # noqa: E731
    assert run() == 2
    draw(store, 1)
    as_it_was = page(1)
    assert box(1) == AT and as_it_was["meta"][boxfix.TALL] and boxfix._mark(as_it_was) == boxfix.VERSION
    reads = vertical.read_pages

    def stuck(exe, mag, todo, pages_dir, cache, partly=None, had=None):
        asked.append(sorted(todo))
        e = vertical.Stuck()
        e.lines = {}
        raise e
    monkeypatch.setattr(vertical, "read_pages", stuck)
    said = []
    run(tall="all", redo=True, say=said.append)                     # reading comes to nothing
    assert asked[-1] == [1] and page(1) == as_it_was and "1 页的竖排这次没读成" in said[-1] and "先不动" not in said[-1]
    assert box(0) == AT                                             # (the other page has its lines, and is done again)
    monkeypatch.setattr(vertical, "read_pages", reads)
    gone.add(1)
    monkeypatch.setattr(boxfix, "VERSION", boxfix.VERSION + 1)       # new rules, and no picture of the page
    assert run() == 1 and asked[-1] == [1] and page(1) == as_it_was
    assert boxfix._mark(page(0)) == boxfix.VERSION and box(0) == AT
    import maglens
    monkeypatch.delattr(maglens, "vertical")                        # no numpy
    monkeypatch.setitem(sys.modules, "maglens.vertical", None)
    n, said = len(asked), []
    run(tall="all", redo=True, say=said.append)
    assert page(1) == as_it_was and len(asked) == n
    assert "1 页的竖排这次没读成" in said[-1] and "先不动" not in said[-1]       # (it waits to be read, as it does above)
    said = []
    assert run(say=said.append) == 0 and "查了 0 页" in said[-1] and "1 页的竖排这次没读成" in said[-1]      # an export too
    # ... and corrected by the new rules as soon as it has been read
    monkeypatch.setattr(maglens, "vertical", vertical, raising=False)
    monkeypatch.setitem(sys.modules, "maglens.vertical", vertical)
    gone.clear()
    assert run() == 1 and asked[-1] == [1] and box(1) == AT
    assert boxfix._mark(page(1)) == boxfix.VERSION and page(1)["meta"][boxfix.TALL] and len(page(1)["blocks"]) == 2
    # A page that was corrected without vertical lines has nothing to lose: it is corrected again by the
    # lines there are, as any other.
    draw(store, 0)
    data = page(0)
    del data["meta"][boxfix.TALL]
    data["blocks"][0]["bbox"] = data["meta"].pop("bbox_model")["v1"]
    store.save_page("x", 0, data, 0.0, "m", "v1", add_cost=True)
    gone.add(0)
    monkeypatch.setattr(boxfix, "VERSION", boxfix.VERSION + 1)
    flat = {"text": WORDS, "conf": 1.0, "bbox": [0.21, 0.3, 0.29, 0.32]}        # (as if it were printed in its box)
    monkeypatch.setattr(boxfix, "read_lines", lambda exe, mag, pages, pages_dir, cache: {n: [flat] for n in pages})
    run()
    assert boxfix._mark(page(0)) == boxfix.VERSION and box(0) == [0.206, 0.297, 0.294, 0.323]
