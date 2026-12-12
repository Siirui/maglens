import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_client import FIXTURES, FakeClient  # noqa: E402
from make_sample import build_pdf, page1, page2, page3  # noqa: E402

from maglens import extract, render  # noqa: E402
from maglens.config import load_config  # noqa: E402


@pytest.fixture(scope="module")
def pdf(tmp_path_factory):
    p = tmp_path_factory.mktemp("mags") / "SAMPLE 2026年1月号.pdf"
    build_pdf([page1(), page2(), page3()], p, [True, True, False])
    return p


@pytest.fixture
def engine(tmp_path):
    cfg = load_config(data_dir=tmp_path)
    e = extract.Engine.__new__(extract.Engine)
    e.cfg, e.client = cfg, FakeClient()
    return e


def mag(pdf):
    return {"id": "x", "path": str(pdf), "title": "SAMPLE", "pages": 3, "series": "sample"}


def test_vertical_spans_are_merged(pdf):
    spans = render.text_spans(pdf, 1)
    assert any(s["vertical"] and s["text"].startswith("創業四十年") for s in spans)


def test_text_layer_detection(pdf):
    assert extract.text_layer_usable(render.text_spans(pdf, 0))
    assert not extract.text_layer_usable(render.text_spans(pdf, 2))
    assert not extract.text_layer_usable([{"text": ""}])


def test_full_coverage_needs_no_supplement(pdf, engine):
    data, _ = engine.process_page(mag(pdf), 1, [], None)
    assert data["meta"]["passes"] == ["main"]
    assert data["meta"]["coverage"] >= 0.95


def test_missing_sidebar_triggers_supplement(pdf, engine):
    main = copy.deepcopy(FIXTURES["main_2"])
    sidebar = [b for b in main["blocks"] if b["type"] == "sidebar"]
    main["blocks"] = [b for b in main["blocks"] if b["type"] != "sidebar"]
    engine.client.overrides = {"main_2": main, "supplement_2": {"blocks": sidebar, "new_terms": []}}
    data, _ = engine.process_page(mag(pdf), 1, [], None)
    assert data["meta"]["passes"] == ["main", "supplement"]
    assert any(b["supplement"] and b["type"] == "sidebar" for b in data["blocks"])
    prompt = engine.client.calls[1]["messages"][0]["content"][-1]["text"]
    assert "定休日：水曜" in prompt  # the uncovered text-layer line was sent back to the model
    assert data["meta"]["coverage"] >= 0.95


def test_scanned_page_gets_tiled_audit(pdf, engine):
    data, _ = engine.process_page(mag(pdf), 2, [], None)
    assert data["meta"]["passes"] == ["main", "audit"]
    assert sum(c["type"] == "image" for c in engine.client.calls[1]["messages"][0]["content"]) == 5


def test_request_shape(pdf, engine):
    engine.process_page(mag(pdf), 0, [{"ja": "高円寺", "zh": "高圆寺"}], "prev")
    kw = engine.client.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert "高円寺 → 高圆寺" in kw["messages"][0]["content"][-1]["text"]


def test_cny_and_bbox_postprocess():
    assert extract.add_cny("950日元（含税）", 0.047) == "950日元（含税，约45元人民币）"
    assert extract.add_cny("招牌意面（950日元）。", 0.047) == "招牌意面（950日元，约45元人民币）。"
    assert extract.add_cny("600日元（不含税）／950日元", 0.047) == "600日元（不含税，约28元人民币）／950日元（约45元人民币）"
    assert extract.add_cny("28,000日元", 0.047).endswith("（约1,316元人民币）")
    for s in ("950日元（含税）", "招牌意面（950日元）。", "600日元（不含税）／950日元", "衬衫 28,000日元、腰带 950日元"):
        once = extract.add_cny(s, 0.047)
        assert extract.add_cny(once, 0.047) == once     # a text that has it already (paragraphs joined later)
    assert extract._clamp_bbox([10, 20, 5, 120]) == [0.05, 0.2, 0.1, 1.0]


