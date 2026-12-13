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
    cols = vertical.find_columns(half(page()))
    assert [c["box"][0] * 2 for c in cols] == [600, 560, 520]       # from right to left
    for c in cols:
        x0, y0, x1, y1 = (v * 2 for v in c["box"])
        assert (x1 - x0, y0, y1) == (LETTER, 200, 200 + 11 * PITCH + LETTER) and not c["dark"]
    # what has been read already is not looked at again
    taken = [[590 / W, 190 / H, 630 / W, 520 / H]]
    assert [c["box"][0] * 2 for c in vertical.find_columns(half(page()), taken)] == [560, 520]
    # white letters on black
    cols = vertical.find_columns(half(page(dark=True)))
    assert [c["box"][0] * 2 for c in cols] == [600, 560, 520] and all(c["dark"] for c in cols)
    # a page of photos has none
    noise = np.random.default_rng(1).integers(0, 255, (H // 2, W // 2)).astype(np.float32)
    assert vertical.find_columns(noise) == []


def test_a_column_is_cut_into_its_letters():
    gray = half(page())
    ink, _ = vertical.ink_mask(gray)
    x0, y0, x1, y1 = vertical.find_columns(gray)[0]["box"]
    part = ink[y0:y1, x0:x1]
    pitch = vertical._pitch(part.sum(axis=1), x1 - x0)
    assert pitch == PITCH // 2
    cells = vertical._cells(part.any(axis=1), pitch)
    assert len(cells) == 12 and all(8 <= b - a <= 14 for a, b in cells)


def test_columns_laid_out_as_lines_and_by_themselves():
    im = page()
    gray = half(im)
    ink, _ = vertical.ink_mask(gray)
    cols = vertical.find_columns(gray)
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
    got = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert [ln["text"] for ln in got] == ["右の列に書いてある文章です", "ひとりで読めた縦書きの行", "左の列も同じように読めました"]
    assert [round(ln["bbox"][0] * W) for ln in got] == [600, 560, 520] and all(ln["v"] == 1 for ln in got)
    assert all(abs(ln["bbox"][1] * H - 200) < 1 and abs(ln["bbox"][3] * H - 506) < 1 for ln in got)
    assert seen == ["r0.png", "a20_1.png"]      # only the column that did not come out as words of the page

    # what does not come out as words of the page either way is left out: not text, or not this page's
    monkeypatch.setattr(vertical, "_recognise", stand_in(["右の列に書いてある文章です", "よめないもじ", "よめないもじ"]))
    nope = boxfix._known([{"ja": "右の列に書いてある文章です"}])
    assert [round(ln["bbox"][0] * W) for ln in vertical.read_columns(Path("ocr"), page().convert("RGB"), [], nope)] == [600]
    # a helper that gives nothing back, or does not come back, is not a page without vertical text
    monkeypatch.setattr(vertical, "_recognise", lambda exe, images, wait=120: {})
    assert vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known) is None
    monkeypatch.setattr(vertical, "_recognise", lambda exe, images, wait=120: None)
    assert vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known) is None
    assert vertical.read_columns(Path("ocr"), Image.new("RGB", (W, H), "white"), [], known) == []

    # the picture of the columns laid out as lines is one it makes nothing of: each is tried by itself
    both = stand_in([])
    monkeypatch.setattr(vertical, "_recognise",
                        lambda exe, images, wait=120: {} if Path(images[0]).name.startswith("r") else both(exe, images))
    got = vertical.read_columns(Path("ocr"), page().convert("RGB"), [], known)
    assert [ln["text"] for ln in got] == ["ひとりで読めた縦書きの行"] * 3


