"""Each issue's theme line and tags for the shelf (maglens.tags): asked offline, kept, exported, served."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi.testclient import TestClient  # noqa: E402
from make_sample import build_pdf, page1  # noqa: E402

from maglens import extract, publish, tags  # noqa: E402
from maglens.auth import Auth  # noqa: E402
from maglens.config import load_config  # noqa: E402
from maglens.server import create_app  # noqa: E402
from maglens.store import Store  # noqa: E402

FAKE = str(Path(__file__).resolve().parent / "fake_claude.py")


def done_page(summary="POPEYE 2026年11月号封面，特辑主题为古着「我们的古着大发现。」", heads=("古着店地图", "牛仔裤的故事")):
    return {"page_kind": "cover", "page_summary": summary, "new_terms": [], "meta": {},
            "blocks": [{"id": f"b{i}", "type": "title", "bbox": [0, 0, 1, 1], "ja": "テ", "zh": h, "note": ""}
                       for i, h in enumerate(heads)]}


def library(tmp_path, n_pages=2, finished=True):
    cfg = load_config(data_dir=tmp_path)
    store = Store(cfg.db_path)
    for mid in ("a", "b"):
        (tmp_path / f"{mid}.pdf").write_bytes(b"%PDF")         # store.magazines() lists issues whose file is there
        store.upsert_magazine({"id": mid, "path": str(tmp_path / f"{mid}.pdf"), "title": f"POPEYE 2026.1{mid == 'b' and 2 or 1}", "pages": n_pages,
                               "series": "popeye", "aspect": 0.7, "mtime": 0})
        for n in range(n_pages if finished or mid == "a" else 1):
            store.save_page(mid, n, done_page(), 0.0, "haiku", "v1")
    return cfg, store


def test_checks():
    assert tags.check({"theme": " 「古着大发现」。", "tags": ["古着", "美式休闲"]}) == ("古着大发现", ["古着", "美式休闲"])
    assert tags.check({"theme": "HOT” Style 夏日穿搭", "tags": ["女装"]}) == ("HOT Style 夏日穿搭", ["女装"])   # half a pair
    for bad in ({"theme": "", "tags": ["古着"]}, {"theme": "x" * (tags.THEME_MAX + 1), "tags": ["古着"]},
                {"theme": "古着", "tags": []}, {"theme": "古着", "tags": ["古着", "古着"]},
                {"theme": "古着", "tags": ["古着", "牛仔", "鞋靴", "配饰", "工装"]},
                {"theme": "古着", "tags": ["没有的标签"]}, {"theme": 1, "tags": ["古着"]}, "x", None):
        assert tags.check(bad) is None, bad
    assert len(tags.TAGS) == len(set(tags.TAGS)) and set(tags.GUIDE) == set(tags.TAGS)   # every tag explained


def test_what_the_model_is_shown(tmp_path):
    cfg, store = library(tmp_path)
    m = store.magazine("a")
    mat = tags.material(store, m)
    assert mat["covers"][0].startswith("POPEYE 2026年11月号封面") and mat["heads"] == ["古着店地图", "牛仔裤的故事"]
    text = tags.ask_text(m, mat)
    assert "古着店地图" in text and all(t in text for t in tags.TAGS)


def test_cli_runner_asks_finished_issues_once(tmp_path, monkeypatch):
    """Only finished issues, each once; a hand-set one never; a wrong answer is asked again, then left."""
    from maglens.cli_runner import Runner
    cfg, store = library(tmp_path, finished=False)          # b is not finished yet
    monkeypatch.setenv("FAKE_CLAUDE_TAGS", "ok")
    r = Runner(cfg, store, "haiku", 2, FAKE)
    r.tag_all(store.magazines())
    assert store.issue_tags() == {"a": {"theme": "古着大发现", "tags": ["古着", "美式休闲"], "source": "model",
                                        "version": tags.VERSION}}
    assert tags.todo(store, store.magazines()) == []         # a: done; b: not finished
    store.set_issue_tags("a", "手写的主题", ["书"], "hand", 0)  # by hand, even from an old version: kept
    store.save_page("b", 1, done_page(), 0.0, "haiku", "v1")
    r = Runner(cfg, store, "haiku", 2, FAKE)
    r.tag_all(store.magazines())
    have = store.issue_tags()
    assert have["a"]["theme"] == "手写的主题" and have["b"]["source"] == "model"
    store._q("UPDATE issue_tags SET version=0 WHERE mag_id='b'", commit=True)   # asked under an older list
    assert [m["id"] for m in tags.todo(store, store.magazines())] == ["b"]

    monkeypatch.setenv("FAKE_CLAUDE_TAGS", "bad")
    store.clear_issue_tags("b")
    r = Runner(cfg, store, "haiku", 1, FAKE)
    monkeypatch.setattr("maglens.cli_runner.time.sleep", lambda s: None)
    r.tag_all(store.magazines())
    assert "b" not in store.issue_tags()                    # three wrong answers: nothing kept


def test_set_by_hand_and_list(tmp_path, capsys):
    cfg, store = library(tmp_path)
    tags.main(["--data-dir", str(tmp_path), "--set", "a", "--theme", "伦敦特集", "--tags", "巴黎伦敦，街拍"])
    assert store.issue_tags()["a"] == {"theme": "伦敦特集", "tags": ["街拍", "巴黎伦敦"], "source": "hand", "version": tags.VERSION}
    for bad in (["--set", "a", "--theme", "x", "--tags", "没有"], ["--set", "nope", "--theme", "x", "--tags", "书"]):
        with pytest.raises(SystemExit):
            tags.main(["--data-dir", str(tmp_path)] + bad)
    tags.main(["--data-dir", str(tmp_path)])
    assert "伦敦特集 · 街拍、巴黎伦敦（手动）" in capsys.readouterr().out
    tags.main(["--data-dir", str(tmp_path), "--clear", "a"])
    assert "a" not in store.issue_tags()


def test_published_and_served(tmp_path):
    """The deploy package carries the theme and tags; the shelf gets them on each card it may open, with the
    topic list and each magazine's one-line introduction. Readers get nothing else (no source, no version)."""
    lib = tmp_path / "lib"
    lib.mkdir()
    for name in ("POPEYE 2026年1月号", "BRUTUS 2026年1月号"):
        build_pdf([page1()], lib / f"{name}.pdf", [True])
    data = tmp_path / "data"
    cfg = load_config(library_dir=lib, data_dir=data, manual=True)
    cfg.shelf_about = {"popeye": "东京城市男孩的穿搭和生活", "lightning": "不在这个书架上"}
    a = Auth(data / "auth.json")
    a.set_user("amy", "pw-amy-123", "reader"), a.set_user("one", "pw-one-123", "reader")
    app = create_app(cfg, extract.ManualEngine(cfg))
    store = app.state.store
    by = {m["title"]: m["id"] for m in store.magazines()}
    for mid in by.values():
        store.save_page(mid, 0, done_page(), 0.0, "x", "v1")
    store.set_issue_tags(by["POPEYE 2026年1月号"], "古着大发现", ["古着"], "model", tags.VERSION)
    a.set_mags("one", [by["BRUTUS 2026年1月号"]])

    c = TestClient(app)
    assert c.post("/api/login", json={"name": "amy", "password": "pw-amy-123"}).status_code == 200
    lib_ = c.get("/api/library").json()
    cards = {m["title"]: m for m in lib_["magazines"]}
    assert (cards["POPEYE 2026年1月号"]["theme"], cards["POPEYE 2026年1月号"]["tags"]) == ("古着大发现", ["古着"])
    assert "theme" not in cards["BRUTUS 2026年1月号"] and "source" not in json.dumps(lib_)
    assert lib_["topics"] == [list(g) for g in [(n, ts) for n, ts in tags.GROUPS]]
    assert lib_["about"] == {"popeye": "东京城市男孩的穿搭和生活"}            # only magazines on this shelf
    one = TestClient(app)
    one.post("/api/login", json={"name": "one", "password": "pw-one-123"})
    assert [m["title"] for m in one.get("/api/library").json()["magazines"] if "theme" in m] == []   # not its issue
    assert TestClient(app).get("/api/library").status_code == 401

    out = tmp_path / "dist.sqlite3"
    mags = [m for m in store.magazines()]
    publish.build_db(store, mags, out)
    rows = sqlite3.connect(out).execute("SELECT mag_id, theme, tags FROM issue_tags").fetchall()
    assert rows == [(by["POPEYE 2026年1月号"], "古着大发现", '["古着"]')]


def test_shelf_about_config(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[shelf.about]\nPOPEYE = " 城市男孩 "\n"men\'s fudge" = "男生穿搭"\nempty = ""\n', encoding="utf-8")
    assert load_config(p, data_dir=tmp_path).shelf_about == {"popeye": "城市男孩", "men's fudge": "男生穿搭"}
    p.write_text('[shelf.about]\npopeye = 3\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(p, data_dir=tmp_path)
