"""Text boxes corrected from recognised lines (maglens.boxfix). No text recognition here: the lines are
given, the way the helper would report them."""
import copy
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from maglens import boxfix, publish  # noqa: E402
from maglens.store import Store  # noqa: E402

HEADS = ["映画の日にちょうどいい街案内", "古着屋めぐりの午後に寄りたい店", "下北沢トリウッドの上映予定",
         "コーヒーと本を楽しむ喫茶店", "夜まで開いているレコード店"]
TRUE = {f"b{i}": [0.1, 0.1 + 0.17 * i, 0.5, 0.13 + 0.17 * i] for i in range(5)}     # horizontal: read by the helper
TRUE["v1"] = [0.7, 0.2, 0.8, 0.62]                                                 # vertical: not read


def page(stretch=1.0):
    """A page as the model returned it: every box `stretch` times too far down."""
    blocks = [{"id": i, "type": "body", "ja": HEADS[int(i[1])] if i != "v1" else "縦書きの本文がここに入ります",
               "zh": "译文", "bbox": [x0, round(y0 * stretch, 4), x1, round(y1 * stretch, 4)]}
              for i, (x0, y0, x1, y1) in TRUE.items()]
    return {"blocks": blocks, "meta": {"usage": []}}


def lines(ids=("b0", "b1", "b2", "b3", "b4")):
    return [{"text": HEADS[int(i[1])], "conf": 1.0, "bbox": TRUE[i]} for i in ids]


def off(data):
    """How far the page's boxes are from where the text is, at worst."""
    return max(abs(a - b) for blk in data["blocks"] for a, b in zip(blk["bbox"], TRUE[blk["id"]]))


def test_a_stretched_page_is_put_back():
    data = page(1 / 0.9)
    assert off(data) > 0.07
    st = boxfix.apply(data, lines())
    assert st["y"]["applied"] and abs(st["y"]["a"] - 0.9) < 0.005
    assert off(data) < 0.006                    # the vertical block too, which no line was found for
    assert data["meta"]["boxfix"] == boxfix.VERSION and len(data["meta"]["bbox_model"]) == 6


def test_a_page_that_is_right_keeps_its_boxes():
    data = page()
    st = boxfix.apply(data, lines())
    assert not st["y"]["applied"]
    assert next(b for b in data["blocks"] if b["id"] == "v1")["bbox"] == TRUE["v1"]
    assert off(data) < 0.006                    # blocks whose text was found: the lines' box, a little wider


def test_too_little_to_go_by_changes_nothing_else():
    data = page(1 / 0.9)
    before = copy.deepcopy(data["blocks"])
    st = boxfix.apply(data, lines(["b2", "b3"]))    # two lines say nothing about the whole page
    assert not st["y"]["applied"]
    same = lambda bl: [b["bbox"] for b in bl if b["id"] not in ("b2", "b3")]     # noqa: E731
    assert same(data["blocks"]) == same(before)
    assert off({"blocks": [b for b in data["blocks"] if b["id"] in ("b2", "b3")]}) < 0.006   # those two are found
    st = boxfix.apply(page(1 / 0.9), [])            # no lines at all (a page of vertical text)
    assert st["moved"] == 0


def test_boxes_taller_than_their_text_are_not_a_stretched_page():
    data = page()
    for i, more in ((1, 0.06), (3, 0.12)):      # room under the text, more of it further down the page
        data["blocks"][i]["bbox"][3] += more
    before = copy.deepcopy(data["blocks"])
    st = boxfix.apply(data, lines(["b1", "b3"]))
    assert not st["y"]["applied"]               # the lines were in their boxes as it was
    assert [b["bbox"] for b in data["blocks"] if b["id"] in ("b0", "b2", "b4", "v1")] == \
           [b["bbox"] for b in before if b["id"] in ("b0", "b2", "b4", "v1")]