def test_region_bbox_mapped_to_page(pdf, engine):
    engine.client.overrides = {"main_0": {"blocks": [{"type": "caption", "bbox": [0, 0, 0.5, 0.5],
                                                     "ja": "x", "zh": "y", "note": ""}], "new_terms": []}}
    # region prompt has no "第 N /" marker -> FakeClient answers with main_0
    blocks, _, _ = engine.process_region(mag(pdf), 0, [0.2, 0.4, 0.6, 0.8], [], None)
    assert [round(v, 3) for v in blocks[0]["bbox"]] == [0.2, 0.4, 0.4, 0.6]


# -- job scheduling: mock / manual modes ---------------------------------------
def _jobs(tmp_path, pdf, engine_cls, **cfg_kw):
    from maglens.jobs import Jobs
    from maglens.store import Store
    cfg = load_config(data_dir=tmp_path, **cfg_kw)
    store = Store(cfg.db_path)
    store.upsert_magazine({**mag(pdf), "aspect": 0.7, "mtime": 0})
    return Jobs(cfg, store, engine_cls(cfg)), store


def test_mock_results_are_redone_by_real_engine(tmp_path, pdf):
    jobs, store = _jobs(tmp_path, pdf, extract.MockEngine)
    jobs.ensure("x", 0)
    jobs.pool.shutdown(wait=True)
    assert store.page("x", 0)["model"] == "mock"
    assert jobs.ensure("x", 0) == "done"          # mock engine keeps its own result

    real = extract.Engine.__new__(extract.Engine)
    real.cfg, real.client = jobs.cfg, FakeClient()
    from maglens.jobs import Jobs
    jobs2 = Jobs(jobs.cfg, store, real)
    assert jobs2.ensure("x", 0) == "queued"      # placeholder is not treated as done
    jobs2.pool.shutdown(wait=True)


def test_manual_mode_waits_and_never_processes(tmp_path, pdf):
    jobs, store = _jobs(tmp_path, pdf, extract.ManualEngine, manual=True)
    assert jobs.ensure("x", 1) == "waiting"
    jobs.prefetch("x", 1)
    jobs.pool.shutdown(wait=True)
    assert store.page_statuses("x") == {1: "waiting"}
    store.save_page("x", 1, {"blocks": []}, 0.0, "manual", "v1")
    assert jobs.ensure("x", 1) == "done"


# -- claude -p background runner -------------------------------------------------
def test_issue_order():
    from maglens.library import issue_key
    titles = ["POPEYE Special ", "popeye2026.01", "2026年 06月号", "POPEYE 2026.08 ", "popeye2026.11"]
    assert sorted(titles, key=issue_key, reverse=True) == [
        "popeye2026.11", "POPEYE 2026.08 ", "2026年 06月号", "popeye2026.01", "POPEYE Special "]
    brutus = ["BRUTUS 特別編集", "BRUTUS No.1045", "BRUTUS No.1061", "BRUTUS No.1050"]
    assert sorted(brutus, key=issue_key, reverse=True) == [
        "BRUTUS No.1061", "BRUTUS No.1050", "BRUTUS No.1045", "BRUTUS 特別編集"]


def _runner(tmp_path, pdf):
    from maglens.cli_runner import Runner
    from maglens.store import Store
    cfg = load_config(data_dir=tmp_path)
    store = Store(cfg.db_path)
    store.upsert_magazine({**mag(pdf), "aspect": 0.7, "mtime": 0})
    fake = str(Path(__file__).resolve().parent / "fake_claude.py")
    return Runner(cfg, store, "haiku", 2, fake), store


