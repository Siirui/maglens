"""Text boxes corrected from recognised lines (maglens.boxfix). No text recognition here: the lines are
given, the way the helper would report them."""
import copy
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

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
    data = page(0.8)                            # a quarter too far up: pages are off by as much as that
    st = boxfix.apply(data, lines())
    assert st["y"]["applied"] and abs(st["y"]["a"] - 1.25) < 0.01 and off(data) < 0.006
    assert not boxfix.apply(page(0.6), lines())["y"]["applied"]     # ... and not by more
    # More than a fifth is taken on the word of most of the page's text. Where the blocks nobody has read
    # a line of hold a third of it (columns of body text), a few small blocks that are far out say the
    # same, and the columns would go where they say: the blocks that were read go to their lines, each
    # for itself, and the one that was not stays.
    data = page(0.8)
    data["blocks"][-1]["ja"] *= 3               # the vertical block: 42 letters of the page's 110
    assert not boxfix.apply(data, lines())["y"]["applied"]
    now = {b["id"]: b["bbox"] for b in data["blocks"]}
    assert now["v1"] == [0.7, 0.16, 0.8, 0.496]
    assert all(abs(a - b) < 0.006 for i in TRUE if i != "v1" for a, b in zip(now[i], TRUE[i]))
    data = page(1 / 0.9)                        # (a tenth is believed of that page as of any other)
    data["blocks"][-1]["ja"] *= 3
    assert boxfix.apply(data, lines())["y"]["applied"] and off(data) < 0.006
    # ... the blocks that have a line count, however little of them was read: with a line of its own a
    # block goes by that (see test_a_block_that_was_right_on_a_stretched_page_stays)
    words = "右下の囲み記事の一行目です二行目もここにあります三行目は読めませんでした"
    part = [{"text": words[:13], "conf": 1.0, "bbox": [0.56, 0.805, 0.94, 0.82]}]
    for more, applied in (([], False), (part, True)):
        data = page(0.8)
        data["blocks"][-1]["ja"] *= 2
        data["blocks"].append({"id": "b9", "type": "sidebar", "ja": words, "zh": "译文", "bbox": [0.55, 0.64, 0.95, 0.688]})
        assert boxfix.apply(data, lines() + more)["y"]["applied"] is applied
    # ... and not a block that stands for the whole page, or one drawn by hand: those are not moved
    data = page(0.8)
    data["blocks"] += [{"id": "b9", "type": "body", "ja": words, "zh": "译文", "bbox": [0, 0, 1, 1]},
                       {"id": "r1", "type": "body", "ja": words, "zh": "译文", "bbox": [0.55, 0.64, 0.95, 0.688]}]
    assert boxfix.apply(data, lines())["y"]["applied"]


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


def test_a_page_given_with_its_axes_exchanged_is_turned():
    turn = lambda bb: [bb[1], bb[0], bb[3], bb[2]]      # noqa: E731
    data = page()
    for b in data["blocks"]:
        b["bbox"] = turn(b["bbox"])             # [y0, x0, y1, x1]: the order one of the models is used to
    model = copy.deepcopy(data)
    st = boxfix.apply(data, lines())
    assert st["turned"] == 6 and off(data) < 0.006      # the vertical block too, which no line was found for
    assert boxfix.restore(data) and data == model       # what the model gave is kept as it gave it

    # one block whose lines happen to fit the other way round does not turn a page that is right
    data = page()
    data["blocks"][2]["bbox"] = turn(data["blocks"][2]["bbox"])
    st = boxfix.apply(data, lines())
    assert st["turned"] == 0 and off(data) < 0.006      # (found word for word, it goes to its own place)

    # a page with nothing to tell by stays as it is
    data = page()
    for b in data["blocks"]:
        b["bbox"] = turn(b["bbox"])
    before = copy.deepcopy(data["blocks"])
    assert boxfix.apply(data, lines(["b0", "b1"]))["turned"] == 0
    assert [b["bbox"] for b in data["blocks"][2:]] == [b["bbox"] for b in before[2:]]

    # three blocks that say so by a line each against one that says the opposite: too little to turn a page
    data = page()
    for b in data["blocks"][:4] + data["blocks"][5:]:
        b["bbox"] = turn(b["bbox"])             # (all but b4)
    assert boxfix.apply(data, lines(["b0", "b2", "b3", "b4"]))["turned"] == 0
    assert data["blocks"][5]["bbox"] == turn(TRUE["v1"])