def test_a_block_that_was_right_on_a_stretched_page_stays():
    data = page(1 / 0.9)
    words = "右下の囲み記事の一行目です二行目もここにあります三行目は読めませんでした"
    data["blocks"].append({"id": "b9", "type": "sidebar", "ja": words, "zh": "译文", "bbox": [0.55, 0.8, 0.95, 0.86]})
    part = [{"text": words[:13], "conf": 1.0, "bbox": [0.56, 0.805, 0.94, 0.82]},
            {"text": words[13:24], "conf": 1.0, "bbox": [0.56, 0.825, 0.94, 0.84]}]     # two of its three lines
    assert boxfix.apply(data, lines() + part)["y"]["applied"]
    box = data["blocks"].pop()["bbox"]
    assert box[1] <= 0.805 and box[3] >= 0.84 and off(data) < 0.006


def test_blocks_that_disagree_are_not_a_stretched_page():
    data = page()
    for b, dy in zip(data["blocks"], (0.05, -0.04, 0.06, -0.05, 0.03)):     # each one off its own way
        b["bbox"] = [b["bbox"][0], b["bbox"][1] + dy, b["bbox"][2], b["bbox"][3] + dy]
    st = boxfix.apply(data, lines())
    assert not st["y"]["applied"]
    assert next(b for b in data["blocks"] if b["id"] == "v1")["bbox"] == TRUE["v1"]
    assert off(data) < 0.006                        # found word for word, so each goes to its own place


def test_text_that_is_elsewhere_too_does_not_stretch_a_box():
    data = page()
    extra = [{"text": HEADS[0], "conf": 1.0, "bbox": [0.1, 0.2, 0.5, 0.23]},        # the same words again, lower
             {"text": HEADS[1][:9], "conf": 1.0, "bbox": [0.55, 0.27, 0.95, 0.3]}]   # part of b1, beside its box
    boxfix.apply(data, lines() + extra)
    assert off(data) < 0.006


def test_a_line_that_could_be_two_blocks_is_not_used():
    data = page(1 / 0.9)
    data["blocks"][1]["ja"] = data["blocks"][0]["ja"]       # the same words twice on the page
    got = boxfix.match(data["blocks"], lines(["b0", "b2"]))
    assert set(got) == {"b0", "b2"} and not got["b0"][0]["sure"] and got["b2"][0]["sure"]   # far apart: the nearer
    data["blocks"][1]["bbox"] = [0.1, 0.16, 0.5, 0.19]      # right next to each other: could be either
    assert set(boxfix.match(data["blocks"], lines(["b0", "b2"]))) == {"b2"}


def test_doing_it_again_and_undoing_it():
    data, model = page(1 / 0.9), page(1 / 0.9)
    boxfix.apply(data, lines())
    once = copy.deepcopy(data)
    boxfix.apply(data, lines())                 # starts from the model's boxes again, not from its own result
    assert data == once
    assert boxfix.restore(data) and data == model
    assert not boxfix.restore(data)


def test_paragraphs_put_together_get_the_box_of_the_block_they_start_in():
    """maglens.reflow: "b1" and "b2" were one text cut in two; now "b1" and "b1.1" share the box of the
    column they start in, and "b1.1" runs on into the next. Where the boxes belong is worked out for the
    blocks as the model gave them."""
    plain, data = page(1 / 0.9), page(1 / 0.9)
    stats = boxfix.apply(plain, lines())
    b = {x["id"]: x for x in data["blocks"]}
    data["meta"]["blocks_cut"] = copy.deepcopy(data["blocks"])
    data["blocks"] = [b["b0"], {**b["b1"], "ja": HEADS[1][:6]}, {**b["b1"], "id": "b1.1", "ja": HEADS[1][6:] + HEADS[2]},
                      b["b3"], b["b4"], b["v1"],
                      {"id": "r9", "type": "body", "ja": "手で囲んだ", "zh": "译文", "bbox": [0.55, 0.6, 0.95, 0.9]}]
    model = copy.deepcopy(data)
    assert boxfix.apply(data, lines()) == {**stats, "blocks": stats["blocks"] + 1}      # (+ the one drawn by hand)
    was = {x["id"]: x["bbox"] for x in plain["blocks"]}
    now = {x["id"]: x["bbox"] for x in data["blocks"]}
    assert now["b1"] == now["b1.1"] == was["b1"] and now["b0"] == was["b0"] and now["b4"] == was["b4"]
    assert now["r9"] == [0.55, 0.6, 0.95, 0.9]
    assert set(data["meta"]["bbox_model"]) == set(plain["meta"]["bbox_model"]) - {"b2"} | {"b1.1"}
    assert data["meta"]["blocks_cut"] == model["meta"]["blocks_cut"]                    # the undo copy is not touched
    once = copy.deepcopy(data)
    boxfix.apply(data, lines())
    assert data == once and boxfix.restore(data) and data == model