def test_runner_translates_all_pages(tmp_path, pdf, capsys):
    r, store = _runner(tmp_path, pdf)
    store.save_page("x", 0, {"blocks": []}, 0.0, "manual", "v1")        # already done: skipped
    r.run([store.magazine("x")])
    assert store.page_statuses("x") == {0: "done", 1: "done", 2: "done"}
    p = store.page("x", 2)
    assert p["data"]["meta"]["passes"] == ["cli"] and p["model"] == "claude-haiku-5-5"
    assert "约45元人民币" in p["data"]["blocks"][0]["zh"]
    assert store.page("x", 1)["data"]["meta"]["coverage"] is not None   # page with text layer
    assert {"ja": "テスト", "zh": "测试", "kind": "other", "locked": 0} in store.glossary("sample")
    out = capsys.readouterr().out
    assert "MAG_DONE" in out and "done=3/3" in out and "ALL_DONE" in out
    status = json.loads((tmp_path / "runner.json").read_text())
    assert status["state"] == "done" and status["run_done"] == 2        # pages: the tags are not one
    # a finished issue gets its theme line and tags for the shelf right away (maglens.tags)
    assert store.issue_tags()["x"]["theme"] == "古着大发现" and "TAGS      " in out


@pytest.mark.parametrize("mode", ["limit", "limit_unflagged", "limit_then_notice"])
def test_runner_pauses_on_limit(tmp_path, pdf, monkeypatch, mode):
    from maglens import cli_runner
    r, store = _runner(tmp_path, pdf)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(cli_runner.LimitError):
        r.do_page(store.magazine("x"), 0)


@pytest.mark.parametrize("mode", ["auth", "auth_plain", "auth_after_warning", "bare_string", "error_object"])
def test_runner_pauses_on_expired_login(tmp_path, pdf, monkeypatch, mode):
    """An expired login is waited out like a limit instead of failing every page of every issue."""
    from maglens import cli_runner
    r, store = _runner(tmp_path, pdf)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(cli_runner.LoginError):
        r.do_page(store.magazine("x"), 0)


@pytest.mark.parametrize("mode", ["prose", "cut_off"])
def test_page_text_is_never_a_login_error(tmp_path, pdf, monkeypatch, mode):
    """A reply in words that quotes the page, or half a result that does, fails that page; it must not
    pause the whole run."""
    from maglens import cli_runner
    r, store = _runner(tmp_path, pdf)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(cli_runner.PageError) as e:
        r.do_page(store.magazine("x"), 0)
    assert not isinstance(e.value, cli_runner.LimitError)


def test_result_with_a_line_separator_in_it(tmp_path, pdf, monkeypatch):
    r, store = _runner(tmp_path, pdf)
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "u2028")
    r.do_page(store.magazine("x"), 0)
    assert store.page_statuses("x")[0] == "done"


def test_which_failures_pause():
    from maglens.cli_runner import LimitError, LoginError, PageError, failure
    assert type(failure("anything", 401)) is LoginError and type(failure("anything", 429)) is LimitError
    assert type(failure("Failed to authenticate: OAuth session expired and could not be refreshed")) is LoginError
    assert type(failure("Claude AI usage limit reached")) is LimitError
    for text, status in [("API Error: Output blocked by content filtering policy", 400),
                         ("claude -p timed out after 10 min", None), ("no structured output", None),
                         ("会员登录：https://example.jp/login", None)]:
        assert type(failure(text, status)) is PageError
    # the model's own words about a page are never a login error, whatever they quote
    assert type(failure("这一页写着 Not logged in，请先登录", own=False)) is PageError
    assert type(failure("anything", 401, own=False)) is LoginError      # a status code still is
    assert "\n" not in str(failure("first line\nsecond line"))            # one line in the log
    # the notice is found wherever a warning before it happens to end, and after a long one
    for pad in (0, 280, 290, 300, 310, 2000):
        assert type(failure("w" * pad + " Not logged in · Please run /login")) is LoginError, pad