def test_a_block_given_the_right_way_round_on_a_turned_page_stays():
    """Answers put together from two passes: the page is turned, one block of it is not."""
    turn = lambda bb: [bb[1], bb[0], bb[3], bb[2]]      # noqa: E731
    more = ["渋谷の古本屋で見つけた雑誌の話", "代々木公園のフリーマーケット情報", "三軒茶屋の小さな映画館について"]
    where = [[0.55, 0.1 + 0.1 * i, 0.95, 0.13 + 0.1 * i] for i in range(3)]
    data = page()
    data["blocks"] += [{"id": f"c{i}", "type": "body", "ja": t, "zh": "译文", "bbox": bb}
                       for i, (t, bb) in enumerate(zip(more, where))]
    for b in data["blocks"]:
        if b["id"] != "b4":
            b["bbox"] = turn(b["bbox"])
    st = boxfix.apply(data, lines() + [{"text": t, "conf": 1.0, "bbox": bb} for t, bb in zip(more, where)])
    assert st["turned"] == 8                    # all but b4
    now = {b["id"]: b["bbox"] for b in data["blocks"]}
    assert max(abs(a - b) for a, b in zip(now["b4"], TRUE["b4"])) < 0.006
    assert all(max(abs(a - b) for a, b in zip(now[f"c{i}"], where[i])) < 0.006 for i in range(3))
    assert now["v1"] == TRUE["v1"]

    # A box that lies across the page's diagonal holds a line of its own either way round (as b1 does
    # above, which went with the page).
    words = "対角線の上にある囲み記事の一行目です二行目は読めませんでした"
    more += ["高円寺の純喫茶で過ごす日曜日の昼下がり", "井の頭公園のボート乗り場と売店のこと"]
    where += [[0.55, 0.7 + 0.1 * i, 0.95, 0.73 + 0.1 * i] for i in range(2)]

    def made(box, ja, *read):                   # -> (how many blocks were turned, where the block is in the end)
        data = page()
        data["blocks"] += [{"id": f"c{i}", "type": "body", "ja": t, "zh": "译文", "bbox": bb}
                           for i, (t, bb) in enumerate(zip(more, where))]
        for b in data["blocks"]:
            if b["id"] != "b4":
                b["bbox"] = turn(b["bbox"])
        data["blocks"].append({"id": "d0", "type": "body", "ja": ja, "zh": "译文", "bbox": box})
        st = boxfix.apply(data, lines() + [{"text": t, "conf": 1.0, "bbox": bb} for t, bb in zip(more, where)] + list(read))
        return st["turned"], data["blocks"][-1]["bbox"]
    first = {"text": words[:18], "conf": 1.0, "bbox": [0.4, 0.43, 0.6, 0.455]}      # one of its two lines was read
    # given the right way round: it holds the line whole, and turned not half of it. It stays as it is
    # (turned, it would be made as wide as the line, and stay as tall as it was wide)
    assert made([0.4, 0.42, 0.6, 0.5], words, first) == (10, [0.4, 0.42, 0.6, 0.5])
    # given as the page was: turned with it
    assert made([0.42, 0.4, 0.5, 0.6], words, first) == (11, [0.4, 0.42, 0.6, 0.5])
    # not much wider than it is tall: the line is too wide for the box turned, but by less than half, and
    # a box that much too small for its text is nothing unusual. Not enough to go against the page
    assert made([0.4, 0.43, 0.6, 0.57], words, dict(first, bbox=[0.4, 0.45, 0.6, 0.475]))[0] == 11
    # far smaller than its line either way round: nothing to tell by
    assert made([0.47, 0.48, 0.53, 0.51], words, dict(first, bbox=[0.4, 0.485, 0.6, 0.51]))[0] == 11
    # a page number whose box is a line off, given as the page was: the box as given lies across the
    # number and the box turned beside it, which makes the wrong one look the nearer. It goes with the page
    n, box = made([0.962, 0.954, 0.974, 0.977], "028", {"text": "028", "conf": 1.0, "bbox": [0.952, 0.974, 0.98, 0.984]})
    assert n == 11 and max(abs(a - b) for a, b in zip(box, [0.952, 0.974, 0.98, 0.984])) < 0.006
    # one line of it in the box as it was given (a column as tall as the box) and the other in the box
    # turned, far from it: the two taken together are of no size with the box as given. It goes with the page
    col = {"text": words[:18], "conf": 1.0, "bbox": [0.03, 0.58, 0.05, 0.92], "v": 1}
    row = {"text": words[18:], "conf": 1.0, "bbox": [0.58, 0.03, 0.92, 0.05]}
    assert made([0.02, 0.56, 0.06, 0.94], words, col, row)[0] == 11
    assert made([0.02, 0.56, 0.06, 0.94], words, col)[0] == 10      # (with the column alone it stays)


def test_body_text_that_holds_its_lines_either_way_round_says_nothing_about_the_page():
    """Lines gained and lost block by block: a block nearly as wide as it is tall lies over most of itself
    when it is turned, and has more lines than all the captions of the page together."""
    turn = lambda bb: [bb[1], bb[0], bb[3], bb[2]]      # noqa: E731
    body = [f"これは本文の第{n}段落でまだ先へと続いていきます" for n in "一二三四五六七八九十百千"]
    data = page()
    data["blocks"].append({"id": "s0", "type": "body", "ja": "".join(body), "zh": "译文", "bbox": [0.56, 0.66, 0.96, 0.96]})
    for b in data["blocks"]:
        b["bbox"] = turn(b["bbox"])
    read = [{"text": t, "conf": 1.0, "bbox": [0.66, 0.67 + 0.023 * i, 0.96, 0.688 + 0.023 * i]} for i, t in enumerate(body)]
    st = boxfix.apply(data, lines() + read)
    assert st["turned"] == 7                    # twelve lines in its box either way, four that are only in theirs turned
    now = {b["id"]: b["bbox"] for b in data["blocks"]}
    assert all(max(abs(a - b) for a, b in zip(now[i], TRUE[i])) < 0.006 for i in TRUE)

    # ... but blocks like that are not what a page is turned for: three that each hold one line more
    # turned than as given, and three lines either way, do not make a page that was given the other way
    # round. Not with a caption or two that were (and whose boxes, turned, are the very size of their
    # lines) either: it takes three blocks that hold lines only when they are turned
    texts = [["春の公園を散歩する人たちの写真", "桜の木の下でお弁当を食べる家族", "川沿いの道を自転車で走る少年", "ベンチで本を読む老人の横顔"],
             ["夏の海辺に並ぶ色とりどりのパラソル", "かき氷を手にした子どもたちの笑顔", "夕暮れの浜辺で花火をする若者", "灯台へ続く坂道に咲く向日葵"],
             ["秋の山小屋で飲む温かい珈琲の湯気", "紅葉した谷を渡る吊り橋の眺め", "焚き火を囲んで語り合う登山仲間", "朝霧の中に浮かぶ遠くの稜線"]]
    more = ["高円寺の純喫茶で過ごす日曜日の午後", "井の頭公園のボート乗り場と売店の話", "三軒茶屋の小さな映画館について書く"]
    where = [[0.6, 0.6 + 0.1 * i, 0.95, 0.63 + 0.1 * i] for i in range(3)]
    for n, turned in ((0, 0), (1, 0), (2, 0), (3, 6)):
        blocks, read = [], []
        for i, words in enumerate(texts):
            d = 0.02 * i
            blocks.append({"id": f"q{i}", "type": "body", "ja": "".join(words), "zh": "译文",
                           "bbox": [0.1 + d, 0.05 + d, 0.5 + d, 0.45 + d]})
            read += [{"text": t, "conf": 1.0, "bbox": [0.15 + d, y + d, 0.4 + d, y + d + 0.02]}
                     for t, y in zip(words, (0.15, 0.25, 0.35, 0.475))]     # the last one under the box, in it when turned
        blocks += [{"id": f"k{i}", "type": "caption", "ja": more[i], "zh": "译文", "bbox": turn(where[i])} for i in range(n)]
        read += [{"text": more[i], "conf": 1.0, "bbox": where[i]} for i in range(n)]
        assert boxfix.apply({"blocks": blocks, "meta": {"usage": []}}, read)["turned"] == turned