def test_a_block_added_by_hand_stays_where_it_was_drawn():
    data = page(1 / 0.9)
    data["blocks"].append({"id": "r9", "type": "body", "ja": "手で囲んだ段落のなかの一行", "zh": "译文",
                           "bbox": [0.55, 0.6, 0.95, 0.9], "supplement": True})
    data["blocks"][5]["supplement"] = True      # one the model added in a second pass moves with the page
    part = {"text": "手で囲んだ段落のなかの一行", "conf": 1.0, "bbox": [0.6, 0.7, 0.9, 0.72]}    # the part of it that was read
    assert boxfix.apply(data, lines() + [part])["y"]["applied"]
    assert data["blocks"].pop()["bbox"] == [0.55, 0.6, 0.95, 0.9] and off(data) < 0.006


def test_two_passages_read_as_one_line_do_not_make_one_box():
    data = page()
    both = {"text": "POPEYE " + HEADS[0], "conf": 0.5, "bbox": [0.02, 0.05, 0.9, 0.2]}    # b0 and the logo beside it
    boxfix.apply(data, [both] + lines(["b1", "b2", "b3", "b4"]))
    assert data["blocks"][0]["bbox"] == TRUE["b0"]
    data = page()                               # the block's own words set large on a slant: the box was too small
    data["blocks"][0]["bbox"] = [0.3, 0.05, 0.4, 0.2]
    slant = {"text": HEADS[0], "conf": 1.0, "bbox": [0.1, 0.04, 0.6, 0.22]}
    boxfix.apply(data, [slant] + lines(["b1", "b2", "b3", "b4"]))
    assert data["blocks"][0]["bbox"] == [0.096, 0.037, 0.604, 0.223]