def test_pages_are_read_once_and_written_down(tmp_path, monkeypatch):
    (tmp_path / "pages" / "x").mkdir(parents=True)
    for n in (0, 1, 3):
        page().save(tmp_path / "pages" / "x" / f"{n:04d}_{vertical.WIDTH}.webp")
    (tmp_path / "pages" / "x" / f"0004_{vertical.WIDTH}.webp").write_bytes(b"not a picture")
    known = boxfix._known([{"ja": "ひとりで読めた縦書きの行"}])
    monkeypatch.setattr(vertical, "_recognise", stand_in(["よめないもじ"] * 3))
    cache = boxfix.lines_file(tmp_path, "x", tall=True)
    assert cache.name == "vert_x.jsonl" and cache.parent == boxfix.lines_file(tmp_path, "x").parent
    todo = {n: ([], known) for n in (0, 1, 2, 4)}       # 2: no picture; 4: one that cannot be opened
    got = vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", cache)
    assert sorted(got) == [0, 1] and len(got[0]) == 3
    assert boxfix.cached_lines(cache) == got            # as the helper's own lines are kept
    cache.write_text(cache.read_text() + '{"page": 3, "lin')     # a record cut off by an interrupted run
    assert sorted(vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {3: ([], known)}, tmp_path / "pages", cache)) == [3]
    assert sorted(boxfix.cached_lines(cache)) == [0, 1, 3]

    monkeypatch.setattr(vertical, "_recognise", lambda exe, images, wait=120: {})
    with pytest.raises(vertical.Stuck) as e:            # nothing back three pages in a row: of no use today
        vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, {n: ([], known) for n in (0, 1, 3)}, tmp_path / "pages",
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
    todo = {n: ([], known) for n in (0, 1, 2, 3)}
    assert vertical.read_pages(Path("ocr"), {"id": "x", "path": ""}, todo, tmp_path / "pages", cache) == {n: [] for n in todo}
    assert boxfix.cached_lines(cache) == {n: [] for n in todo} and '"skip": true' in cache.read_text()
    assert asked[-1] == ["page.png"]
    boxfix.forget_unread(cache)                         # what --redo does
    assert boxfix.cached_lines(cache) == {}


def test_an_export_reads_new_pages_and_a_run_by_hand_the_rest(tmp_path, monkeypatch):
    """Vertical text takes a second or two a page: an export reads it for pages it has never checked; the
    module run by hand reads it for every page that has not been read, and goes on where it stopped."""
    words = "縦書きの本文がここに入ります"
    blocks = [{"id": "v1", "type": "body", "ja": words, "zh": "译文", "bbox": [0.2, 0.2, 0.3, 0.62]}]   # far from its text
    line = {"text": words, "conf": 1.0, "bbox": [0.7, 0.2, 0.72, 0.6], "v": 1}
    store = Store(tmp_path / "maglens.sqlite3")
    store.upsert_magazine({"id": "x", "path": "", "title": "x", "series": "x", "pages": 3, "aspect": 0.7, "mtime": 0})
    for n in range(3):
        store.save_page("x", n, {"blocks": blocks, "meta": {"boxfix": boxfix.VERSION} if n == 1 else {}}, 0.0, "m", "v1")
    mag = store.magazine("x")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ocr").write_text("")
    monkeypatch.setattr(boxfix, "read_lines", lambda exe, mag, pages, pages_dir, cache: {n: [] for n in pages})
    asked = []

    def read_pages(exe, mag, todo, pages_dir, cache):
        asked.append(sorted(todo))
        got = {n: [line] for n in todo if n != 2}       # page 2: no picture to read it from
        cache.parent.mkdir(parents=True, exist_ok=True)
        with cache.open("a") as fh:
            fh.writelines(boxfix.json.dumps({"page": n, "lines": ls}) + "\n" for n, ls in got.items())
        return got
    monkeypatch.setattr(vertical, "read_pages", read_pages)
    box = lambda n: store.page("x", n)["data"]["blocks"][0]["bbox"]     # noqa: E731

    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False) == 1      # as an export does
    assert asked == [[0, 2]] and box(0) == [0.696, 0.197, 0.724, 0.603] and box(1) == box(2) == [0.2, 0.2, 0.3, 0.62]
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False) == 0 and asked == [[0, 2]]
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, tall="all") == 1     # by hand
    assert asked == [[0, 2], [1, 2]] and box(1) == [0.696, 0.197, 0.724, 0.603]
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, tall="all") == 0
    assert asked == [[0, 2], [1, 2], [2]]               # the page without a picture is tried again, the others not
    # what has been read is used whichever it is
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, tall="", redo=True) == 2 and asked[3:] == []
    assert box(0) == box(1) == [0.696, 0.197, 0.724, 0.603] and box(2) == [0.2, 0.2, 0.3, 0.62]

    def stuck(exe, mag, todo, pages_dir, cache):
        e = vertical.Stuck()
        e.lines = {}
        raise e
    monkeypatch.setattr(vertical, "read_pages", stuck)
    said = []
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, tall="all", say=said.append) == 0
    assert "没有反应" in said[-1]

    # ... and on a machine without numpy, where none can be read
    import maglens
    monkeypatch.delattr(maglens, "vertical")
    monkeypatch.setitem(sys.modules, "maglens.vertical", None)
    said.clear()
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, tall="all", redo=True, say=said.append) == 2
    assert box(0) == box(1) == [0.696, 0.197, 0.724, 0.603] and "没有反应" not in said[-1]
