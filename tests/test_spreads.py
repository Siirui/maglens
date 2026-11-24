"""maglens.spreads: which neighbouring pages are one picture printed across both."""
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
pytest.importorskip("numpy")
from PIL import Image, ImageDraw  # noqa: E402

from maglens import publish, spreads  # noqa: E402
from maglens.store import Store  # noqa: E402

W, H, TOP, BOTTOM = 800, 1016, 60, 110      # a page image with the grey band scans carry above and below
GREY = (128, 128, 128)


def picture(seed, pages=2):
    """A photograph, as far as the rules go: shapes of many colours, no two rows alike."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (W * pages, H), (rnd.randrange(60, 200),) * 3)
    d = ImageDraw.Draw(im)
    for _ in range(90 * pages):
        x, y = rnd.randrange(-100, W * pages), rnd.randrange(-50, H)
        d.ellipse([x, y, x + rnd.randrange(80, 450), y + rnd.randrange(30, 200)],
                  fill=tuple(rnd.randrange(256) for _ in range(3)))
    return im


def text(tone=(255, 255, 255)):
    im = Image.new("RGB", (W, H), tone)
    d = ImageDraw.Draw(im)
    for y in range(TOP + 80, H - BOTTOM - 80, 22):
        d.line([90, y, W - 90, y], fill=(30, 30, 30), width=4)      # lines of text, inside the margins
    return im


def save(d: Path, n: int, im, bands=True):
    d.mkdir(parents=True, exist_ok=True)
    if bands:
        ImageDraw.Draw(im).rectangle([0, 0, W, TOP - 1], fill=GREY)
        ImageDraw.Draw(im).rectangle([0, H - BOTTOM, W, H], fill=GREY)
    im.save(d / f"{n:04d}_{spreads.WIDTH}.webp", "WEBP", quality=80)


def halves(seed, binding):
    """One photograph across two pages -> (the page with the lower number, the one after it)."""
    one = picture(seed)
    left, right = one.crop((0, 0, W, H)), one.crop((W, 0, 2 * W, H))
    return (right, left) if binding == "rb" else (left, right)      # bound on the right: the lower number on the right


def issue(d: Path, binding="rb", spreads_at=(1, 9), bands=True):
    """cover · [1|2] one photograph · [3|4] two pages on the same flat colour · [5|6] text · [7|8] two
    different photographs side by side · [9|10] one photograph"""
    pages = [picture(2, 1), None, None, text((236, 208, 96)), text((236, 208, 96)), text(), text(), picture(3, 1), picture(4, 1),
             text(), text()]
    for k, at in enumerate(spreads_at):
        pages[at], pages[at + 1] = halves(10 + k, binding)
    for n, im in enumerate(pages):
        save(d, n, im if im is not None else text(), bands)
    return list(range(len(pages)))


@pytest.mark.parametrize("binding", ["rb", "lb"])
def test_a_picture_across_two_pages_is_a_spread(tmp_path, binding):
    order = issue(tmp_path, binding)
    got = spreads.find(tmp_path, order)
    assert got["binding"] == binding and got["pairs"] == [[1, 2], [9, 10]]      # not the flat colour, not two photographs
    assert got["trim"] == pytest.approx([TOP / H, BOTTOM / H], abs=0.004)
    assert got["w"][binding == "lb"] > 1.2 and got["w"][binding == "rb"] == 0


def test_a_picture_across_half_the_height_is_a_spread(tmp_path):
    """One photograph across the upper half of both pages; below it each page has a picture of its own."""
    order = issue(tmp_path)
    low, high = halves(20, "rb")
    cut = TOP + (H - TOP - BOTTOM) // 2
    for im, seed in ((low, 21), (high, 22)):
        im.paste(picture(seed, 1).crop((0, cut, W, H)), (0, cut))
    save(tmp_path, 5, low)
    save(tmp_path, 6, high)
    assert spreads.find(tmp_path, order)["pairs"] == [[1, 2], [5, 6], [9, 10]]      # (and still not [7|8])
    match, across = spreads.scores(tmp_path, order)["rb"][5]
    assert match < 0.6 and across > 0.3         # half the gutter does not match: the picture is what counts


def band(d: Path, low: int, seed: int, binding="rb", tall=70):
    """Two pages of text on a flat colour, with one strip of picture across the middle of both: pages
    `low` and `low + 1`."""
    one = picture(seed)
    y = TOP + 380
    for n, x in ((low, W if binding == "rb" else 0), (low + 1, 0 if binding == "rb" else W)):
        im = text((40, 60, 120))
        im.paste(one.crop((x, y, x + W, y + tall)), (0, y))
        save(d, n, im)


def numbered(numbers: dict[int, int]) -> dict[int, list[dict]]:
    """The recognised text of pages that carry their number in the lower outer corner, as boxfix keeps it."""
    return {n: [{"text": f"{v:03d}", "bbox": [0.04, 0.84, 0.08, 0.86]},
                {"text": "この行は本文です、ページ番号ではありません 12", "bbox": [0.2, 0.4, 0.8, 0.42]}]
            for n, v in numbers.items()}


def test_between_facing_pages_a_narrow_picture_is_enough(tmp_path):
    """A drawing across the middle of two pages of text: a spread where the two lie open side by side
    ([5|6]: the issue's other spreads say which pages do), not one leaf further on."""
    order = issue(tmp_path)
    band(tmp_path, 5, 30)
    got = spreads.find(tmp_path, order)
    assert got["pairs"] == [[1, 2], [5, 6], [9, 10]]
    match, across = spreads.scores(tmp_path, order)["rb"][5]
    assert match > 0.9 and 0.03 < across < spreads.PICTURE         # (the flat colour matches; little of it is picture)
    save(tmp_path, 5, text())
    band(tmp_path, 6, 30)                                           # the same two pages, a leaf apart
    assert spreads.find(tmp_path, order)["pairs"] == [[1, 2], [9, 10]]


def test_the_printed_page_numbers_say_which_pages_face_each_other(tmp_path):
    """Pages 3-8 are one picture from end to end, so every gutter among them matches. The scan left a
    page out after page 2: by their numbers it is [4|5] and [6|7] that lie open side by side."""
    order = issue(tmp_path, spreads_at=(1,))
    wide = picture(40, 6)
    for k in range(6):
        save(tmp_path, 8 - k, wide.crop((k * W, 0, (k + 1) * W, H)))        # (bound on the right: 8 is leftmost)
    got = spreads.find(tmp_path, order)
    assert got["pairs"] == [[1, 2], [3, 4], [5, 6], [7, 8]]         # nothing else to go by
    lines = numbered({0: 1, 1: 2, 2: 3, **{n: n + 2 for n in range(3, 11)}})
    got = spreads.find(tmp_path, order, lines=lines)
    assert got["pairs"] == [[1, 2], [4, 5], [6, 7]]
    # the numbers some of the pages show are enough, and a number that is not the page's own does no harm
    some = {n: ln for n, ln in lines.items() if n in (1, 4, 5, 7, 8, 10)}
    some[6] = [{"text": "#03", "bbox": [0.04, 0.84, 0.08, 0.86]}, {"text": "77", "bbox": [0.9, 0.1, 0.94, 0.12]}]
    assert spreads.find(tmp_path, order, lines=some)["pairs"] == [[1, 2], [4, 5], [6, 7]]
    # ... but one number alone does not part what the pictures show
    assert spreads.find(tmp_path, order, lines=numbered({5: 7}))["pairs"] == [[1, 2], [3, 4], [5, 6], [7, 8]]


def test_where_nothing_says_which_pages_face_each_other_a_narrow_picture_is_not_enough(tmp_path):
    order = list(range(11))
    for n in order:
        save(tmp_path, n, text())
    band(tmp_path, 5, 30)
    assert spreads.find(tmp_path, order)["pairs"] == []         # no numbers, no sure spread: [5|6] would be a guess
    assert spreads.find(tmp_path, order, lines=numbered({n: n + 1 for n in order}))["pairs"] == [[5, 6]]
    assert spreads.find(tmp_path, order, lines=numbered({n: n + 2 for n in order}))["pairs"] == []


def test_a_few_numbered_pages_after_a_gap_are_enough():
    """The scan left three pages out after the tenth, and only four pages follow: they go by their own numbers."""
    numbers = [{n + 1} for n in range(10)] + [{14}, {15}, {16}, {17}]
    face = spreads.facing(numbers, [(0.0, 0.0)] * 13)
    assert [i for i, f in enumerate(face) if f] == [1, 3, 5, 7, 10, 12]     # 2|3 ... 8|9, then 14|15 and 16|17
    assert not any(spreads.facing(None, [(0.0, 0.0)] * 13))                 # (nothing to go by: nothing said)
    assert not any(spreads.facing([None] * 14, [(0.0, 0.0)] * 13))


def test_the_cover_is_no_part_of_a_spread(tmp_path):
    issue(tmp_path)
    low, high = halves(50, "rb")
    save(tmp_path, 0, low)
    save(tmp_path, 1, high)
    assert spreads.find(tmp_path, [0, 1, 2, 3, 4])["pairs"] == []


def test_numbers_at_the_edge_of_a_page():
    def at(text, x=0.05, y=0.9):
        return {"text": text, "bbox": [x - 0.02, y - 0.01, x + 0.02, y + 0.01]}
    read = spreads.printed_numbers
    assert read([at("046"), at("047")]) == {46, 47}                         # both numbers of an opening on one page
    assert read([at("p.023"), at("FUDGE 030", 0.94, 0.98), at("page ［045］")]) == {23, 30, 45}
    assert read([at("#03"), at("¥034"), at("8/9"), at("1.5"), at("2026年"), at("12:30"), at("1,200")]) == set()
    assert read([at("12", 0.5, 0.5), at("これは本文の一行です、ページ番号ではない 34")]) == set()     # mid-page; a line of text
    assert read([at("7", 0.5, 0.85)]) == set() and read([at("7", 0.5, 0.85)], trim=(0.0, 0.1)) == {7}
    # the full-width forms recognised text is full of, and the other dashes
    assert read([at("￥034"), at("＃03"), at("８／９"), at("12：30"), at("10〜20"), at("030–031"), at("３０％"), at("1，200")]) == set()
    assert read([at("ｐ.045"), at("０４６")]) == {45, 46}
    assert read(None) == set() and read([{"text": "5"}]) == set()
    # not lines as boxfix writes them
    assert read(["12", {"text": "12", "bbox": [None, 0, 1, 1]}, {"text": "12", "bbox": {"x": 0, "y": 0, "w": 1, "h": 1}}, at("12")]) == {12}
    assert read(1) == set() and read({"text": "12"}) == set()


def test_a_shift_that_makes_a_spread_is_not_given_up_for_a_little_more_picture():
    """Two pages scanned a few pixels apart in height: the strips are compared at several shifts."""
    import numpy as np
    rnd = np.random.default_rng(7)
    rows = rnd.integers(0, 256, size=(600, 3)).astype(np.float32).repeat(3, axis=0)     # a picture, 1800 rows
    match, across = spreads.gutter(rows, np.roll(rows, 4, axis=0))                      # the other page sits 4 px lower
    assert match > 0.9 and across > 0.9
    rank = spreads._rank
    assert rank((0.367, 0.303)) > rank((0.348, 0.3031))     # a hair more picture, but no longer a sure spread
    assert rank((0.9, 0.05)) > rank((0.1, 0.06))            # ... or no longer one between facing pages
    assert rank((0.5, 0.2)) > rank((0.6, 0.1)) and rank((0.6, 0.2)) > rank((0.5, 0.2))      # else: picture, then match


def test_the_papers_own_margin_is_not_cut_off(tmp_path):
    """Scans without a band: the white above and below the text of most pages is the page itself."""
    order = issue(tmp_path, bands=False)
    for n in range(11, 41):
        save(tmp_path, n, text(), bands=False)          # many more pages of text than of pictures
    got = spreads.find(tmp_path, order + list(range(11, 41)))
    assert got["trim"] == [0.0, 0.0] and got["pairs"] == [[1, 2], [9, 10]]


def test_an_issue_with_little_to_go_by_goes_by_the_magazines_other_issues(tmp_path):
    order = issue(tmp_path, "lb", spreads_at=(1,))
    assert spreads.find(tmp_path, order)["pairs"] == []                 # one picture is not enough to say "left"
    got = spreads.find(tmp_path, order, series=[0.0, 6.5])
    assert got["binding"] == "lb" and got["pairs"] == [[1, 2]]
    assert spreads.binding_of([0.0, 0.8], [9.8, 1.5]) == "rb" and spreads.binding_of([2.3, 2.3], [4.1, 11.4]) == "lb"
    assert spreads.binding_of([5.1, 0.0], [0.0, 30.0]) == "rb"          # its own pictures say so


def test_pages_left_out_of_the_reading_order_do_not_part_a_spread(tmp_path):
    issue(tmp_path)
    save(tmp_path, 11, text())          # (a promo page slipped in between the two halves, as page 11)
    assert spreads.find(tmp_path, [0, 1, 11, 2, 3, 4])["pairs"] == []
    assert spreads.find(tmp_path, [0, 1, 2, 3, 4])["pairs"] == [[1, 2]]


def test_an_issue_that_is_not_exported_is_left_for_later(tmp_path):
    order = issue(tmp_path)
    (tmp_path / f"0004_{spreads.WIDTH}.webp").unlink()
    assert spreads.find(tmp_path, order) is None and spreads.find(tmp_path, []) is None


def test_issues_are_looked_at_once_and_published(tmp_path):
    store = Store(tmp_path / "lib.sqlite3", pages_dir=tmp_path / "pages")      # (so that it knows its issues)
    mags = [{"id": i, "path": "", "title": f"SAMPLE {i} ", "pages": 11, "series": "sample", "aspect": 0.79, "mtime": 0}
            for i in ("a", "b", "c")]
    for m in mags:
        store.upsert_magazine(m)
    issue(tmp_path / "pages" / "c", "lb", spreads_at=(1,))
    said = []
    assert spreads.run(store, mags, tmp_path / "pages", say=said.append) == 1
    assert said == ["SAMPLE c：0 个跨页"] and store.spreads("c")["binding"] == "rb"     # one picture: not enough to say "left"
    # another issue of the magazine comes, with more to go by: the first is turned over without being looked at again
    issue(tmp_path / "pages" / "a", "lb")
    issue(tmp_path / "pages" / "b", "lb")
    (tmp_path / "pages" / "b" / f"0004_{spreads.WIDTH}.webp").write_bytes(b"RIFF not an image")     # "b": a broken file
    del said[:]
    assert spreads.run(store, mags, tmp_path / "pages", say=said.append) == 1
    assert said[0].startswith("SAMPLE b：页面图读不了") and len(said) == 3
    assert "SAMPLE a：2 个跨页（左翻）" in said and "SAMPLE c：1 个跨页（左翻）（按同系列其他期改了装订方向）" in said
    assert store.spreads("a")["pairs"] == [[1, 2], [9, 10]] and store.spreads("a")["v"] == spreads.VERSION
    assert store.spreads("c")["binding"] == "lb" and store.spreads("c")["pairs"] == [[1, 2]]
    assert store.spreads("b") is None
    del said[:]
    assert spreads.run(store, [mags[0], mags[2]], tmp_path / "pages", say=said.append) == 0 and said == []      # once
    assert spreads.run(store, mags[2:], tmp_path / "pages", redo=True) == 1     # ... by what is kept of "a"
    assert store.spreads("c")["binding"] == "lb" and store.spreads("c")["pairs"] == [[1, 2]]
    out = tmp_path / "out.sqlite3"
    publish.build_db(store, mags, out)
    pub = Store(out)
    assert pub.spreads("a") == store.spreads("a") and pub.spreads("b") is None
    # an issue looked at before its pages' text was read is looked at again when there is text, and once
    # more when the rest of its pages have been read
    data = tmp_path / "data"
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 0 and store.spreads("a")["text"] == 0
    (data / "ocr").mkdir(parents=True)
    kept = [json.dumps({"page": n, "lines": ln}, ensure_ascii=False) for n, ln in numbered({n: n + 1 for n in range(11)}).items()]
    file = data / "ocr" / "ocr_a.jsonl"
    file.write_text("\n".join(kept[:4]) + "\n", encoding="utf-8")
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 1
    assert store.spreads("a")["text"] == file.stat().st_size > 0
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 0
    # ... or read again: as many pages as before, other text
    file.write_text("\n".join([*kept[:3], json.dumps({"page": 3, "lines": [], "skip": True})]) + "\n", encoding="utf-8")
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 1
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 0
    raw = kept[4].encode("utf-8")                               # ... a record cut off in the middle of a character
    cut = raw[:raw.index("本文".encode("utf-8")) + 1]
    with pytest.raises(UnicodeDecodeError):
        cut.decode("utf-8")
    with file.open("ab") as fh:
        fh.write("\n".join(kept[5:]).encode("utf-8") + b"\n" + cut)
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 1
    assert store.spreads("a")["text"] == file.stat().st_size
    assert store.spreads("a")["pairs"] == [[1, 2], [9, 10]]
    assert spreads.run(store, mags[:1], tmp_path / "pages", data_dir=data) == 0
    # a file that cannot be read at all: that issue goes by its pictures, the others are looked at as ever
    (data / "ocr" / "ocr_c.jsonl").mkdir()
    del said[:]
    assert spreads.run(store, [mags[2], mags[0]], tmp_path / "pages", redo=True, say=said.append, data_dir=data) == 2
    assert said[0].startswith("SAMPLE c：页面文字读不了") and store.spreads("c")["pairs"] == [[1, 2]]
    assert store.spreads("c")["text"] == 0 and store.spreads("a")["text"] == file.stat().st_size