def test_a_page_is_not_turned_on_the_word_of_boxes_far_bigger_than_their_lines():
    """Boxes in the wrong places: big ones over a page full of text hold a few of their lines wherever
    they lie, turned too. One of the blocks that say so has to be a witness: its box, turned, is the size
    of its lines."""
    words = ["編集部の質問に答える一行目の文章", "吉村さんが語る重ね着の考え方の話", "最後に靴と鞄の合わせ方を聞いた"]

    def made(*widths):          # three blocks: each one's line is in its box turned, and this wide
        blocks = [{"id": f"m{i}", "type": "body", "ja": t + "と、その先に続く読めなかった長い本文", "zh": "译文",
                   "bbox": [0.62, 0.04 + 0.2 * i, 0.9, 0.22 + 0.2 * i]} for i, t in enumerate(words)]
        read = [{"text": t, "conf": 1.0, "bbox": [0.05 + 0.2 * i, 0.7, 0.05 + 0.2 * i + w, 0.72]}
                for i, (t, w) in enumerate(zip(words, widths))]
        data = {"blocks": blocks, "meta": {"usage": []}}
        return boxfix.apply(data, read)["turned"]
    assert made(0.06, 0.06, 0.06) == 0          # in boxes 0.18 wide when turned: they could be anybody's
    assert made(0.06, 0.06, 0.15) == 3          # one that is as long as its box, and the page is turned


def test_some_blocks_of_a_page_given_with_their_axes_exchanged_are_turned():
    """The model falls into the other order for part of a page: as many blocks given one way as the other."""
    turn = lambda bb: [bb[1], bb[0], bb[3], bb[2]]      # noqa: E731
    first = ["渋谷の古本屋で見つけた雑誌の話です", "代々木公園のフリーマーケット情報", "三軒茶屋の小さな映画館について書く",
             "高円寺の純喫茶で過ごす日曜日の午後", "井の頭公園のボート乗り場と売店の話"]
    second = ["表紙の色あせた七〇年代の号だった", "毎月第二土曜の朝から開かれている", "二本立てで千円という値段がうれしい",
              "ナポリタンとクリームソーダを頼む", "白鳥の形をした舟がいちばん人気だ"]
    where = [[0.55, 0.1 + 0.12 * i, 0.95, 0.16 + 0.12 * i] for i in range(5)]
    line = lambda text, bb, **kw: {"text": text, "conf": 1.0, "bbox": bb, **kw}     # noqa: E731

    def made(n, *more, base=("b0", "b1", "b2", "b3", "b4"), whole=False):
        # n captions of two lines given the other way round on a page that is right (the helper read the
        # first line of each; `whole`: both), and these (block, the lines of it that were read); `base`:
        # the blocks of the page itself that were read
        data = page()
        data["blocks"] += [{"id": f"e{i}", "type": "caption", "ja": first[i] + second[i], "zh": "译文", "bbox": turn(where[i])}
                           for i in range(n)] + [dict(b) for b, _ in more]
        read = [line(first[i], where[i][:3] + [where[i][1] + 0.028]) for i in range(n)]
        read += [line(second[i], [where[i][0], where[i][1] + 0.032, where[i][2], where[i][3]]) for i in range(n if whole else 0)]
        st = boxfix.apply(data, lines(base) + read + [ln for _, lns in more for ln in lns])
        return st["turned"], {b["id"]: b["bbox"] for b in data["blocks"]}
    n, now = made(5)
    assert n == 5                               # the five, and nothing else:
    assert all(max(abs(a - b) for a, b in zip(now[f"e{i}"], where[i])) < 0.006 for i in range(5))
    assert all(max(abs(a - b) for a, b in zip(now[i], TRUE[i])) < 0.006 for i in TRUE if i != "v1")
    assert now["v1"] == TRUE["v1"]              # one nobody read a line of stays as it was given
    # four are too few to go by (half read, they are not found for sure either: they stay as they are)
    n, now = made(4)
    assert n == 0 and all(now[f"e{i}"] == turn(where[i]) for i in range(4))
    # By blocks, not by lines: ten lines that way against two the other are not a page given that way
    # when the blocks are five against two. Those five are turned, and no more
    n, now = made(5, base=("b0", "b2"), whole=True)
    assert n == 5 and now["v1"] == TRUE["v1"] and max(abs(a - b) for a, b in zip(now["b1"], TRUE["b1"])) < 1e-9

    # A box in the wrong place holds a line of its block by accident when it is turned. Such a block is no
    # witness, whether the line is wider than the box turned ...
    words = "欄外に置かれた長い注意書きの一行です"
    wide = ({"id": "w0", "type": "caption", "ja": words, "zh": "译文", "bbox": [0.86, 0.3, 0.89, 0.5]},
            [line(words, [0.15, 0.865, 0.65, 0.885])])
    assert made(4, wide)[0] == 0
    assert made(5, wide)[0] == 5                # ... and it is not turned with the others
    # ... or the box turned is far bigger than the line
    words = "ページ下の広告欄にある短いコピー"
    loose = ({"id": "g0", "type": "caption", "ja": words, "zh": "译文", "bbox": [0.84, 0.1, 0.99, 0.9]},
             [line(words, [0.2, 0.9, 0.5, 0.92])])
    assert made(4, loose)[0] == 0
    assert made(5, loose)[0] == 6               # (turned with the others: its line is in the box that way, and fits)
    # ... or it is a column that runs across the box turned
    words = "余白に縦書きで入った撮影者の名前と日付"
    across = ({"id": "k0", "type": "credit", "ja": words, "zh": "译文", "bbox": [0.9, 0.1, 0.93, 0.5]},
              [line(words, [0.29, 0.83, 0.31, 1.0], v=1)])
    assert made(4, across)[0] == 0
    # One that holds a line as it was given too (the first of its two, where the two boxes cross) and more
    # of them turned is turned with the others
    words = ["対角線の近くにある見出しの一行目", "その短い二行目"]
    both = ({"id": "h0", "type": "heading", "ja": "".join(words), "zh": "译文", "bbox": turn([0.6, 0.7, 0.9, 0.76])},
            [line(words[0], [0.6, 0.7, 0.9, 0.728]), line(words[1], [0.6, 0.732, 0.72, 0.76])])
    n, now = made(5, both)
    assert n == 6 and max(abs(a - b) for a, b in zip(now["h0"], [0.6, 0.7, 0.9, 0.76])) < 0.006
    assert made(4, both)[0] == 0                # ... and is no witness

    # Columns of vertical text: as long as the box turned is tall
    told = ["神保町の古書店街を歩いた日の記録", "鎌倉の海辺で読んだ文庫本の感想", "吉祥寺の雑貨店で買った器のこと",
            "上野の美術館で見た展覧会の話", "浅草の老舗で食べた天丼の思い出"]
    tall = [[0.55 + 0.08 * i, 0.1, 0.59 + 0.08 * i, 0.5] for i in range(5)]
    data = page()
    data["blocks"] += [{"id": f"t{i}", "type": "body", "ja": told[i] + second[i], "zh": "译文", "bbox": turn(tall[i])}
                       for i in range(5)]
    st = boxfix.apply(data, lines() + [line(told[i], [tall[i][0] + 0.005, 0.1, tall[i][0] + 0.025, 0.5], v=1) for i in range(5)])
    now = {b["id"]: b["bbox"] for b in data["blocks"]}
    assert st["turned"] == 5 and all(max(abs(a - b) for a, b in zip(now[f"t{i}"], tall[i])) < 0.006 for i in range(5))
    assert now["v1"] == TRUE["v1"]