def test_a_box_one_line_off_goes_to_its_lines():
    words = "下北沢の古着屋をめぐる午後にちょうどいい喫茶店の話を聞いた"
    rows = [{"text": words[i:i + 10], "conf": 1.0, "bbox": [0.1, 0.5 + 0.015 * (i // 10), 0.4, 0.51 + 0.015 * (i // 10)]}
            for i in range(0, len(words), 10)]
    data = {"blocks": [{"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.1, 0.525, 0.4, 0.565]}]}
    boxfix.apply(data, rows)                    # the first line is above the box, the box runs on below the last
    assert data["blocks"][0]["bbox"] == [0.096, 0.497, 0.404, 0.543]


def test_text_in_a_narrow_column_counts_as_read():
    words = "下北沢の古着屋をめぐる午後にちょうどいい喫茶店の話を聞いた"
    blk = {"id": "b0", "type": "caption", "ja": words, "zh": "译文", "bbox": [0.1, 0.1, 0.2, 0.3]}
    rows = [{"text": words[i:i + 5], "conf": 1.0, "bbox": [0.11, 0.12 + 0.02 * (i // 5), 0.18, 0.135 + 0.02 * (i // 5)]}
            for i in range(0, len(words), 5)]
    found = boxfix.match([blk], rows)["b0"]
    assert len(found) == 6 and boxfix._cover(found, blk) == 1.0     # the letters either side of a line break too
    data = {"blocks": [blk]}
    boxfix.apply(data, rows)
    assert data["blocks"][0]["bbox"] == [0.106, 0.117, 0.184, 0.238]    # drawn in to the lines


def test_a_short_last_line_stays_in_the_box():
    data = page()
    data["blocks"][0].update(ja=HEADS[0] + "のです。", bbox=[0.1, 0.1, 0.5, 0.17])
    widow = {"text": "す。", "conf": 1.0, "bbox": [0.1, 0.14, 0.14, 0.165]}     # too short to be told apart
    column = {"text": "縦", "conf": 0.3, "bbox": [0.3, 0.12, 0.32, 0.6]}         # reaches in from elsewhere
    boxfix.apply(data, lines() + [widow, column])
    assert 0.165 <= data["blocks"][0]["bbox"][3] < 0.2


def test_an_id_that_is_a_number_comes_back_from_the_store():
    data = page(1 / 0.9)
    for b in data["blocks"]:
        b["id"] = 7 if b["id"] == "b0" else b["id"]
    model = copy.deepcopy(data)
    assert boxfix.apply(data, lines(["b1", "b2", "b3", "b4"]))["y"]["applied"]
    data = json.loads(json.dumps(data))         # as the store keeps it: the keys of bbox_model are strings
    assert data["blocks"][0]["bbox"] != model["blocks"][0]["bbox"]
    assert boxfix.restore(data) and data["blocks"] == model["blocks"]


def test_a_page_that_is_not_what_it_should_be():
    odd = {"blocks": [{"id": "b0", "ja": "x", "bbox": ["a", 0, 1, 1]}, "junk", {"id": "b1", "bbox": [0.1, 0.1]}],
           "meta": None}
    assert boxfix.apply(odd, lines())["moved"] == 0 and odd["meta"] == {"boxfix": boxfix.VERSION}
    assert not boxfix.restore({"blocks": None, "meta": None})
    assert boxfix._mark({"meta": "x"}) is None and boxfix._mark({"meta": {"boxfix": 1}}) == 1
    same = page(1 / 0.9)                        # two blocks with one id: no telling them apart, so left alone
    same["blocks"][1]["id"] = "b0"
    assert boxfix.apply(same, lines())["y"]["applied"] and len(same["meta"]["bbox_model"]) == 4
    assert [b["bbox"] for b in same["blocks"][:2]] == [b["bbox"] for b in page(1 / 0.9)["blocks"][:2]]
    whole = page(1 / 0.9)                       # the model left a box out: the whole page stands in for it
    whole["blocks"][5]["bbox"] = [0, 0, 1, 1]
    whole["blocks"][0]["bbox"] = [0, 0, 1, 1]
    stray = [{"text": "p.", "conf": 1.0, "bbox": [0.02, 0.02, 0.04, 0.03]}, {"text": "12", "conf": 1.0, "bbox": [0.9, 0.95, 0.95, 0.97]}]
    assert boxfix.apply(whole, lines() + stray)["y"]["applied"] and whole["blocks"][5]["bbox"] == [0, 0, 1, 1]
    assert off({"blocks": whole["blocks"][:1]}) < 0.006     # found: its own lines, not every stray one on the page


def test_a_box_is_not_cut_down_to_the_part_that_was_read():
    data = page()
    data["blocks"][0].update(ja=HEADS[0] + "（写真はイメージです）", bbox=[0.1, 0.1, 0.5, 0.16])   # two lines; one read
    boxfix.apply(data, lines())
    x0, y0, x1, y1 = data["blocks"][0]["bbox"]
    assert y0 <= 0.1 and y1 >= 0.16
    data = page()                               # the same words three times; found once
    data["blocks"][0].update(ja=" / ".join([HEADS[0]] * 3), bbox=[0.1, 0.1, 0.5, 0.22])
    boxfix.apply(data, lines())
    assert data["blocks"][0]["bbox"][1] <= 0.1 and data["blocks"][0]["bbox"][3] >= 0.22


def test_pages_in_the_store_and_what_is_published(tmp_path, monkeypatch):
    store = Store(tmp_path / "maglens.sqlite3")
    store.upsert_magazine({"id": "x", "path": "", "title": "x", "series": "x", "pages": 2, "aspect": 0.7, "mtime": 0})
    store.save_page("x", 0, page(1 / 0.9), 0.0, "m", "v1")
    store.save_page("x", 1, page(1 / 0.9), 0.0, "m", "v1")
    mag = store.magazine("x")
    # not built here: nothing happens, and nothing is built on the way (publish must never start a compiler)
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False) is None

    exe = tmp_path / "bin" / "ocr"
    exe.parent.mkdir()
    exe.write_text("")
    read = []

    def fake_lines(exe, mag, pages, pages_dir, cache):
        read.append(pages)
        return {0: lines()}                     # page 1: no image to read
    monkeypatch.setattr(boxfix, "read_lines", fake_lines)
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False) == 1
    assert off(store.page("x", 0)["data"]) < 0.006 and off(store.page("x", 1)["data"]) > 0.07
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False) == 0
    assert read == [[0, 1], [1]]                # a page is checked once; the one without an image again

    # put back on purpose: stays put back (publish runs this every time), until asked to do it again
    assert boxfix.restore_all(store, [mag]) == 1 and off(store.page("x", 0)["data"]) > 0.07
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False) == 0 and read == [[0, 1], [1]]
    assert boxfix.run(tmp_path, store, [mag], tmp_path / "pages", build=False, redo=True) == 1
    assert off(store.page("x", 0)["data"]) < 0.006

    # a page translated again after it was read is not overwritten with the old translation
    row = store.all_pages("x")[1]
    store.save_page("x", 1, {"blocks": [], "meta": {}}, 0.0, "m", "v2")
    assert not store.set_page_data("x", 1, row["data"], row["updated"])
    assert store.page("x", 1)["data"]["blocks"] == []
    # nor a page put back while it was being corrected (an export in its box step, and --restore)
    row = store.all_pages("x")[0]
    assert boxfix._mark(row["data"]) == boxfix.VERSION and boxfix.restore_all(store, [mag]) == 1
    assert Store.marks(row["data"]) == (boxfix.VERSION, None)
    assert not store.set_page_data("x", 0, row["data"], row["updated"], Store.marks(row["data"]))
    assert boxfix._mark(store.page("x", 0)["data"]) == boxfix.OFF

    out = tmp_path / "out.sqlite3"
    publish.build_db(store, [mag], out)
    meta = json.loads(sqlite3.connect(out).execute("select data from pages where page=0").fetchone()[0])["meta"]
    assert meta == {}                           # readers get the corrected boxes and nothing about how


def _issue(tmp_path, pages=4):
    """An issue of published page images (empty files: the helper is a stand-in). -> a way to read its lines"""
    (tmp_path / "pages" / "x").mkdir(parents=True)
    for n in range(pages):
        (tmp_path / "pages" / "x" / f"{n:04d}_{boxfix.OCR_WIDTH}.webp").write_bytes(b"")
    return lambda exe, pages, name: boxfix.read_lines(exe, {"id": "x", "path": ""}, pages, tmp_path / "pages",
                                                      tmp_path / "lines" / name)


def test_a_helper_that_fails(tmp_path):
    """A page the helper gives nothing for costs that page only, once the helper is seen to work; a helper
    of no use stops the run, and nothing is written down about the pages."""
    read = _issue(tmp_path)
    cached = lambda name: boxfix.cached_lines(tmp_path / "lines" / name)     # noqa: E731
    exe, script = tmp_path / "helper", tmp_path / "helper.py"
    exe.write_text(f'''#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n''')     # (a path may have spaces)
    exe.chmod(0o755)
    stand_in = """import json, sys
for p in sys.argv[1:]:
    if "0001_" in p:
        sys.exit(1)             # dies on page 1, before the pages after it
    print(json.dumps({"path": p, "lines": [{"text": "x", "bbox": [0, 0, 1, 1]}]}))
"""
    script.write_text(stand_in)
    got = read(exe, [0, 1, 2], "x.jsonl")
    assert sorted(got) == [0, 1, 2] and got[0] and got[1] == []     # it reads the others: so it is that page
    assert cached("x.jsonl") == got

    (tmp_path / "broken").write_text("not a program")
    (tmp_path / "broken").chmod(0o755)
    with pytest.raises(boxfix.Stuck):           # cannot be run at all: not once per page
        read(tmp_path / "broken", [0, 1, 2], "y.jsonl")
    script.write_text(stand_in.replace('"0001_"', '"_"'))    # runs, and reads nothing whatever the page
    assert read(exe, [0, 1, 2], "y.jsonl") == {} and cached("y.jsonl") == {}    # no telling whose doing it is
    with pytest.raises(boxfix.Stuck):           # ... but here is a page it has read before, and no longer reads
        read(exe, [0, 1, 2, 3], "x.jsonl")
    assert sorted(cached("x.jsonl")) == [0, 1, 2]

    # a record cut off by an interrupted run does not swallow the next one
    cut = tmp_path / "lines" / "x.jsonl"
    cut.write_text(cut.read_text() + '{"page": 3, "lin')
    script.write_text(stand_in)
    assert sorted(read(exe, [0, 1, 2, 3], "x.jsonl")) == [0, 1, 2, 3] and sorted(cached("x.jsonl")) == [0, 1, 2, 3]


def test_a_page_the_helper_hangs_on(tmp_path, monkeypatch):
    read = _issue(tmp_path, 3)
    cached = lambda name: boxfix.cached_lines(tmp_path / "lines" / name)     # noqa: E731
    asked = []

    def hangs_on(*bad):
        def fake(exe, images, wait):
            asked.append(sorted(images.values()))
            return None if set(bad) & set(images.values()) else {n: [{"text": "x", "bbox": [0, 0, 1, 1]}] for n in images.values()}
        return fake
    monkeypatch.setattr(boxfix, "_recognise", hangs_on(1))
    got = read(None, [0, 1, 2], "z.jsonl")
    assert sorted(got) == [0, 1, 2] and got[1] == [] and asked == [[0, 1, 2], [0], [1], [1], [2]]   # the others are read
    assert read(None, [0, 1, 2], "z.jsonl") == got and len(asked) == 5      # and that one is not tried again
    boxfix.forget_unread(tmp_path / "lines" / "z.jsonl")                    # until --redo
    assert sorted(cached("z.jsonl")) == [0, 2]
    asked.clear()                               # the one page left: it still reads a page it read before
    assert read(None, [0, 1, 2], "z.jsonl")[1] == [] and asked == [[1], [1], [0]] and sorted(cached("z.jsonl")) == [0, 1, 2]
    # it comes back from nothing: that is not the pages, and none is written down as unreadable
    monkeypatch.setattr(boxfix, "_recognise", hangs_on(0, 1, 2))
    with pytest.raises(boxfix.Stuck) as stuck:
        read(None, [0, 1, 2], "w.jsonl")
    assert stuck.value.lines == {} and cached("w.jsonl") == {}


def test_a_helper_that_hangs_stops_the_run(tmp_path, monkeypatch):
    store = Store(tmp_path / "maglens.sqlite3")
    for mid in ("x", "y"):
        store.upsert_magazine({"id": mid, "path": "", "title": mid, "series": "x", "pages": 1, "aspect": 0.7, "mtime": 0})
        store.save_page(mid, 0, page(1 / 0.9), 0.0, "m", "v1")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ocr").write_text("")
    asked, said = [], []

    def hangs(exe, mag, pages, pages_dir, cache):
        asked.append(mag["id"])
        e = boxfix.Stuck()
        e.lines = {}
        raise e
    monkeypatch.setattr(boxfix, "read_lines", hangs)
    mags = [store.magazine("x"), store.magazine("y")]
    assert boxfix.run(tmp_path, store, mags, tmp_path / "pages", build=False, say=said.append) == 0
    assert asked == ["x"] and "没有反应" in said[-1]      # not once more per issue


def test_running_beside_a_batch_leaves_its_pages_alone(tmp_path):
    store = Store(tmp_path / "maglens.sqlite3")
    store.upsert_magazine({"id": "x", "path": "", "title": "x", "series": "x", "pages": 1, "aspect": 0.7, "mtime": 0})
    store.set_status("x", 0, "running")
    assert Store(tmp_path / "maglens.sqlite3", recover=False).page_statuses("x") == {0: "running"}
    assert Store(tmp_path / "maglens.sqlite3").page_statuses("x") == {0: "error"}
