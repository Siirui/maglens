"""Paragraphs cut where the text runs on into the next column are put back together (maglens.reflow)."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_sample import build_pdf, page1, page2, page3  # noqa: E402

from maglens import boxfix, publish, reflow  # noqa: E402
from maglens.config import load_config  # noqa: E402
from maglens.store import Store  # noqa: E402

A = "先日、高校時代の友人が岐阜からやってきた。駅の近くの「春の湯」へ行って、湯船"
B = "のなかで懐かしい話をした。それから気安い酒場でのんだ。"
C = "当日、改札を出ると強面の男が立っていた。"


def blk(i, ja, kind="body", box=None, zh="译文"):
    return {"id": f"b{i}", "type": kind, "bbox": box or [0.1, 0.1 + 0.2 * i, 0.9, 0.28 + 0.2 * i], "ja": ja, "zh": zh,
            "note": "", "supplement": False}


def page(*blocks):
    return {"page_kind": "article", "page_summary": "", "blocks": list(blocks), "new_terms": [],
            "meta": {"passes": ["cli"]}}


def test_sentences_are_the_text():
    text = "「いやはや」と言う。　手をあててみると、すべすべ！？\n当日は雨。おわり"
    assert "".join(reflow.pieces(text)) == text
    assert reflow.pieces(text) == ["「いやはや」と言う。　", "手をあててみると、すべすべ！？\n", "当日は雨。", "おわり"]
    assert reflow.pieces("") == []


def test_what_may_be_one_text_in_pieces():
    tiers = [blk(0, A), blk(1, B), blk(2, C)]
    assert reflow.chains(tiers) == [[0, 1]]         # the first stops short; the second ends its sentence
    assert reflow.chains([blk(0, A), blk(1, "小見出し", "heading"), blk(2, B)]) == [[0, 2]]     # a heading set in
    assert reflow.chains([blk(0, A), blk(1, B, "caption")]) == []       # one kind does not run on into another
    # no full stop anywhere is how captions, prices and addresses are written: nothing was cut
    assert reflow.chains([blk(0, "シンプルなデザインで合わせやすい一着。6490円"), blk(1, "カラーはネイビーとベージュの二色。")]) == []
    assert reflow.chains([blk(0, "東京都渋谷区神宮前1-2-3 12:00～19:00 月曜定休 03-0000-0000"), blk(1, "のれんが目印")]) == []
    # a word in katakana broken in two, a particle with nothing after it, a comma
    assert reflow.chains([blk(0, "古着を仕入れていたという。同時に、アメリカならではのヴィンテ"), blk(1, "ージを入手する機会も増えた。")]) == [[0, 1]]
    assert reflow.chains([blk(0, "フランスのシャツのさりげなさとは違う。それに対して、英国のものはこれ見よがしな"), blk(1, "デザインが多く見られます。")]) == [[0, 1]]
    assert reflow.chains([blk(0, "歳を重ねる万作先生の舞台をずっと観続けています。七十代、八十代、"), blk(1, "九十代と変わっていく。")]) == [[0, 1]]
    # a polite ending is an ending, full stop or not (a memo set without one, and a scrap of another text
    # after it); what hangs on to it is still its sentence
    memo = "還暦の彼ですら業界では貴重。未来の服飾界のために、段ボールに眠る名刺を整理しながらこの記録を続けます"
    assert reflow.chains([blk(0, memo), blk(1, "している。")]) == []
    assert reflow.chains([blk(0, memo), blk(1, "が、それはまた別の話。")]) == [[0, 1]]
    assert reflow.chains([blk(0, memo[:-2] + "ていません"), blk(1, "でした。あの頃は。")]) == [[0, 1]]
    assert reflow.chains([blk(0, memo[:-2] + "ていました"), blk(1, "ら、連絡が来た。")]) == [[0, 1]]
    assert reflow.chains([blk(0, memo), blk(1, "し今日は休みだ。")]) == [[0, 1]]
    assert reflow.chains([blk(0, memo[:-4] + "目を覚ます"), blk(1, "ために走った。")]) == [[0, 1]]        # not polite: a verb
    assert reflow.chains([blk(0, memo), blk(1, "そんな日々のこと。")]) == []
    # a block the admin drew by hand is left as it is
    assert reflow.chains([{**blk(0, A), "id": "r1"}, blk(1, B)]) == []
    mid = "のなかで懐かしい話をした。それから気安い酒場へ行って、まずは熱燗"
    assert reflow.chains([blk(0, A), blk(1, mid), blk(2, "をのんだ。")]) == [[0, 1, 2]]      # three tiers


def answer(*ranges):
    return {"paragraphs": [{"from": a, "to": b, "zh": f"第{a}到{b}句的译文，够长的一段。"} for a, b in ranges]}


def test_cut_paragraphs_are_joined():
    head = blk(1, "小見出し", "heading")
    blocks = [blk(0, A), head, blk(2, B), blk(3, C)]
    found = reflow.chains(blocks)
    assert found == [[0, 2]] and [s for _, s in reflow.numbered(blocks, found)] == [
        "先日、高校時代の友人が岐阜からやってきた。", "駅の近くの「春の湯」へ行って、湯船", "のなかで懐かしい話をした。", "それから気安い酒場でのんだ。"]
    out = reflow.rebuild(blocks, found, answer((1, 1), (2, 3), (4, 4)))
    assert [b["id"] for b in out] == ["b0", "b0.1", "b1", "b2", "b3"]
    assert out[0]["ja"] == "先日、高校時代の友人が岐阜からやってきた。"
    assert out[1]["ja"] == "駅の近くの「春の湯」へ行って、湯船のなかで懐かしい話をした。"      # whole again
    assert out[1]["bbox"] == blocks[0]["bbox"] and out[1]["type"] == "body"       # where it starts
    assert out[3]["ja"] == "それから気安い酒場でのんだ。" and out[3]["bbox"] == blocks[2]["bbox"]
    assert out[2] is head and out[4] is blocks[3]                                   # the rest as it was, in place
    assert "".join(b["ja"] for b in out if b["type"] == "body") == A + B + C         # not a letter changed
    assert out[1]["zh"] == "第2到3句的译文，够长的一段。"


def test_a_note_goes_with_the_paragraph_its_block_starts_in():
    blocks = [dict(blk(0, A), note="岐阜在日本中部。"), dict(blk(1, B), note="春之汤是一家老澡堂。"), dict(blk(2, C), note="不相干。")]
    found = reflow.chains(blocks)
    out = reflow.rebuild(blocks, found, answer((1, 4)))                 # one paragraph: both notes
    assert [(b["id"], b["note"]) for b in out] == [("b0", "岐阜在日本中部。 春之汤是一家老澡堂。"), ("b2", "不相干。")]
    out = reflow.rebuild(blocks, found, answer((1, 1), (2, 3), (4, 4)))
    assert [(b["id"], b["note"]) for b in out[:3]] == [("b0", "岐阜在日本中部。"), ("b0.1", "春之汤是一家老澡堂。"), ("b1", "")]


def test_line_breaks_in_the_text_stay():
    blocks = [blk(0, "先日、高校時代の友人が岐阜からやってきた。\n駅の近くの「春の湯」へ行って、湯船"), blk(1, B)]
    found = reflow.chains(blocks)
    assert [s for _, s in reflow.numbered(blocks, found)][0] == "先日、高校時代の友人が岐阜からやってきた。\n"
    out = reflow.rebuild(blocks, found, answer((1, 4)))
    assert out[0]["ja"] == "先日、高校時代の友人が岐阜からやってきた。\n駅の近くの「春の湯」へ行って、湯船" + B


def test_an_answer_that_joins_nothing_changes_nothing():
    blocks = [blk(0, A), blk(1, B)]
    found = reflow.chains(blocks)
    assert reflow.rebuild(blocks, found, answer((1, 2), (3, 4))) is None        # the model saw two texts
    assert reflow.rebuild(blocks, found, answer((1, 1), (2, 2), (3, 3), (4, 4))) is None


@pytest.mark.parametrize("bad", [
    answer((1, 2), (4, 4)),                 # a sentence left out
    answer((2, 3), (1, 1), (4, 4)),         # out of order
    answer((1, 3)),                         # not to the end
    answer((1, 3), (4, 5)),                 # more sentences than there are
    {"paragraphs": [{"from": 1, "to": 4, "zh": ""}]},
    {"paragraphs": [{"from": 1, "to": 4, "zh": "好"}]},                          # no translation of all that
    {"paragraphs": [{"from": 1, "to": 4, "zh": "长" * 400}]},
    {"paragraphs": "1-4"}, {}, None, [],
])
def test_an_answer_that_cannot_be_used(bad):
    blocks = [blk(0, A), blk(1, B)]
    assert reflow.rebuild(blocks, reflow.chains(blocks), bad) is None


def test_texts_that_are_not_neighbours_are_never_joined():
    # two chains on one page: captions [0, 1] and body [2, 3]; an answer running one into the other is refused
    blocks = [blk(0, A, "caption"), blk(1, B, "caption"), blk(2, A), blk(3, B)]
    found = reflow.chains(blocks)
    assert found == [[0, 1], [2, 3]]
    assert reflow.rebuild(blocks, found, answer((1, 1), (2, 4), (5, 5), (6, 8))) is not None      # each in its own
    assert reflow.rebuild(blocks, found, answer((1, 1), (2, 6), (7, 8))) is None
    # only the chain that was joined changes
    out = reflow.rebuild(blocks, found, answer((1, 2), (3, 4), (5, 5), (6, 7), (8, 8)))
    assert [b["id"] for b in out] == ["b0", "b1", "b2", "b2.1", "b3"] and out[0] is blocks[0] and out[1] is blocks[1]


def test_apply_and_restore():
    data = page(blk(0, A), blk(1, B), blk(2, C))
    boxfix.apply(data, [])                                  # checked, nothing to move
    data["meta"]["bbox_model"] = {"b1": data["blocks"][1]["bbox"]}
    data["blocks"][1]["bbox"] = [0.1, 0.33, 0.9, 0.5]       # a box maglens.boxfix moved
    before = copy.deepcopy(data)
    assert reflow.todo(data) is not None
    assert reflow.apply(data, answer((1, 1), (2, 3), (4, 4)))
    assert [b["id"] for b in data["blocks"]] == ["b0", "b0.1", "b1", "b2"]
    assert data["blocks"][2]["bbox"] == before["meta"]["bbox_model"]["b1"]      # the model's box again,
    assert "boxfix" not in data["meta"] and "bbox_model" not in data["meta"]    # to be corrected anew
    assert data["meta"]["reflow"] == reflow.VERSION and reflow.todo(data) is None
    assert not reflow.apply(copy.deepcopy(before), answer((1, 2), (3, 4))) and before == before
    assert reflow.restore(data)
    assert [(b["id"], b["ja"], b["zh"]) for b in data["blocks"]] == [(b["id"], b["ja"], b["zh"]) for b in before["blocks"]]
    assert "blocks_cut" not in data["meta"] and "reflow" not in data["meta"]
    assert not reflow.restore(data)


def test_boxes_put_back_on_purpose_stay_put_back():
    data = page(blk(0, A), blk(1, B), blk(2, C))
    data["meta"]["boxfix"] = boxfix.OFF                     # python -m maglens.boxfix --restore
    assert reflow.apply(data, answer((1, 1), (2, 3), (4, 4))) and data["meta"]["boxfix"] == boxfix.OFF
    assert reflow.restore(data) and data["meta"]["boxfix"] == boxfix.OFF


def test_prices_in_a_paragraph_written_anew_carry_the_conversion_like_the_rest():
    price = "この椅子は12,000円で、同じ工房のテーブルは88,000円（税込）。"
    data = page(blk(0, A), blk(1, B + price, zh="前半。椅子12,000日元（约576元人民币），桌子88,000日元（含税，约4,224元人民币）。"),
                blk(2, C, zh="那天 950日元。"))
    ans = {"paragraphs": [{"from": 1, "to": 1, "zh": "前些天，高中时的朋友从岐阜来了。"},
                          {"from": 2, "to": 4, "zh": "去了车站附近的「春之汤」，在浴池里聊了从前的事，然后去小酒馆喝了一杯。"},
                          {"from": 5, "to": 5, "zh": "这把椅子12,000日元，同一家工坊的桌子88,000日元（含税，约4,224元人民币）。"}]}
    assert reflow.apply(data, ans, 0.048)
    zh = {b["id"]: b["zh"] for b in data["blocks"]}
    assert list(zh) == ["b0", "b0.1", "b1", "b2"]
    assert zh["b1"] == "这把椅子12,000日元（约576元人民币），同一家工坊的桌子88,000日元（含税，约4,224元人民币）。"
    assert zh["b2"] == "那天 950日元。"                      # a block that was not written anew is not touched


def test_joined_a_second_time_the_undo_is_still_what_the_model_gave():
    data = page(blk(0, A), blk(1, B), blk(2, C))
    first = copy.deepcopy(data["blocks"])
    assert reflow.apply(data, answer((1, 1), (2, 3), (4, 4)))
    del data["meta"]["reflow"]                              # as when the rules get a new VERSION
    data["blocks"][1]["ja"] += "それから気安い酒場で、"       # (and now see a cut where there was none)
    assert reflow.chains(data["blocks"]) == [[1, 2]] and reflow.apply(data, answer((1, 1), (2, 3)))
    assert [b["id"] for b in data["blocks"]] == ["b0", "b0.1", "b0.1.1", "b2"]
    assert data["meta"]["blocks_cut"] == first and reflow.restore(data) and data["blocks"] == first


def _library(tmp_path):
    cfg = load_config(data_dir=tmp_path)
    store = Store(cfg.db_path)
    pdf = tmp_path / "SAMPLE 2026年1月号.pdf"
    build_pdf([page1(), page2(), page3()], pdf, [True, True, False])
    m = {"id": "x", "path": str(pdf), "title": "SAMPLE", "pages": 3, "series": "sample", "aspect": 0.7, "mtime": 0}
    store.upsert_magazine(m)
    return cfg, store, m


def test_answers_are_put_into_the_pages(tmp_path):
    cfg, store, m = _library(tmp_path)
    cut = page(blk(0, A), blk(1, B))
    for n in range(3):
        store.save_page("x", n, copy.deepcopy(cut), 0.0, "haiku", "v1")
    cache = reflow.cache_of(cfg.data_dir, "x")
    _, found, k = reflow.todo(cut)
    reflow.keep(cache, 0, k, answer((1, 1), (2, 3), (4, 4)))
    reflow.keep(cache, 1, k, answer((1, 2), (3, 4)))            # asked: two texts
    reflow.keep(cache, 2, "another question", answer((1, 1), (2, 3), (4, 4)))     # translated again since
    with cache.open("a") as fh:
        fh.write('{"page": 0, "key": "cut o')                     # an interrupted run
    assert reflow.todo(cut, reflow.answers(cache)[1]) is None     # not asked twice
    assert reflow.todo(cut, reflow.answers(cache)[2]) is not None
    # ... unless what came back cannot be gone by (a sentence left out): that is asked for again
    assert reflow.todo(cut, {"key": k, "answer": answer((1, 1), (2, 3))}) is not None
    assert reflow.usable(cut["blocks"], found, answer((1, 2), (3, 4))) and not reflow.usable(cut["blocks"], found, {})
    said = []
    assert reflow.run(cfg.data_dir, store, [m], say=said.append) == 1 and said == ["SAMPLE：接好了 1 页上被切断的段落"]
    assert [b["id"] for b in store.page("x", 0)["data"]["blocks"]] == ["b0", "b0.1", "b1"]
    assert store.page("x", 1)["data"] == cut and store.page("x", 2)["data"] == cut
    assert reflow.run(cfg.data_dir, store, [m]) == 0             # once
    # what readers get: neither the copy kept to undo it, nor the marks
    out = tmp_path / "dist"
    out.mkdir()
    publish.build_db(store, [m], out / "maglens.sqlite3")
    meta = Store(out / "maglens.sqlite3").page("x", 0)["data"]["meta"]
    assert "blocks_cut" not in meta and "reflow" not in meta
    assert reflow.restore_all(store, [m], {1, 2}) == 0           # only the pages named (none of them joined)
    assert store.page("x", 0)["data"]["meta"]["reflow"] == reflow.VERSION
    assert reflow.restore_all(store, [m], {0}) == 1
    back = store.page("x", 0)["data"]
    assert back["blocks"] == cut["blocks"] and back["meta"]["reflow"] == reflow.OFF
    assert reflow.run(cfg.data_dir, store, [m]) == 0             # put back on purpose: left alone
    assert reflow.unasked(cfg.data_dir, store, [m]) == (1, 0)    # page 2: its answer is to another question
    # an answer that cannot be gone by is asked for once more, then the page is let be (and said to be)
    bad = answer((1, 1), (2, 3))
    reflow.keep(cache, 2, k, bad)
    assert reflow.answers(cache)[2]["tries"] == 1 and reflow.unasked(cfg.data_dir, store, [m]) == (1, 0)
    with cache.open("a") as fh:
        fh.write('{"page": 2, "key": "cut o')                     # (a line cut off: the next starts on its own)
    reflow.keep(cache, 2, k, bad)
    assert reflow.answers(cache)[2]["tries"] == 2 and reflow.unasked(cfg.data_dir, store, [m]) == (0, 1)
    assert reflow.todo(store.page("x", 2)["data"], reflow.answers(cache)[2]) is None


def test_one_page_is_put_back_by_the_number_readers_see(tmp_path, monkeypatch, capsys):
    cfg, store, m = _library(tmp_path)
    cut = page(blk(0, A), blk(1, B))
    _, _, k = reflow.todo(cut)
    for n in range(2):
        store.save_page("x", n, copy.deepcopy(cut), 0.0, "haiku", "v1")
        reflow.keep(reflow.cache_of(cfg.data_dir, "x"), n, k, answer((1, 1), (2, 3), (4, 4)))
    assert reflow.run(cfg.data_dir, store, [m]) == 2
    monkeypatch.setattr(reflow.library, "scan_all", lambda cfg, store: [m, dict(m, id="y", title="OTHER")])
    args = ["--data-dir", str(tmp_path), "--dir", str(tmp_path)]
    for wrong in (["--restore", "--page", "2"],             # a page of which issue?
                  ["--only", "SAMPLE", "--page", "2"]):     # a page is named only to put it back
        with pytest.raises(SystemExit):
            reflow.main(args + wrong)
    assert all(store.page("x", n)["data"]["meta"]["reflow"] == reflow.VERSION for n in range(2))
    capsys.readouterr()
    reflow.main(args + ["--restore", "--only", "sample", "--page", "2"])
    assert "恢复了 1 页" in capsys.readouterr().out
    assert store.page("x", 0)["data"]["meta"]["reflow"] == reflow.VERSION
    back = store.page("x", 1)["data"]
    assert back["blocks"] == cut["blocks"] and back["meta"]["reflow"] == reflow.OFF


def test_a_page_translated_meanwhile_is_not_overwritten(tmp_path):
    cfg, store, m = _library(tmp_path)
    cut = page(blk(0, A), blk(1, B))
    store.save_page("x", 0, copy.deepcopy(cut), 0.0, "haiku", "v1")
    _, _, k = reflow.todo(cut)
    reflow.keep(reflow.cache_of(cfg.data_dir, "x"), 0, k, answer((1, 1), (2, 3), (4, 4)))
    real = store.set_page_data

    def late(mag_id, n, data, updated, marks=(None, None)):  # the page is saved again just before the write
        store.save_page("x", 0, copy.deepcopy(cut), 0.0, "haiku", "v1")
        return real(mag_id, n, data, updated, marks)
    store.set_page_data = late
    assert reflow.run(cfg.data_dir, store, [m]) == 0
    assert store.page("x", 0)["data"] == cut
    # ... and the other way round: boxes being corrected (an export in its box step) while the paragraphs
    # of the page are joined do not put the cut ones back
    store.set_page_data = real
    stale = store.all_pages("x")[0]
    assert reflow.run(cfg.data_dir, store, [m]) == 1
    boxfix.apply(stale["data"], [])
    assert not store.set_page_data("x", 0, stale["data"], stale["updated"], Store.marks(cut))
    assert [b["id"] for b in store.page("x", 0)["data"]["blocks"]] == ["b0", "b0.1", "b1"]


def _runner(tmp_path):
    from maglens.cli_runner import Runner
    cfg, store, m = _library(tmp_path)
    return Runner(cfg, store, "haiku", 2, str(Path(__file__).resolve().parent / "fake_claude.py")), store, cfg


def test_a_new_page_is_joined_as_it_is_translated(tmp_path, monkeypatch):
    r, store, cfg = _runner(tmp_path)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cut")
    r.do_page(store.magazine("x"), 0)
    p = store.page("x", 0)
    assert [(b["id"], b["zh"]) for b in p["data"]["blocks"]] == [("b0", "接好的一整段，从头到尾读得通。")]
    assert p["data"]["blocks"][0]["ja"].endswith("湯船のなかで懐かしい話をした。")
    # (not a pass over the page: readers are shown how many of those there were)
    assert p["data"]["meta"]["passes"] == ["cli"] and p["data"]["meta"]["reflow"] == reflow.VERSION
    assert p["cost"] == pytest.approx(0.0091)
    assert len(p["data"]["meta"]["blocks_cut"]) == 2
    assert not list((tmp_path / "cli_work").iterdir())


@pytest.mark.parametrize("how", ["fail", "apart"])
def test_a_page_stands_without_the_second_look(tmp_path, monkeypatch, capsys, how):
    r, store, cfg = _runner(tmp_path)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cut")
    monkeypatch.setenv("FAKE_CLAUDE_REFLOW", how)
    r.do_page(store.magazine("x"), 0)
    p = store.page("x", 0)
    assert [b["id"] for b in p["data"]["blocks"]] == ["b0", "b1"] and p["data"]["meta"]["passes"] == ["cli"]
    assert ("REFLOW_LATER SAMPLE p1: " in capsys.readouterr().out) == (how == "fail")      # said, not swallowed
    # an answer is kept, and not asked for again; no answer is asked for again
    assert (reflow.todo(p["data"], reflow.answers(reflow.cache_of(cfg.data_dir, "x")).get(0)) is None) == (how == "apart")


def test_finished_pages_are_asked_about_and_left_alone(tmp_path, monkeypatch, capsys):
    r, store, cfg = _runner(tmp_path)
    cut = page(blk(0, A), blk(1, B))
    store.save_page("x", 0, copy.deepcopy(cut), 0.5, "haiku", "v1")
    store.save_page("x", 1, page(blk(0, C)), 0.5, "haiku", "v1")        # nothing cut: not asked about
    store.set_status("x", 2, "error", "no translation")
    r.rejoin_all([store.magazine("x")])
    out = capsys.readouterr().out
    assert "REFLOW_START SAMPLE | todo=1" in out and "asked=1/1 errors=0" in out and "ALL_DONE  asked=1" in out
    assert store.page("x", 0)["data"] == cut and store.page("x", 0)["cost"] == 0.5        # the page is not touched
    assert store.page_statuses("x") == {0: "done", 1: "done", 2: "error"}
    assert json.loads((tmp_path / "reflow.json").read_text())["state"] == "done" and not (tmp_path / "runner.json").exists()
    had = reflow.answers(reflow.cache_of(cfg.data_dir, "x"))
    assert list(had) == [0] and had[0]["answer"]["paragraphs"][0]["to"] == 4
    r.rejoin_all([store.magazine("x")])                                 # asked already
    assert "REFLOW_START" not in capsys.readouterr().out
    assert reflow.run(cfg.data_dir, store, [store.magazine("x")]) == 1
    assert [b["zh"] for b in store.page("x", 0)["data"]["blocks"]] == ["接好的一整段，从头到尾读得通。"]


def test_a_call_that_fails_does_not_spoil_a_finished_page(tmp_path, monkeypatch, capsys):
    r, store, cfg = _runner(tmp_path)
    monkeypatch.setenv("FAKE_CLAUDE_REFLOW", "fail")
    monkeypatch.setattr("time.sleep", lambda s: None)
    store.save_page("x", 0, page(blk(0, A), blk(1, B)), 0.0, "haiku", "v1")
    r.rejoin_all([store.magazine("x")])
    out = capsys.readouterr().out
    assert "asked=0/1 errors=1" in out and "ALL_DONE  asked=0 errors=1" in out
    assert store.page_statuses("x") == {0: "done"} and not reflow.answers(reflow.cache_of(cfg.data_dir, "x"))


def test_a_run_that_was_stopped_says_what_it_asked(tmp_path, capsys):
    r, store, cfg = _runner(tmp_path)
    for n in range(3):
        store.save_page("x", n, page(blk(0, A), blk(1, B)), 0.0, "haiku", "v1")
    real = r.ask_page

    def one(mag, n, had=None):          # Ctrl-C while the first page is being asked about
        real(mag, n, had)
        r.stop = True
    r.ask_page = one
    r.concurrency = 1
    r.rejoin_all([store.magazine("x")])
    out = capsys.readouterr().out
    assert "asked=1/3 errors=0" in out and "ALL_DONE  asked=1 errors=0" in out
    status = json.loads((tmp_path / "reflow.json").read_text())
    assert status["state"] == "stopped" and status["remaining_pages"] == 2