def test_login_pause_is_reported_and_cleared(tmp_path, pdf, capsys):
    """While the login is expired the run is paused and says why; once it is back the page is done and
    the pause is gone from runner.json."""
    from maglens import cli_runner
    r, store = _runner(tmp_path, pdf)
    r.limit_pause = 0
    status = lambda: json.loads((tmp_path / "runner.json").read_text())   # noqa: E731
    written, write = [], r.write_status

    def record(**kw):
        write(**kw)
        written.append(status())
    r.write_status = record
    calls = []

    def expired_twice(mag, n):
        calls.append(n)
        if len(calls) <= 2:
            raise cli_runner.LoginError("Failed to authenticate: OAuth session expired")
        store.save_page(mag["id"], n, {"blocks": []}, 0.0, "haiku", "v1")
    r.do_page = expired_twice
    errors = []
    r.page_worker(store.magazine("x"), 0, errors)
    paused = [w for w in written if w["state"] == "paused"]
    assert len(paused) == 2 and all(w["pause_reason"] == "login" and w["resume_at"] for w in paused)
    after = status()
    assert after["state"] == "running" and after["resume_at"] is None and after["pause_reason"] is None
    assert store.page_statuses("x")[0] == "done" and errors == []
    assert "log in to Claude Code again" in capsys.readouterr().out
    # the admin's progress bar reads the same field and value
    app_js = (Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")
    assert 'r.pause_reason === "login"' in app_js


def test_pause_reason_during_a_pause(tmp_path, pdf, capsys, monkeypatch):
    """Calls already in flight when a pause begins: one that succeeds does not end the pause, a limit
    does not hide that the login expired, and an expired login takes over from a limit."""
    from maglens import cli_runner
    r, store = _runner(tmp_path, pdf)
    status = lambda: json.loads((tmp_path / "runner.json").read_text())   # noqa: E731
    mag, errors = store.magazine("x"), []
    monkeypatch.setattr(cli_runner.time, "sleep", lambda s: None)
    def step(exc, during=None):
        """One call. `during`: the pause another worker began while this one was in flight."""
        def do_page(m, n):
            r.stop = True               # one attempt, then the worker leaves at the stop check
            if during:
                r.pause_until, r.pause_reason = cli_runner.time.time() + 900, during
                r.write_status(state="paused", pause_reason=during)
            if exc:
                raise exc
        r.do_page, r.stop, r.pause_until, r.pause_reason = do_page, False, 0.0, None
        r.page_worker(mag, 0, errors)
        return status()
    assert step(cli_runner.LoginError("Failed to authenticate"))["pause_reason"] == "login"
    assert step(cli_runner.LimitError("overloaded"), during="login")["pause_reason"] == "login"
    s = step(None, during="login")
    assert s["state"] == "paused" and s["pause_reason"] == "login"
    assert step(cli_runner.LimitError("You've hit your 5-hour limit"))["pause_reason"] == "limit"
    s = step(cli_runner.LoginError("Failed to authenticate"), during="limit")
    assert s["pause_reason"] == "login" and "Failed to authenticate" in s["last_error"]
    assert capsys.readouterr().out.count("PAUSED") == 3

    def killed(m, n):                   # what call_claude raises when the run is stopped mid-call
        r.stop = True
        raise cli_runner.PageError("stopped")
    r.do_page, r.stop, r.pause_until = killed, False, 0.0
    r.page_worker(mag, 1, errors)
    assert errors == [] and store.page_statuses("x").get(1) != "error"

    # The pause has run out. A call that never came back says nothing about the login; one that came back
    # with a result (the page's own failure) ends the pause.
    def broken(answered):
        def do_page(m, n):
            e = cli_runner.PageError("no structured output" if answered else "claude -p timed out")
            e.answered = answered
            raise e
        return do_page
    for answered, page in ((False, 1), (True, 2)):
        r.do_page, r.stop, r.pause_until, r.pause_reason = broken(answered), False, 0.0, "login"
        r.write_status(state="paused", pause_reason="login")
        r.page_worker(mag, page, errors)
        s = status()
        assert (s["state"], s["pause_reason"]) == (("running", None) if answered else ("paused", "login"))
    assert errors == [1, 2]


def test_runner_waits_out_a_long_limit(tmp_path, pdf):
    """Plan limits don't use up a page's attempts: however many it takes, the page is done in the end."""
    from maglens import cli_runner
    r, store = _runner(tmp_path, pdf)
    r.limit_pause = 0
    calls = []

    def flaky(mag, n):
        calls.append(n)
        if len(calls) <= 6:
            raise cli_runner.LimitError("You've hit your 5-hour limit")
    r.do_page = flaky
    errors = []
    r.page_worker(store.magazine("x"), 0, errors)
    assert len(calls) == 7 and errors == []

    def broken(mag, n):
        raise RuntimeError("bad json")
    r.do_page = broken
    cli_runner.time.sleep, real = (lambda s: None), cli_runner.time.sleep
    try:
        r.page_worker(store.magazine("x"), 1, errors)
    finally:
        cli_runner.time.sleep = real
    assert errors == [1] and store.page_statuses("x")[1] == "error"   # real failures: still three tries

def test_guess_series():
    from maglens.library import guess_series
    assert guess_series("popeye2026.11") == "popeye"
    assert guess_series("POPEYE 2026.08 ") == "popeye"
    assert guess_series("BRUTUS No.1061") == "brutus"
    assert guess_series("BRUTUS 特別編集") == "brutus"
    assert guess_series("2nd 2026.11") == guess_series("2nd 2026.01") == "2nd"
    assert guess_series("2nd2027.01") == "2nd"
    assert guess_series("&Premium 2027.01") == guess_series("&Premium2027.01") == "&premium"
    assert "&premium" in load_config().shelf_about


def _agy_runner(tmp_path, pdf):
    from maglens.cli_runner import Runner
    from maglens.store import Store
    cfg = load_config(data_dir=tmp_path)
    store = Store(cfg.db_path)
    store.upsert_magazine({**mag(pdf), "aspect": 0.7, "mtime": 0})
    fake = str(Path(__file__).resolve().parent / "fake_agy.py")
    return Runner(cfg, store, "gemini-4-hydrogen-medium", 2, fake, cli="agy"), store


def test_agy_runner_translates_unescapes_and_cleans_conversations(tmp_path, pdf, monkeypatch):
    clean_log = tmp_path / "cleaned.txt"
    monkeypatch.setenv("FAKE_AGY_CLEAN_LOG", str(clean_log))
    r, store = _agy_runner(tmp_path, pdf)
    store.save_page("x", 0, {"blocks": []}, 0.0, "manual", "v1")
    r.run([store.magazine("x")])
    assert store.page_statuses("x") == {0: "done", 1: "done", 2: "done"}
    p = store.page("x", 2)
    assert p["model"] == "gemini-4-hydrogen-medium"
    assert p["data"]["meta"]["engine"] == "agy"
    assert p["data"]["meta"]["usage"][0]["in"] == 16000  # cache_read_tokens not double-counted
    assert p["data"]["page_summary"] == "测试\n页"
    assert p["data"]["blocks"][0]["ja"] == "テスト\n改行"
    assert "约45元人民币" in p["data"]["blocks"][0]["zh"]
    assert "\n第二行" in p["data"]["blocks"][0]["zh"] and "\\n" not in p["data"]["blocks"][0]["zh"]
    assert store.issue_tags()["x"]["theme"] == "居家厨房指南"
    # 2 translated pages + 1 tags call = 3 cleaned conversations
    assert len(clean_log.read_text(encoding="utf-8").splitlines()) == 3
    status = json.loads((tmp_path / "runner.json").read_text())
    assert status["cli"] == "agy" and status["model"] == "gemini-4-hydrogen-medium"


def test_agy_runner_errors_and_spinner_prefix(tmp_path, pdf, monkeypatch):
    from maglens import cli_runner
    clean_log = tmp_path / "cleaned.txt"
    monkeypatch.setenv("FAKE_AGY_CLEAN_LOG", str(clean_log))
    r, store = _agy_runner(tmp_path, pdf)
    m = store.magazine("x")

    monkeypatch.setenv("FAKE_AGY_MODE", "spinner")
    r.do_page(m, 0)
    assert store.page_statuses("x")[0] == "done"

    monkeypatch.setenv("FAKE_AGY_MODE", "quota")
    with pytest.raises(cli_runner.LimitError):
        r.do_page(m, 1)

    monkeypatch.setenv("FAKE_AGY_MODE", "auth")
    with pytest.raises(cli_runner.LoginError):
        r.do_page(m, 1)

    monkeypatch.setenv("FAKE_AGY_MODE", "prose")
    with pytest.raises(cli_runner.PageError) as e:
        r.do_page(m, 1)
    assert not isinstance(e.value, cli_runner.LimitError) and e.value.answered is True

    monkeypatch.setenv("FAKE_AGY_MODE", "empty_so")
    with pytest.raises(cli_runner.PageError) as e:
        r.do_page(m, 1)
    assert not isinstance(e.value, cli_runner.LimitError) and e.value.answered is True

    monkeypatch.setenv("FAKE_AGY_MODE", "error_no_status")
    with pytest.raises(cli_runner.LimitError):
        r.do_page(m, 1)

    monkeypatch.setenv("FAKE_AGY_MODE", "cut_off")
    with pytest.raises(cli_runner.PageError) as e:
        r.do_page(m, 1)
    assert not isinstance(e.value, cli_runner.LimitError)

    monkeypatch.setenv("FAKE_AGY_MODE", "plain_err")
    with pytest.raises(cli_runner.LimitError):
        r.do_page(m, 1)

    # Every JSON call with a conversation_id (spinner, quota, auth, prose, empty_so) cleaned up its conversation
    assert len(clean_log.read_text(encoding="utf-8").splitlines()) == 5


def test_agy_edge_cases_and_failure_gating(tmp_path, pdf):
    from maglens import cli_runner
    from maglens.cli_runner import LimitError, LoginError, PageError, Runner, failure, page_prompt
    from maglens.store import Store

    # Model prose quoting prices/numbers/words must never pause the whole run
    for prose in ("商品价格 4290日元", "电话 03-3429-0001", "quota exceeded", "overloaded"):
        assert type(failure(prose, own=False)) is PageError
    assert type(failure("HTTP 429", status=429, own=False)) is LimitError
    # Bare 429 inside a larger number is not HTTP 429, while standalone 429 after long warning is
    assert type(failure("pid 42900 crashed")) is PageError
    assert type(failure("w" * 400 + " error 429 too many requests")) is LimitError
    assert type(failure("out of quota for gemini")) is LimitError
    assert type(failure("please run 'agy login'")) is LoginError
    assert not cli_runner.CONV_ID_PAT.match("-flag-injection")
    assert cli_runner.CONV_ID_PAT.match("conv-1234-abcd")

    m = mag(pdf)
    assert "Read 工具" in page_prompt(m, 0, [], None, None, "claude")
    assert "read_file 工具" in page_prompt(m, 0, [], None, None, "agy")

    cfg = load_config(data_dir=tmp_path)
    with pytest.raises(ValueError):
        Runner(cfg, Store(cfg.db_path), "m", 1, "agy", cli="invalid")


def test_agy_runner_reflow(tmp_path, pdf, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_MODE", "cut")
    r, store = _agy_runner(tmp_path, pdf)
    r.do_page(store.magazine("x"), 0)
    p = store.page("x", 0)
    assert p["data"]["meta"].get("reflow") is not None
    assert "\n" in p["data"]["blocks"][0]["zh"] and "\\n" not in p["data"]["blocks"][0]["zh"]