def test_a_block_far_from_its_box_is_known_by_two_lines_or_by_its_size():
    """A long line that reads like one block only is that block's wherever it lies ..."""
    words, rows = _four_lines()                 # a paragraph: its lines, a third of the page from its box
    data = {"blocks": [{"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.5, 0.85, 0.8, 0.91]}]}
    assert [f["sure"] for f in boxfix.match(data["blocks"], rows[:2])["b0"]] == [True, True]
    boxfix.apply(data, rows)
    assert data["blocks"][0]["bbox"] == [0.096, 0.497, 0.404, 0.558]
    # ... one line by itself only when it is as long as the box and begins where it does: the block, put
    # too far down the page
    data = page()
    data["blocks"][2]["bbox"] = [0.1, 0.75, 0.5, 0.78]
    assert boxfix.match(data["blocks"], lines())["b2"][0]["sure"]
    boxfix.apply(data, lines())
    assert off(data) < 0.006
    # ... or when the box holds it once its two axes are exchanged: one block of a page given that way
    data = page()
    data["blocks"][4]["bbox"] = [0.78, 0.1, 0.81, 0.5]
    assert boxfix.apply(data, lines())["turned"] == 0 and off(data) < 0.006
    # of another size it may as well be the same words printed twice: a headline in letters that cannot
    # be read, and again, small, somewhere else. The box stays on the headline.
    data = page()
    data["blocks"][2]["bbox"] = [0.55, 0.75, 0.95, 0.81]
    assert "b2" not in boxfix.match(data["blocks"], lines())
    boxfix.apply(data, lines())
    assert data["blocks"][2]["bbox"] == [0.55, 0.75, 0.95, 0.81]
    # one of a paragraph's lines by itself, far away: a sentence of it under a picture (the block's box
    # would go there, as big as it is)
    data = {"blocks": [{"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.5, 0.85, 0.8, 0.91]}]}
    boxfix.apply(data, rows[:1])
    assert data["blocks"][0]["bbox"] == [0.5, 0.85, 0.8, 0.91]
    # ... and a short line never: the same few letters are somewhere else on a page often enough
    data = page()
    data["blocks"][2].update(ja="映画館", bbox=[0.55, 0.75, 0.95, 0.78])
    short = {"text": "映画館", "conf": 1.0, "bbox": [0.1, 0.44, 0.2, 0.47]}
    assert "b2" not in boxfix.match(data["blocks"], lines(["b0", "b1", "b3", "b4"]) + [short])


def test_one_line_far_away_is_the_blocks_on_a_page_whose_boxes_are_all_over_the_place():
    """A list of contents the model put too far down, box after box: three blocks that are not where
    their boxes are say what kind of page it is, and a heading that is known by its one line is where that
    line is. (On a page with two such blocks it is the same words printed twice, as likely as not.)"""
    texts = ["下北沢の古着屋をめぐる午後にちょうどいい喫茶店の話を聞く", "代々木公園のフリーマーケット情報と三軒茶屋の小さな映画館",
             "渋谷の古本屋で見つけた雑誌の話"]
    head = "夜まで開いているレコード店"

    def made(astray):
        blocks, rows = [], []
        for i, t in enumerate(texts):
            y = 0.1 + 0.1 * i
            parts = (t[:len(t) // 2], t[len(t) // 2:]) if len(t) > 20 else (t,)
            rows += [{"text": part, "conf": 1.0, "bbox": [0.1, y + 0.015 * k, 0.4, y + 0.01 + 0.015 * k]}
                     for k, part in enumerate(parts)]
            down = (0.3, 0.3, 0.06)[i] if i < astray else 0.0    # the third only a few lines down
            blocks.append({"id": f"p{i}", "type": "body", "ja": t, "zh": "译文", "bbox": [0.1, y + down, 0.4, y + 0.03 + down]})
        blocks.append({"id": "h", "type": "heading", "ja": head, "zh": "译文", "bbox": [0.1, 0.75, 0.45, 0.79]})
        return {"blocks": blocks}, rows + [{"text": head, "conf": 1.0, "bbox": [0.1, 0.4, 0.3, 0.415]}]

    data, rows = made(3)
    assert boxfix.match(data["blocks"], rows)["h"][0]["far"]
    boxfix.apply(data, rows)
    assert data["blocks"][3]["bbox"] == [0.096, 0.397, 0.304, 0.418]
    assert [b["bbox"][1] for b in data["blocks"][:3]] == [0.097, 0.197, 0.297]
    data, rows = made(2)
    assert "h" not in boxfix.match(data["blocks"], rows)
    boxfix.apply(data, rows)
    assert data["blocks"][3]["bbox"] == [0.1, 0.75, 0.45, 0.79] and data["blocks"][0]["bbox"][1] == 0.097


def _four_lines():
    words = "下北沢の古着屋をめぐる午後にちょうどいい喫茶店の話を聞いたあとで映画を一本だけ観る"
    rows = [{"text": words[i:i + 10], "conf": 1.0, "bbox": [0.1, 0.5 + 0.015 * (i // 10), 0.4, 0.51 + 0.015 * (i // 10)]}
            for i in range(0, len(words), 10)]
    return words, rows


def test_a_box_grows_towards_the_lines_that_were_read():
    """Too little of the block was read to draw its box around the lines: the box is made bigger, the least
    that takes them in (the lines that were not read are as likely where it was as anywhere)."""
    words, rows = _four_lines()
    blk = {"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.1, 0.53, 0.4, 0.59]}   # two lines low
    data = {"blocks": [copy.deepcopy(blk)]}
    boxfix.apply(data, rows[:2])                # the first two of its four lines; the second is at the box
    assert data["blocks"][0]["bbox"] == [0.1, 0.497, 0.4, 0.59]
    # along the lines it is as wide as they are: that is how wide the block is
    data = {"blocks": [{**blk, "bbox": [0.25, 0.53, 0.45, 0.59]}]}
    boxfix.apply(data, rows[:2])
    assert data["blocks"][0]["bbox"] == [0.096, 0.497, 0.404, 0.59]
    # lines that are in the box already change nothing
    data = {"blocks": [{**blk, "bbox": [0.1, 0.49, 0.4, 0.56]}]}
    boxfix.apply(data, rows[1:3])
    assert data["blocks"][0]["bbox"] == [0.1, 0.49, 0.4, 0.56] and "bbox_model" not in data["meta"]


def test_a_box_ends_where_another_blocks_lines_begin():
    """... as far as another block's lines: a block is in one piece."""
    words, rows = _four_lines()
    blk = {"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.1, 0.53, 0.4, 0.59]}
    other = {"id": "b1", "type": "caption", "ja": "三軒茶屋の小さな映画館について", "zh": "译文", "bbox": [0.1, 0.57, 0.4, 0.59]}
    theirs = {"text": other["ja"], "conf": 1.0, "bbox": [0.1, 0.575, 0.4, 0.585]}       # in the lower part of b0's box
    data = {"blocks": [copy.deepcopy(blk), copy.deepcopy(other)]}
    boxfix.apply(data, rows[:2] + [theirs])
    assert data["blocks"][0]["bbox"] == [0.1, 0.497, 0.4, 0.573]        # its other two lines are in it still
    assert data["blocks"][1]["bbox"] == [0.096, 0.572, 0.404, 0.588]


def test_a_box_far_from_its_lines_is_moved_to_them():
    """Lines further from the box than it is tall: it was in the wrong place, and is not stretched all the way."""
    words, rows = _four_lines()
    data = {"blocks": [{"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.1, 0.62, 0.4, 0.68]}]}
    boxfix.apply(data, rows[:2])
    assert data["blocks"][0]["bbox"] == [0.1, 0.497, 0.4, 0.557]


def test_lines_that_cannot_be_the_blocks_do_not_keep_its_box_big():
    """Read from beginning to end, a block's box is drawn around its lines: nobody's lines that happen to lie
    in the box are its own only as far as there is text of it left over (two letters at the end of a paragraph)."""
    data = page()
    data["blocks"][0]["bbox"] = [0.1, 0.1, 0.5, 0.25]                   # far taller than its one line
    stray = {"text": "だれのものでもない一行がここにある", "conf": 1.0, "bbox": [0.1, 0.2, 0.45, 0.22]}
    boxfix.apply(data, lines() + [stray])
    assert data["blocks"][0]["bbox"] == [0.096, 0.097, 0.504, 0.133]


def _columns(text, x1, y0, y1, n=3, pitch=0.02):
    """`text` set in `n` columns from `x1` leftwards, as maglens.vertical reads them."""
    per = -(-len(text) // n)
    return [{"text": text[i * per:(i + 1) * per], "conf": 1.0, "v": 1,
             "bbox": [round(x1 - pitch * i - 0.012, 4), y0, round(x1 - pitch * i, 4), y1]} for i in range(n)]


TIERS = ["朝の散歩で見つけた小さなパン屋の話をしようと思う", "古い映画館の二階にある喫茶室でコーヒーを飲んだ",
         "川沿いの道を自転車で走ると気持ちのいい季節になった", "商店街の外れにある古本屋で昔の雑誌を三冊買った"]


def test_a_page_of_vertical_text_that_is_off_is_put_back():
    true = [[0.3, 0.1 + 0.2 * i, 0.9, 0.25 + 0.2 * i] for i in range(4)]         # four tiers, one block in each
    data = {"blocks": [{"id": f"t{i}", "type": "body", "ja": t, "zh": "译文",
                        "bbox": [bb[0], round(bb[1] / 0.9, 4), bb[2], round(bb[3] / 0.9, 4)]}
                       for i, (t, bb) in enumerate(zip(TIERS, true))]
            + [{"id": "c0", "type": "caption", "ja": "読めなかった手書きの説明", "zh": "译文", "bbox": [0.05, 0.5, 0.2, 0.6]}]}
    read = [ln for t, bb in zip(TIERS, true) for ln in _columns(t, 0.9, bb[1], bb[3])]
    st = boxfix.apply(data, read)
    assert st["y"]["applied"] and abs(st["y"]["a"] - 0.9) < 0.005
    now = {b["id"]: b["bbox"] for b in data["blocks"]}
    assert all(abs(now[f"t{i}"][1] - true[i][1]) < 0.006 and abs(now[f"t{i}"][3] - true[i][3]) < 0.006 for i in range(4))
    assert now["c0"] == [0.05, 0.45, 0.2, 0.54]         # nothing was read of it: by as much as the page is off


def test_vertical_boxes_taller_than_their_columns_are_not_a_page_that_is_off():
    """By their middles, three boxes that reach too far down would say what two blocks that really are too low
    say, and the title would go up with them."""
    true = [[0.2 + 0.25 * i, 0.3, 0.3 + 0.25 * i, 0.66] for i in range(3)]
    blocks = [{"id": f"t{i}", "type": "body", "ja": t, "zh": "译文", "bbox": [bb[0], bb[1], bb[2], bb[3] + 0.08]}
              for i, (t, bb) in enumerate(zip(TIERS, true))]
    low = {"b0": [0.1, 0.14, 0.5, 0.17], "b4": [0.1, 0.82, 0.5, 0.85]}                # each 0.04 under its text
    blocks += [{"id": i, "type": "body", "ja": HEADS[int(i[1])], "zh": "译文", "bbox": bb} for i, bb in low.items()]
    blocks.append({"id": "h0", "type": "title", "ja": "大きな見出し", "zh": "译文", "bbox": [0.1, 0.03, 0.9, 0.08]})
    read = [ln for t, bb in zip(TIERS, true) for ln in _columns(t, bb[2], bb[1], bb[3])]
    read += [{"text": HEADS[int(i[1])], "conf": 1.0, "bbox": [bb[0], bb[1] - 0.04, bb[2], bb[3] - 0.04]} for i, bb in low.items()]
    # (a column that stands by itself the helper reads with the rest of the page: it comes without the
    # mark maglens.vertical gives its lines, and is a column all the same, by its shape)
    bare = [{k: v for k, v in ln.items() if k != "v"} for ln in read]
    for lines_ in (read, bare):
        data = {"blocks": copy.deepcopy(blocks)}
        st = boxfix.apply(data, lines_)
        assert not st["y"]["applied"]
        now = {b["id"]: b["bbox"] for b in data["blocks"]}
        assert now["h0"] == [0.1, 0.03, 0.9, 0.08]
        assert all(abs(now[f"t{i}"][1] - 0.3) < 0.006 and abs(now[f"t{i}"][3] - 0.66) < 0.006 for i in range(3))
        assert all(abs(now[i][1] - (bb[1] - 0.04)) < 0.006 for i, bb in low.items())     # each found by its own line
    found = boxfix.match(blocks, bare)
    assert all(f["v"] for f in found["t0"]) and not any(f["v"] for f in found["b0"])


def test_a_column_by_itself_is_a_witness_as_a_line_is():
    """A heading set from top to bottom high on the page, and captions near its foot: on a page that is off
    they are the two that are well apart, as two lines would be. By its top and its bottom the column would
    be two of a kind that no caption is, and the page would stay as it is: the block nobody read with it."""
    true = {"h0": [0.86, 0.1, 0.9, 0.4], "b2": [0.1, 0.7, 0.5, 0.73], "b3": [0.1, 0.76, 0.5, 0.79], "b4": [0.1, 0.82, 0.5, 0.85],
            "u0": [0.1, 0.3, 0.6, 0.5]}
    text = {"h0": TIERS[0], "u0": "読めなかった手書きの説明", **{f"b{k}": HEADS[k] for k in (2, 3, 4)}}
    blocks = [{"id": i, "type": "body", "ja": text[i], "zh": "译文", "bbox": [bb[0], round(bb[1] / 0.9, 4), bb[2], round(bb[3] / 0.9, 4)]}
              for i, bb in true.items()]
    for mark in ({}, {"v": 1}):                 # read with the rest of the page, or by maglens.vertical
        read = [{"text": text[i], "conf": 1.0, "bbox": true[i], **(mark if i == "h0" else {})} for i in true if i != "u0"]
        data = {"blocks": copy.deepcopy(blocks)}
        st = boxfix.apply(data, read)
        assert st["anchors"] == 4 and st["y"]["applied"] and abs(st["y"]["a"] - 0.9) < 0.005
        now = {b["id"]: b["bbox"] for b in data["blocks"]}
        assert abs(now["u0"][1] - 0.3) < 0.006 and abs(now["u0"][3] - 0.5) < 0.006
    assert all(f["v"] for f in boxfix.match(blocks, read)["h0"])


def test_columns_side_by_side_do_not_say_the_page_is_squeezed():
    """Boxes a little taller than their columns at both ends fit a page that is squeezed towards its middle,
    exactly: the top and the bottom of columns that stand side by side are not two witnesses. (The tops of
    two tiers are: test_a_page_of_vertical_text_that_is_off_is_put_back.)"""
    true = [[0.2 + 0.25 * i, 0.3, 0.3 + 0.25 * i, 0.66] for i in range(3)]
    blocks = [{"id": f"t{i}", "type": "body", "ja": t, "zh": "译文", "bbox": [bb[0], bb[1] - 0.02, bb[2], bb[3] + 0.04]}
              for i, (t, bb) in enumerate(zip(TIERS, true))]
    # ... not even when it would bring another block's line into its box: half of a caption that is too low
    blocks.append({"id": "c0", "type": "caption", "ja": HEADS[0] + HEADS[1], "zh": "译文", "bbox": [0.1, 0.85, 0.5, 0.88]})
    blocks.append({"id": "h0", "type": "title", "ja": "大きな見出し", "zh": "译文", "bbox": [0.1, 0.03, 0.9, 0.08]})
    data = {"blocks": blocks}
    read = [ln for t, bb in zip(TIERS, true) for ln in _columns(t, bb[2], bb[1], bb[3])]
    read.append({"text": HEADS[0], "conf": 1.0, "bbox": [0.1, 0.795, 0.5, 0.805]})
    st = boxfix.apply(data, read)
    assert st["anchors"] == 6 and not st["y"]["applied"]
    now = {b["id"]: b["bbox"] for b in data["blocks"]}
    assert now["h0"] == [0.1, 0.03, 0.9, 0.08]          # nothing was read of the title: it stays where it is
    assert all(abs(now[f"t{i}"][1] - 0.3) < 0.006 and abs(now[f"t{i}"][3] - 0.66) < 0.006 for i in range(3))


def test_the_last_letters_of_a_vertical_paragraph_stay_in_the_box():
    """A paragraph set from top to bottom ends in a column of a letter or two more often than not: too short
    to be read. maglens.vertical says where it stands, and it stays in the box as a short last line does."""
    text = TIERS[0] + TIERS[1] + TIERS[2]
    cols = _columns(text[:-2], 0.8, 0.3, 0.66, n=4)                     # all but its last two letters
    last = cols[-1]["bbox"]
    end = {"text": "", "conf": 0.0, "v": 1, "n": 2, "bbox": [round(last[0] - 0.02, 4), 0.3, round(last[2] - 0.02, 4), 0.34]}
    blk = {"id": "t0", "type": "body", "ja": text, "zh": "译文", "bbox": [0.6, 0.29, 0.81, 0.67]}       # wide, to the left

    def box(lines_):
        data = {"blocks": [copy.deepcopy(blk)]}
        boxfix.apply(data, lines_)
        return data["blocks"][0]["bbox"]
    assert box(cols) == [round(last[0] - 0.004, 4), 0.297, 0.804, 0.663]                 # drawn in to what was read
    assert box(cols + [end]) == [round(end["bbox"][0] - 0.004, 4), 0.297, 0.804, 0.663]  # ... and to what was seen
    # not a column that does not stand beside its own (the end of the paragraph before, in a box that is
    # too wide), and not one with more letters than there are left of its text
    apart = {**end, "bbox": [0.61, 0.3, 0.622, 0.34]}
    long = {**end, "n": 14, "bbox": [end["bbox"][0], 0.3, end["bbox"][2], 0.6]}
    assert box(cols + [apart]) == box(cols + [long]) == box(cols)


def test_one_short_line_away_from_the_box_moves_nothing():
    words, rows = _four_lines()
    blk = {"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.1, 0.56, 0.4, 0.62]}
    data = {"blocks": [copy.deepcopy(blk)]}
    boxfix.apply(data, [{**rows[0], "text": words[:5], "bbox": [0.1, 0.5, 0.25, 0.51]}])
    assert data["blocks"][0]["bbox"] == blk["bbox"]
    # nor do the block's words in places far apart, when there is no telling which of them the block is (more
    # of it far from its box than by it, here and there on the page): no one box of that size holds them
    data = {"blocks": [copy.deepcopy(blk)]}
    boxfix.apply(data, [rows[0], {**rows[1], "bbox": [0.1, 0.9, 0.4, 0.91]}, {**rows[2], "bbox": [0.1, 0.2, 0.4, 0.21]}])
    assert data["blocks"][0]["bbox"] == blk["bbox"]


PARA = ["下北沢の小さな映画館では毎週", "金曜の夜に古い日本映画を上映", "していて学生や近所の人たちが", "仕事帰りにふらりと立ち寄って",
        "一本だけ観て帰っていくという", "そんな場所が街に残っているの", "は奇跡のようなことだと館主は", "笑いながら話してくれたのです"]
AGAIN = "古い日本映画を上映していて学生や近所"      # a sentence of it: the end of its second line, the beginning of its third


def _paragraph(box, n=5, x=0.1, y=0.2):
    """A paragraph of the first `n` lines of PARA, set from (x, y), and the box the model gave it.
    -> (the block, its lines as they are read)"""
    rows = [{"text": t, "conf": 1.0, "bbox": [x, round(y + 0.024 * i, 3), x + 0.4, round(y + 0.018 + 0.024 * i, 3)]}
            for i, t in enumerate(PARA[:n])]
    return {"id": "b0", "type": "body", "ja": "".join(PARA[:n]), "zh": "译文", "bbox": box}, rows


def test_the_same_words_in_two_places_do_not_keep_a_box_from_its_lines():
    """A sentence of a paragraph is printed a second time (under a picture, in big letters across the page) and
    has no block of its own. A long line that reads like one block only is that block's wherever it lies, so
    the block's lines lie too far apart to be one block the size of its box, and there would be no moving the
    box to them. The block is where most of its text is: the other lines are nobody's."""
    def fixed(block, rows):
        return boxfix.fix_boxes([copy.deepcopy(block)], rows)[0].get("b0", block["bbox"])
    again = lambda bb: {"text": AGAIN, "conf": 1.0, "bbox": bb}                 # noqa: E731
    block, rows = _paragraph([0.1, 0.128, 0.5, 0.246])                          # the box, three lines too high
    assert fixed(block, rows) == [0.096, 0.197, 0.504, 0.317]
    far = again([0.55, 0.8, 0.95, 0.818])
    found = boxfix.match([block], rows + [far])["b0"]
    assert [(f["sure"], f["far"]) for f in found] == [(True, False)] * 5 + [(True, True)]
    assert fixed(block, rows + [far]) == [0.096, 0.197, 0.504, 0.317]
    # ... though one of its lines was not read (the box takes in those that were: it may grow, not shrink),
    # and whatever else of it is printed down there: lines that are not surely the block's (the same words,
    # twice) are no more where it is than the one that is
    assert fixed(block, rows[:2] + rows[3:] + [far]) == [0.1, 0.128, 0.5, 0.317]
    more = [{"text": "人たちが仕事帰りにふらりと", "conf": 1.0, "bbox": [0.55, y, 0.95, y + 0.018]} for y in (0.86, 0.9)]
    found = boxfix.match([block], rows[:2] + rows[3:] + [far] + more)["b0"]
    assert [(f["sure"], f["far"]) for f in found] == [(True, False)] * 4 + [(True, True)] + [(False, True)] * 2
    assert fixed(block, rows[:2] + rows[3:] + [far] + more) == [0.1, 0.128, 0.5, 0.317]
    # as much of it by the box as far away: it is where its box is
    words, four = _four_lines()
    low = {"id": "b0", "type": "body", "ja": words, "zh": "译文", "bbox": [0.1, 0.56, 0.4, 0.62]}
    assert fixed(low, four[:1]) == [0.1, 0.497, 0.4, 0.62]
    assert fixed(low, [four[0], {**four[1], "bbox": [0.1, 0.9, 0.4, 0.91]}]) == [0.1, 0.497, 0.4, 0.62]

    # The other way round: the paragraph is far from its box, and the sentence is there again by the box.
    block, rows = _paragraph([0.1, 0.128, 0.5, 0.246], y=0.6)
    assert fixed(block, rows) == [0.096, 0.597, 0.504, 0.717]
    assert fixed(block, rows + [again([0.55, 0.3, 0.95, 0.318])]) == [0.096, 0.597, 0.504, 0.717]
    # Not when the lines far from the box are all over the page: that is no place for a block to be. The box
    # still grows to the line that reaches out of it.
    block, rows = _paragraph([0.1, 0.18, 0.5, 0.21], n=8)
    assert fixed(block, rows[:1]) == [0.1, 0.18, 0.5, 0.221]
    spots = [(0.55, 0.45), (0.05, 0.6), (0.55, 0.75), (0.05, 0.4), (0.55, 0.9), (0.05, 0.85), (0.55, 0.6)]
    about = [{**r, "bbox": [x, y, x + 0.4, y + 0.018]} for r, (x, y) in zip(rows[1:], spots)]
    assert boxfix._cover(about, block) >= 0.8 and all(f["far"] for f in boxfix.match([block], about)["b0"])
    assert fixed(block, rows[:1] + about) == [0.1, 0.18, 0.5, 0.221]
    # Less of it than would be enough to go by, but more than there is by the box, and no taller than the
    # box by much: the box is moved there, as it would be without the lines by the box.
    block, rows = _paragraph([0.1, 0.2, 0.5, 0.23], n=8)
    assert fixed(block, rows[:2]) == [0.1, 0.197, 0.5, 0.245]
    there = lambda some, x1=0.95: [{**r, "bbox": [0.55, r["bbox"][1] + 0.5, x1, r["bbox"][3] + 0.5]} for r in some]     # noqa: E731
    assert boxfix._cover(rows[:2], block) < boxfix._cover(there(rows[2:5]), block) < 0.8
    assert fixed(block, there(rows[2:5])) == fixed(block, rows[:2] + there(rows[2:5])) == [0.546, 0.745, 0.954, 0.817]
    # ... and far taller than it is (though not much bigger, set in a narrower column): no telling, and the
    # lines by the box are still its own
    tall = there(rows[2:6], x1=0.85)
    assert boxfix._cover(tall, block) < 0.8 and not boxfix._far_bigger(boxfix._union(tall), 0.4, 0.03)
    assert fixed(block, rows[:2] + tall) == [0.1, 0.197, 0.5, 0.245]
    # Enough of it to go by, far taller than the box and not much bigger: found there, as 3. finds it.
    block, rows = _paragraph([0.1, 0.128, 0.5, 0.183], y=0.6)
    assert fixed(block, rows) == fixed(block, rows + [again([0.55, 0.22, 0.95, 0.238])]) == [0.096, 0.597, 0.504, 0.717]

    # Only lines that are surely the block's say that it is in two places. A paragraph in two columns side
    # by side, its box given at the right, tall and narrow: found by both columns. A line that reads like it
    # and is on the page twice, high up at the left, is given to it and says nothing.
    block = {"id": "b0", "type": "body", "ja": "".join(PARA), "zh": "译文", "bbox": [0.6, 0.2, 0.95, 0.8]}
    rows = [{"text": t, "conf": 1.0, "bbox": [0.1 + 0.5 * (i // 4), 0.7 + 0.024 * (i % 4), 0.42 + 0.5 * (i // 4), 0.718 + 0.024 * (i % 4)]}
            for i, t in enumerate(PARA)]
    assert fixed(block, rows) == [0.096, 0.697, 0.924, 0.793]
    twice = [{"text": AGAIN[:15], "conf": 1.0, "bbox": [0.05, y, 0.45, y + 0.018]} for y in (0.05, 0.08)]
    found = boxfix.match([block], rows + twice)["b0"]
    assert [f["sure"] for f in found] == [True] * 8 + [False] * 2
    assert fixed(block, rows + twice) == [0.096, 0.697, 0.924, 0.793]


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
    (tmp_path / "pages" / "x").mkdir(parents=True)      # (where numpy is, the page is looked at for vertical text:
    Image.new("L", (600, 800), 255).save(tmp_path / "pages" / "x" / f"0000_{boxfix.OCR_WIDTH}.webp")    # it has none)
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
