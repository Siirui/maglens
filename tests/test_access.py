"""Accounts, reader/admin separation and the publish (no-PDF) deployment path."""
import hashlib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi.testclient import TestClient  # noqa: E402
from make_sample import build_pdf, page1, page2, page3  # noqa: E402

from maglens import extract, guard, publish  # noqa: E402
from maglens.auth import Auth, hash_password, verify_password  # noqa: E402
from maglens.config import ROOT, load_config  # noqa: E402
from maglens.server import create_app  # noqa: E402


@pytest.fixture(scope="module")
def libdir(tmp_path_factory):
    d = tmp_path_factory.mktemp("lib")
    build_pdf([page1(), page2(), page3()], d / "SAMPLE 2026年1月号.pdf", [True, True, False])
    build_pdf([page1(), page2()], d / "SAMPLE 2026年2月号.pdf", [True, True])
    return d


def make_app(libdir, data, users=None, translate=("1月",)):
    cfg = load_config(library_dir=libdir, data_dir=data, manual=True)
    if users:
        a = Auth(data / "auth.json")
        for name, role in users:
            a.set_user(name, "pw-" + name, role)
    app = create_app(cfg, extract.ManualEngine(cfg))
    store = app.state.store
    for m in store.magazines():                       # finish only the issues named in `translate`
        if any(t in m["title"] for t in translate):
            for n in range(m["pages"]):
                store.save_page(m["id"], n, {"page_kind": "article", "page_summary": "s", "blocks": [
                    {"id": "b0", "type": "body", "bbox": [0, 0, 1, 1], "ja": "テ", "zh": "测", "note": ""}],
                    "meta": {"passes": ["cli"], "usage": [{"cost": 0.01}]}, "new_terms": []},
                    0.0123, "claude-haiku-5-5", "v1")
    return app, store


def ids(store):
    ms = {m["title"]: m["id"] for m in store.magazines()}
    return ms["SAMPLE 2026年1月号"], ms["SAMPLE 2026年2月号"]


def login(c, name):
    r = c.post("/api/login", json={"name": name, "password": "pw-" + name})
    assert r.status_code == 200, r.text
    c.headers["x-maglens"] = "admin"   # what admin.js sends with every call (account changes need it)


SH = {"x-maglens": "setup"}  # the login page's set-your-password form sends this; a cross-site form can't


def add_account(app, admin, name, password, **body):
    """The admin makes an account and gets a one-time link (never a password); its owner sets the password."""
    r = admin.post("/api/users", json={"name": name, **body})
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    assert link["name"] == name
    s = TestClient(app).post("/api/setup", headers=SH, json={"token": link["token"], "password": password})
    assert s.status_code == 200, s.text
    return r


def test_password_and_token(tmp_path):
    h = hash_password("hunter22")
    assert verify_password("hunter22", h) and not verify_password("hunter23", h)
    a = Auth(tmp_path / "auth.json")
    a.set_user("amy", "hunter22", "reader")
    assert a.check_login("amy", "hunter22") == {"name": "amy", "role": "reader"}
    assert a.check_login("amy", "nope") is None and a.check_login("bob", "hunter22") is None
    tok = a.make_token({"name": "amy"})
    assert a.read_token(tok) == {"name": "amy", "role": "reader"}
    body, sig = tok.rsplit(".", 1)
    assert a.read_token(body + "." + sig[:-2] + "xx") is None          # tampered signature
    assert a.read_token(a.make_token({"name": "amy"}, days=-1)) is None  # expired
    a.remove_user("amy")
    assert a.read_token(tok) is None                                    # deleted account
    assert json.loads((tmp_path / "auth.json").read_text())["users"] == []


def test_no_accounts_means_local_admin(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path)
    c = TestClient(app)
    lib = c.get("/api/library").json()
    assert lib["user"]["role"] == "admin" and lib["auth"] is False and "total_cost" in lib
    a, _ = ids(store)
    assert c.get(f"/api/mag/{a}/export.md").status_code == 200


def test_login_required(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    c = TestClient(app)
    assert c.get("/api/library").status_code == 401
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login.html"
    assert c.get("/login.html").status_code == 200
    a, _ = ids(store)
    assert c.get(f"/api/mag/{a}/page/0.png").status_code == 401        # images are private too
    assert c.post("/api/login", json={"name": "amy", "password": "wrong"}).status_code == 401
    assert "noindex" in c.get("/login.html").headers["x-robots-tag"]


def test_only_the_introduction_is_indexable(libdir, tmp_path):
    """/about.html (and its images, robots.txt, sitemap.xml): public and indexable. Everything else noindex;
    a crawler opening "/" is sent to the introduction without a guest session."""
    import re as _re
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    Auth(tmp_path / "auth.json").set_guest(True)
    anon, amy, boss = TestClient(app), TestClient(app), TestClient(app)
    login(amy, "amy"), login(boss, "boss")
    for c in (anon, amy, boss):
        for path in ("/about.html", "/about/one-tap.webp", "/about/og.jpg", "/sitemap.xml", "/robots.txt"):
            r = c.get(path, follow_redirects=False)
            assert r.status_code == 200 and "x-robots-tag" not in r.headers, path
            assert "content-security-policy" in r.headers
    page = anon.get("/about.html").text
    assert "<title>MagLens 读日杂 · 日本杂志中日对照阅读器</title>" in page and "noindex" not in page
    assert not _re.search(r"<script|\son[a-z]+=", page)                # nothing inline: the CSP stays as it is
    assert "/api/" not in page and "/page/" not in page                 # no magazine content on the public page
    robots = anon.get("/robots.txt").text
    assert "Disallow: /\n" in robots and "Allow: /about.html" in robots and "Sitemap:" in robots
    assert "about.html" in anon.get("/sitemap.xml").text

    for c in (anon, amy, boss):                                          # everything else stays noindex
        for path in ("/", "/index.html", "/login.html", "/app.js", "/api/me", f"/api/mag/{jan}/page/0"):
            r = c.get(path, follow_redirects=False)
            assert "noindex" in r.headers.get("x-robots-tag", ""), (path, r.status_code)

    for ua in ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
               "Mozilla/5.0 (compatible; Baiduspider/2.0; +http://www.baidu.com/search/spider.html)",
               "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)"):
        bot = TestClient(app)
        r = bot.get("/", headers={"user-agent": ua}, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == "/about.html", ua
        assert "set-cookie" not in r.headers                             # crawlers never become guests
        assert bot.get("/api/library", headers={"user-agent": ua}).status_code == 401
        assert "noindex" in r.headers.get("x-robots-tag", "") and "content-security-policy" in r.headers
    for ua in ("TelegramBot (like TwitterBot)", "Slackbot-LinkExpanding 1.0", "WhatsApp/2.23.20.0"):
        r = TestClient(app).get("/", headers={"user-agent": ua}, follow_redirects=False)
        assert r.status_code == 302 and "set-cookie" not in r.headers, ua   # link previews: the introduction
    import asyncio

    def raw_get(path):  # as sent by curl --path-as-is (httpx would tidy the dots away first)
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            sent.append(msg)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"testserver")], "client": ("testclient", 50000), "server": ("testserver", 80)}
        asyncio.run(app(scope, receive, send))
        start = next(m for m in sent if m["type"] == "http.response.start")
        return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}
    for path in ("/about/../app.js", "/about/../index.html", "/fonts/../app.js", "/about/./../login.js"):
        status, headers = raw_get(path)                                  # dot segments never reach a file
        assert status == 404 and "noindex" in headers.get("x-robots-tag", ""), path
    phone = TestClient(app)                                              # a person whose phone is a "CUBOT"
    r = phone.get("/", headers={"user-agent": "Mozilla/5.0 (Linux; Android 10; CUBOT X30) Chrome/120 Mobile",
                                "sec-fetch-dest": "document", "sec-fetch-mode": "navigate"}, follow_redirects=False)
    assert r.status_code == 200 and "maglens_session" in r.headers.get("set-cookie", "")
    r = amy.get("/", headers={"user-agent": "Googlebot/2.1"}, follow_redirects=False)
    assert r.status_code == 200                                          # signed in: always the app


def test_login_page_assets_and_security_headers(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    anon, reader, admin = TestClient(app), TestClient(app), TestClient(app)
    login(reader, "amy"), login(admin, "boss")
    for c in (anon, reader, admin):                            # what the login page needs loads for everyone
        for path in ("/login.html", "/login.js", "/style.css"):
            assert c.get(path, follow_redirects=False).status_code == 200, path
    assert anon.get("/app.js", follow_redirects=False).status_code == 303    # the reader itself needs a login
    r = anon.get("/login.html")
    assert "script-src 'self'" in r.headers["content-security-policy"] and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff" and "strict-transport-security" not in r.headers  # plain http
    assert "strict-transport-security" in TestClient(app, base_url="https://testserver").get("/login.html").headers


def test_front_end_files_revalidate_after_a_deploy(libdir, tmp_path):
    """No Cache-Control means browsers guess a lifetime and keep an old app.js after a deploy."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    anon, reader, admin = TestClient(app), TestClient(app), TestClient(app)
    login(reader, "amy"), login(admin, "boss")
    for c in (reader, admin):
        for path in ("/", "/index.html", "/app.js", "/style.css"):
            r = c.get(path, follow_redirects=False)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
    for path in ("/login.html", "/login.js"):                  # the login page too, for everyone
        assert anon.get(path).headers["cache-control"] == "no-cache", path
    assert "no-cache" not in reader.get("/api/library").headers.get("cache-control", "")  # api untouched
    # HTML shells inject per-content ?v=<8hex> query strings so Safari / PWA tabs never mix stale JS/CSS
    for path in ("/", "/index.html"):
        r = reader.get(path)
        body = r.text
        m_css = re.search(r'href="(style\.css\?v=[0-9a-f]{8})"', body)
        m_js = re.search(r'src="(app\.js\?v=[0-9a-f]{8})"', body)
        assert m_css and m_js and r.headers.get("etag"), path
        assert reader.get(path, headers={"If-None-Match": r.headers["etag"]}).status_code == 304
        assert reader.get(path, headers={"If-None-Match": "W/" + r.headers["etag"]}).status_code == 304
        assert reader.get("/" + m_css.group(1)).status_code == 200
        assert anon.get("/" + m_css.group(1)).status_code == 200
        assert reader.get("/" + m_js.group(1)).status_code == 200
        assert anon.get("/" + m_js.group(1), follow_redirects=False).status_code == 303
        assert anon.head(path, follow_redirects=False).status_code == 303
        head = reader.head(path)
        assert head.status_code == 200 and head.text == "" and int(head.headers["content-length"]) > 100
    lr = anon.get("/login.html")
    login_body = lr.text
    m_lcss = re.search(r'href="(style\.css\?v=[0-9a-f]{8})"', login_body)
    m_ljs = re.search(r'src="(login\.js\?v=[0-9a-f]{8})"', login_body)
    assert m_lcss and m_ljs and lr.headers.get("etag")
    assert anon.get("/" + m_ljs.group(1)).status_code == 200
    assert anon.get("/login.html", headers={"If-None-Match": lr.headers["etag"]}).status_code == 304
    assert anon.head("/login.html").status_code == 200 and anon.head("/login.html").text == ""


def test_home_screen_files_are_public(libdir, tmp_path):
    """Browsers fetch the manifest and its icons (iOS: apple-touch-icon) without cookies."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    anon = TestClient(app)
    r = anon.get("/manifest.webmanifest", follow_redirects=False)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["scope"] == "/"
    icons = {i["src"]: i for i in m["icons"]}
    assert {i["sizes"] for i in icons.values()} >= {"192x192", "512x512"}
    assert any(i["purpose"] == "maskable" for i in icons.values())
    for path in [*icons, "/apple-touch-icon.png"]:
        r = anon.get(path, follow_redirects=False)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png", path
    assert anon.get("/app.js", follow_redirects=False).status_code == 303    # the app itself still needs a login
    assert anon.get("/index.html", follow_redirects=False).status_code == 303


def test_no_inline_scripts_under_csp():
    """The CSP forbids inline scripts and inline event handlers, so none may exist in web/."""
    web = Path(__file__).resolve().parent.parent / "web"
    inline_script = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.I)
    handler_attr = re.compile(r"""<[^>]+\son[a-z]+\s*=\s*["']""", re.I)  # e.g. <button onclick="...">
    for f in [*web.glob("*.html"), *web.glob("*.js")]:
        text = f.read_text(encoding="utf-8")
        assert not inline_script.search(text), f"inline <script> in {f.name}"
        assert not handler_attr.search(text), f"inline on...= handler in {f.name}"


def test_reader_vs_admin(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    done, todo = ids(store)
    c = TestClient(app)
    login(c, "amy")
    lib = c.get("/api/library").json()
    assert lib["user"] == {"name": "amy", "role": "reader"}
    assert not {"dir", "total_cost", "model"} & lib.keys()
    by_id = {m["id"]: m for m in lib["magazines"]}
    assert by_id[done]["available"] and "cost" not in by_id[done]
    assert todo not in by_id and lib["more"] == {"sample": {"todo": 1}}  # unfinished: counted, not a card
    page = c.get(f"/api/mag/{done}/page/1").json()
    assert page["status"] == "done" and "cost" not in page
    assert c.get(f"/api/mag/{todo}/page/0").status_code == 404           # unfinished issue: not openable
    assert c.get(f"/api/mag/{todo}/page/0.png").status_code == 404
    assert c.get(f"/api/mag/{done}").json().get("path") is None
    prog = c.get("/api/progress").json()
    assert "runner" not in prog and "cost" not in prog
    assert [m["id"] for m in prog["magazines"]] == [done]               # readers: openable issues only
    for method, url, kw in [("post", f"/api/mag/{done}/page/0/retranslate", {}),
                            ("post", f"/api/mag/{done}/page/0/region", {"json": {"bbox": [0, 0, 1, 1]}}),
                            ("put", "/api/glossary/sample", {"json": {"terms": []}}),
                            ("get", "/api/glossary/sample", {}),
                            ("get", f"/api/mag/{done}/export.md", {}),
                            ("post", "/api/library/rescan", {})]:
        assert getattr(c, method)(url, **kw).status_code == 403, url
    # reading a page as a reader never queues work
    c.get(f"/api/mag/{done}/page/2")
    assert store.page_statuses(todo) == {}

    c2 = TestClient(app)
    login(c2, "boss")
    assert c2.get(f"/api/mag/{done}/export.md").status_code == 200
    assert c2.post(f"/api/mag/{done}/page/0/retranslate").status_code == 200
    assert c2.get(f"/api/mag/{todo}").status_code == 200
    assert c2.post("/api/logout").status_code == 200


def test_the_copy_kept_to_undo_a_rejoin_is_not_served(libdir, tmp_path):
    """maglens.reflow keeps the blocks as they were in the page's meta; nobody's browser needs them."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    done, _ = ids(store)
    data = store.page(done, 1)["data"]
    data["meta"].update(blocks_cut=[dict(data["blocks"][0], zh="切断的半句")], reflow=1)
    store.save_page(done, 1, data, 0.0, "claude-haiku-5-5", "v2")
    for name in ("amy", "boss"):
        c = TestClient(app)
        login(c, name)
        got = c.get(f"/api/mag/{done}/page/1").json()
        if name == "amy":
            assert got["status"] == "done" and "meta" not in got["data"] and "page_kind" not in got["data"]
        else:
            assert got["status"] == "done" and "blocks_cut" not in got["data"]["meta"]
        assert "切断" not in json.dumps(got, ensure_ascii=False)
    assert c.get(f"/api/mag/{done}/page/1?ensure=false").json()["data"]["blocks"] == data["blocks"]
    assert "blocks_cut" in store.page(done, 1)["data"]["meta"]      # still there to undo it
    assert TestClient(app).get(f"/api/mag/{done}/page/1").status_code == 401


def test_a_block_drawn_on_a_page_whose_paragraphs_were_joined(libdir, tmp_path):
    """Joining makes the list of blocks shorter: a new block's id is not the length of the list."""
    class Drawing(extract.ManualEngine):
        def process_region(self, mag, index, bbox, glossary, context):
            return [{"type": "body", "bbox": bbox, "ja": "て", "zh": "手"}], [], extract.Usage()
    cfg = load_config(library_dir=libdir, data_dir=tmp_path, manual=True)
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss", "admin")
    a.set_user("amy", "pw-amy", "reader")
    app = create_app(cfg, Drawing(cfg))
    store = app.state.store
    mid = store.magazines()[0]["id"]
    blk = lambda i, zh="译": {"id": i, "type": "body", "bbox": [0, 0, 1, 1], "ja": "テ", "zh": zh, "note": ""}   # noqa: E731
    store.save_page(mid, 0, {"page_kind": "article", "page_summary": "s", "blocks": [blk("b0"), blk("r2")], "new_terms": [],
                             "meta": {"reflow": 1, "blocks_cut": [blk("b0", "切断的半句"), blk("b1"), blk("r2")]}},
                    0.0, "claude-haiku-5-5", "v2")
    amy, boss = TestClient(app), TestClient(app)
    login(amy, "amy"); login(boss, "boss")
    box = {"json": {"bbox": [0.1, 0.1, 0.5, 0.5]}}
    assert amy.post(f"/api/mag/{mid}/page/0/region", **box).status_code == 403
    assert TestClient(app).post(f"/api/mag/{mid}/page/0/region", **box).status_code == 401
    got = boss.post(f"/api/mag/{mid}/page/0/region", **box).json()
    assert [b["id"] for b in got["data"]["blocks"]] == ["b0", "r2", "r3"]           # not a second "r2"
    assert "blocks_cut" not in got["data"]["meta"] and "切断" not in json.dumps(got, ensure_ascii=False)
    assert len(store.page(mid, 0)["data"]["meta"]["blocks_cut"]) == 3


def test_spreads_of_an_issue(libdir, tmp_path):
    """Which pages are one picture across both (maglens.spreads) comes with the issue, for readers too."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    done, todo = ids(store)
    for name in ("amy", "boss"):
        c = TestClient(app)
        login(c, name)
        assert c.get(f"/api/mag/{done}").json()["spreads"] is None              # not looked at
    store.set_spreads(done, {"v": 1, "binding": "rb", "pairs": [[1, 2]], "trim": [0.05, 0.1]})
    store.set_spreads(todo, {"v": 1, "binding": "rb", "pairs": [[0, 1]], "trim": [0, 0]})
    for name in ("amy", "boss"):
        c = TestClient(app)
        login(c, name)
        assert c.get(f"/api/mag/{done}").json()["spreads"] == {"binding": "rb", "pairs": [[1, 2]], "trim": [0.05, 0.1]}
    assert c.get(f"/api/mag/{todo}").json()["spreads"]["pairs"] == [[0, 1]]      # (admin: unfinished issues too)
    login(c, "amy")
    assert c.get(f"/api/mag/{todo}").status_code == 404                         # readers: not openable, as before
    assert TestClient(app).get(f"/api/mag/{done}").status_code == 401


def test_reader_hide_incomplete(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path, users=[("amy", "reader")])
    app.state.jobs.cfg.reader_show_incomplete = False
    c = TestClient(app)
    login(c, "amy")
    assert [m["title"] for m in c.get("/api/library").json()["magazines"]] == ["SAMPLE 2026年1月号"]


@pytest.fixture(scope="module")
def twolib(tmp_path_factory):
    """Two magazines: SAMPLE (Jan, Feb) and OTHER (Mar)."""
    d = tmp_path_factory.mktemp("twolib")
    build_pdf([page1(), page2()], d / "SAMPLE 2026年1月号.pdf", [True, True])
    build_pdf([page1()], d / "SAMPLE 2026年2月号.pdf", [True])
    build_pdf([page2()], d / "OTHER 2026年3月号.pdf", [True])
    return d


def test_trial_sees_newest_issue_of_each_magazine(twolib, tmp_path):
    """The public trial account: newest finished issue per magazine, everything else counted but hidden."""
    app, store = make_app(twolib, tmp_path, users=[("boss", "admin"), ("friend", "reader"), ("t", "reader")],
                          translate=("1月", "2月"))
    t_ = {m["title"]: m["id"] for m in store.magazines()}
    jan, feb, mar = t_["SAMPLE 2026年1月号"], t_["SAMPLE 2026年2月号"], t_["OTHER 2026年3月号"]
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)
    admin, friend, trial, anon = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    for c, n in ((admin, "boss"), (friend, "friend"), (trial, "t")):
        login(c, n)
    cards = lambda c: {m["id"]: m["available"] for m in c.get("/api/library").json()["magazines"]}

    lib = trial.get("/api/library").json()
    assert lib["user"] == {"name": "t", "role": "reader", "trial": True}
    assert cards(trial) == {feb: True, mar: False}                   # OTHER: one "即将上线" placeholder
    assert lib["more"] == {"sample": {"closed": 1}}                  # Jan: counted, not shown
    assert lib["order"] == ["sample", "other"] and "ready" not in lib  # shelf order only, no progress numbers
    assert {m["id"] for m in trial.get("/api/progress").json()["magazines"]} == {feb}
    assert trial.get(f"/api/mag/{feb}/page/0").status_code == 200
    for path in (f"/api/mag/{jan}", f"/api/mag/{jan}/page/0", f"/api/mag/{jan}/page/0.png", f"/api/mag/{mar}"):
        assert trial.get(path).status_code == 404, path              # hidden, not just "forbidden"
    assert friend.get(f"/api/mag/{jan}/page/0").status_code == 200
    assert cards(friend) == {jan: True, feb: True, mar: False} and friend.get("/api/library").json()["more"] == {}
    assert trial.get("/api/reading").json() == {"last": None, "pages": {}}   # shared: no server position

    # a new issue that isn't translated yet doesn't take the old one away; once finished, the trial follows it
    t2 = TestClient(make_app(twolib, tmp_path / "b", users=[("t", "reader")])[0])  # only Jan finished
    Auth(tmp_path / "b" / "auth.json").set_mags("t", None, trial=True)
    login(t2, "t")
    assert cards(t2) == {jan: True, mar: False} and t2.get("/api/library").json()["more"] == {"sample": {"todo": 1}}

    # every translated magazine has a trial issue; an account limited to named issues keeps seeing just those
    app3, _ = make_app(twolib, tmp_path / "c", users=[("t", "reader"), ("one", "reader")], translate=("1月", "2月", "3月"))
    a3 = Auth(tmp_path / "c" / "auth.json")
    a3.set_mags("t", None, trial=True), a3.set_mags("one", [jan])
    t3, one = TestClient(app3), TestClient(app3)
    login(t3, "t"), login(one, "one")
    assert {m["id"]: m["available"] for m in t3.get("/api/library").json()["magazines"]} == {feb: True, mar: True}
    a3.set_mags("t", [feb])
    lib3 = t3.get("/api/library").json()
    assert [m["id"] for m in lib3["magazines"]] == [feb] and lib3["more"] == {}   # named issues: just those
    a3.set_mags("t", None, trial=True)
    app3.state.jobs.cfg.reader_show_incomplete = False               # hides untranslated issues, not closed ones
    assert t3.get("/api/library").json()["more"] == {"sample": {"closed": 1}}
    lib1 = one.get("/api/library").json()                            # an account limited to named issues: as before
    assert [m["id"] for m in lib1["magazines"]] == [jan] and lib1["more"] == {} and lib1["order"] == ["sample"]

    # config [trial]: a magazine can open more of its newest issues (POPEYE: 3), or none (0)
    try:
        app.state.jobs.cfg.trial_series = {"sample": 2}
        assert cards(trial) == {jan: True, feb: True, mar: False}
        assert trial.get(f"/api/mag/{jan}/page/0").status_code == 200
        app.state.jobs.cfg.trial_series = {"sample": 0}
        assert trial.get(f"/api/mag/{feb}/page/0").status_code == 404
    finally:
        app.state.jobs.cfg.trial_series = {}

    # admin sets it from the web; it survives a password reset, not a switch to admin
    scope = lambda r: {u["name"]: (u.get("mags"), u.get("trial", False)) for u in r.json()["users"]}
    assert scope(admin.get("/api/users"))["t"] == (None, True)
    assert trial.post("/api/users/friend/mags", json={"mags": None, "trial": True}).status_code == 403
    assert anon.post("/api/users/friend/mags", json={"mags": None, "trial": True}).status_code == 401
    assert admin.post("/api/users/friend/mags", json={"mags": [jan], "trial": True}).status_code == 400
    assert scope(admin.post("/api/users/friend/mags", json={"trial": True}))["friend"] == (None, True)
    assert cards(friend) == {feb: True, mar: False}                  # applies to the live session
    assert scope(admin.post("/api/users/friend/password"))["friend"] == (None, True)
    assert scope(admin.post("/api/users/friend/mags", json={"mags": [jan]}))["friend"] == ([jan], False)
    assert scope(admin.post("/api/users/friend/mags", json={"mags": None}))["friend"] == (None, False)
    for body in ({}, {"mag": [jan]}, {"trial": False}):              # no scope given: refused, never "everything"
        assert admin.post("/api/users/t/mags", json=body).status_code == 400, body
    assert scope(admin.get("/api/users"))["t"] == (None, True)
    r = admin.post("/api/users", json={"name": "xhs", "trial": True})
    assert r.status_code == 200 and scope(r)["xhs"] == (None, True)
    assert scope(admin.post("/api/users/xhs/role", json={"role": "admin"}))["xhs"] == (None, False)
    assert anon.post("/api/users", json={"name": "z", "trial": True}).status_code == 401


GH = {"x-maglens": "guest"}  # the login page's guest button sends this; a cross-site form can't


def test_guest_mode(twolib, tmp_path, monkeypatch):
    """「先随便看看」: off by default; once the admin turns it on, anyone gets a per-browser trial session."""
    app, store = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader")], translate=("1月", "2月"))
    t_ = {m["title"]: m["id"] for m in store.magazines()}
    jan, feb, mar = t_["SAMPLE 2026年1月号"], t_["SAMPLE 2026年2月号"], t_["OTHER 2026年3月号"]
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")

    assert anon.get("/api/guest").json() == {"enabled": False}       # off unless switched on
    assert anon.post("/api/guest", headers=GH).status_code == 404
    assert anon.post("/api/guest/settings", json={"enabled": True}).status_code == 401
    assert amy.post("/api/guest/settings", json={"enabled": True}).status_code == 403
    r = admin.post("/api/guest/settings", json={"enabled": True})
    assert r.status_code == 200 and r.json()["guest"] is True
    assert json.loads((tmp_path / "auth.json").read_text())["guest"] is True

    g1, g2 = TestClient(app), TestClient(app)
    assert g1.get("/api/guest").json() == {"enabled": True}
    for h in ({}, GH | {"origin": "https://evil.example"}, GH | {"sec-fetch-site": "cross-site"}):  # not our login page
        assert g1.post("/api/guest", headers=h).status_code == 403, h
    u1 = g1.post("/api/guest", headers=GH | {"origin": "http://testserver", "sec-fetch-site": "same-origin"}).json()["user"]
    u2 = g2.post("/api/guest", headers=GH).json()["user"]
    assert u1["name"].startswith("游客·") and u1["name"] != u2["name"]   # one identity per browser
    assert u1 | {"name": ""} == {"name": "", "role": "reader", "trial": True, "guest": True}
    assert g1.get("/api/me").json()["user"] == u1
    assert g1.post("/api/guest", headers=GH).json()["user"] == u1    # coming in again keeps the same guest
    admin.post("/api/guest/settings", json={"enabled": True})       # ticking it again doesn't log guests out
    assert g1.get("/api/me").json()["user"] == u1
    cards = {m["id"]: m["available"] for m in g1.get("/api/library").json()["magazines"]}
    assert cards == {feb: True, mar: False}                          # trial rights
    assert g1.get(f"/api/mag/{feb}/page/0").status_code == 200
    assert g1.get(f"/api/mag/{jan}/page/0").status_code == 404
    for method, url, kw in [("get", "/api/users", {}), ("post", "/api/guest/settings", {"json": {"enabled": False}}),
                            ("post", "/api/library/rescan", {}), ("get", "/api/feedback", {})]:
        assert getattr(g1, method)(url, **kw).status_code == 403, url
    assert g1.get("/api/reading").json() == {"last": None, "pages": {}}   # position stays in the browser
    assert g1.post("/api/feedback", json={"mag_id": feb, "page": 0, "text": "好"}).status_code == 200
    assert admin.get("/api/feedback").json()["feedback"][0]["user"] == u1["name"]
    assert g1.post("/api/login", json={"name": "amy", "password": "pw-amy"}).status_code == 200  # can still log in
    assert g1.get("/api/me").json()["user"]["name"] == "amy"

    assert amy.post("/api/guest", headers=GH).json()["user"]["name"] == "amy"    # a real session is never swapped out
    assert amy.get("/api/me").json()["user"]["name"] == "amy"
    app.state.limiter.rules["guest_new"] = [(3, 3600)]               # new guest sessions per IP are capped
    codes = [TestClient(app).post("/api/guest", headers=GH).status_code for _ in range(3)]
    assert codes == [200, 429, 429]                                   # two were handed out above

    # switching it off ends every guest session at once, and switching it on again doesn't revive them
    assert admin.post("/api/guest/settings", json={"enabled": False}).json()["guest"] is False
    assert g2.get("/api/library").status_code == 401 and g2.get("/api/me").json()["user"] is None
    assert anon.post("/api/guest", headers=GH).status_code == 404
    admin.post("/api/guest/settings", json={"enabled": True})
    assert g2.get("/api/library").status_code == 401

    from maglens import users                                        # no account can pose as a guest
    with pytest.raises(SystemExit):
        users.main(["--data-dir", str(tmp_path), "add", "游客·1a2b3c4d"])
    assert admin.post("/api/users", json={"name": "游客·1a2b3c4d"}).status_code == 400
    users.main(["--data-dir", str(tmp_path), "guest", "off"])        # the CLI switch, for the server
    assert Auth(tmp_path / "auth.json").guest is False and anon.post("/api/guest", headers=GH).status_code == 404
    users.main(["--data-dir", str(tmp_path), "guest", "on"])
    assert anon.get("/api/guest").json() == {"enabled": True}
    raw = json.loads((tmp_path / "auth.json").read_text())               # "guest": true typed in by hand,
    raw.pop("guest_epoch")                                              # without an epoch: stays closed
    (tmp_path / "auth.json").write_text(json.dumps(raw))
    assert anon.get("/api/guest").json() == {"enabled": False} and anon.post("/api/guest", headers=GH).status_code == 404
    assert admin.get("/api/users").json()["guest"] is False          # the 账号 checkbox shows what really applies
    assert admin.post("/api/guest/settings", json={"enabled": "on"}).status_code == 422   # true/false only


def test_every_reader_bucket_has_a_guest_bucket():
    """throttle() adds "<bucket>_guests_ip" for guests: a missing rule would be a 500 for guests only.
    The buckets throttle() is called with are the plain names in guard.RULES (no "_")."""
    base = {b for b in guard.RULES if "_" not in b}
    assert base >= {"img", "thumb", "data", "reading"}
    for b in base:
        assert b + "_guests_ip" in guard.RULES, b


def test_last_account_removed_closes_guest_mode(tmp_path):
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    a.set_guest(True)
    old = a.make_guest_token()
    a.remove_user("boss")
    a.set_user("new", "pw-new-1234", "admin")                       # a fresh first account
    assert not a.guest_open and a.read_token(old) is None


def test_guests_keep_their_place_on_the_server(libdir, tmp_path):
    """A guest is one browser: its place is kept server-side (own file), unlike the shared trial account."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("t", "reader")])
    jan, _ = ids(store)
    Auth(tmp_path / "auth.json").set_guest(True)
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)
    Auth(tmp_path / "auth.json").set_shared("t", True)   # its password is posted publicly
    g1, g2, t = TestClient(app), TestClient(app), TestClient(app)
    for g in (g1, g2):
        assert g.post("/api/guest", headers=GH).status_code == 200
    login(t, "t")
    assert g1.put("/api/reading", json={"mag_id": jan, "page": 2}).status_code == 200
    assert g1.get("/api/reading").json()["last"]["page"] == 2
    assert g2.get("/api/reading").json() == {"last": None, "pages": {}}      # another guest: nothing of g1's
    assert t.put("/api/reading", json={"mag_id": jan, "page": 1}).status_code == 200
    assert t.get("/api/reading").json() == {"last": None, "pages": {}}       # the shared trial: still per browser
    assert len(list((tmp_path / "reading.json.guests").glob("*.json"))) == 1   # one small file per guest
    assert not (tmp_path / "reading.json").exists()


def test_reading_position_per_kind_of_reader(libdir, tmp_path):
    """/api/reading: admin and reader on the server, guests in their own files, the shared trial in the
    browser only, logged out refused."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader"), ("t", "reader")])
    jan, _ = ids(store)
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)
    Auth(tmp_path / "auth.json").set_shared("t", True)   # its password is posted publicly
    Auth(tmp_path / "auth.json").set_guest(True)
    for name, page in (("boss", 1), ("amy", 2)):
        c = TestClient(app)
        login(c, name)
        assert c.put("/api/reading", json={"mag_id": jan, "page": page}).status_code == 200
        assert c.get("/api/reading").json()["last"]["page"] == page
    saved = json.loads((tmp_path / "reading.json").read_text())
    assert set(saved) == {"boss", "amy"}                              # accounts: reading.json, never guests'
    anon = TestClient(app)
    assert anon.get("/api/reading").status_code == 401 and anon.put("/api/reading", json={"mag_id": jan, "page": 0}).status_code == 401


def test_guest_positions_one_file_each_and_swept_by_age(tmp_path):
    import os
    from maglens.reading import GuestReading
    r = GuestReading(tmp_path / "g", sweep_every=0)
    a, b = "游客·0123456789ab", "游客·ba9876543210"
    r.put(a, "m", 3, "2026-11-12T00:00:00+00:00")
    r.put(b, "m", 4, "2026-11-12T00:00:00+00:00")
    assert r.get(a)["m"]["page"] == 3 and r.get(b)["m"]["page"] == 4
    old = r._file(a)
    os.utime(old, (0, 0))                                             # untouched for ages: swept on the next write
    r.put(b, "m", 5, "2026-11-12T00:00:01+00:00")
    assert r.get(a) == {} and r.get(b)["m"]["page"] == 5
    assert r._file("../../etc/passwd").parent == tmp_path / "g"      # never a path from the name
    full = GuestReading(tmp_path / "f", max_files=3)
    for i in range(10):                                               # flooding: new guests stop at the cap
        full.put(f"游客·{i:012x}", "m", 1, "2026-11-12T00:00:02+00:00")
    assert len(list((tmp_path / "f").glob("*.json"))) == 3
    full.put("游客·000000000000", "m", 9, "2026-11-12T00:00:03+00:00")  # ...but those already there still save
    assert full.get("游客·000000000000")["m"]["page"] == 9


def test_guest_mode_opens_the_shelf_directly(libdir, tmp_path):
    """Guest mode on: opening the site is enough (no login page); an account session is never replaced."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    anon = TestClient(app)
    assert anon.get("/", follow_redirects=False).status_code == 303   # off: the login page, as before
    Auth(tmp_path / "auth.json").set_guest(True)

    v = TestClient(app)
    for path, code in (("/api/library", 401), ("/app.js", 303), ("/login.html", 200)):   # only a page load
        r = v.get(path, follow_redirects=False)
        assert r.status_code == code and "set-cookie" not in r.headers, path
    for h in ({"sec-fetch-dest": "iframe", "sec-fetch-mode": "navigate"}, {"sec-fetch-dest": "image", "sec-fetch-mode": "no-cors"}):
        r = v.get("/", headers=h, follow_redirects=False)              # another site framing / embedding us
        assert r.status_code == 303 and "set-cookie" not in r.headers, h
    r = v.get("/", headers={"sec-fetch-dest": "document", "sec-fetch-mode": "navigate", "sec-fetch-site": "cross-site"},
              follow_redirects=False)                                 # e.g. a link from 小红书
    assert r.status_code == 200 and "maglens_session" in r.headers.get("set-cookie", "")
    me = v.get("/api/me").json()["user"]
    assert me["guest"] and me["name"].startswith("游客·")
    assert v.get("/", follow_redirects=False).headers.get("set-cookie") is None   # keeps its guest
    assert v.get("/api/me").json()["user"] == me
    assert v.get(f"/api/mag/{jan}/page/0").status_code == 200

    for name in ("amy", "boss"):                                      # an account stays itself
        c = TestClient(app)
        login(c, name)
        assert "set-cookie" not in c.get("/", follow_redirects=False).headers
        assert c.get("/api/me").json()["user"]["name"] == name
    old = TestClient(app)                                              # an account whose session ran out:
    login(old, "amy")                                                  # the login page, not a guest
    Auth(tmp_path / "auth.json").set_user("amy", "pw-amy", "reader")   # (a reset ends old sessions)
    r = old.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login.html"

    app.state.limiter.rules["guest_new"] = [(1, 3600)]                # new guests per IP are still capped
    app.state.limiter._hits.clear()
    assert "set-cookie" in TestClient(app).get("/", follow_redirects=False).headers
    r = TestClient(app).get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login.html"   # over the cap: the login page


def test_guest_rate_limits(libdir, tmp_path):
    """Each guest is limited like a reader (also across IPs), and all guests on one IP together have a cap
    too, so fresh guest cookies don't buy more requests. There is deliberately no cap over all guests."""
    app, store, clock = guarded_app(libdir, tmp_path)
    app.state.limiter.rules.update({"data_guests_ip": [(5, 60)]})
    Auth(tmp_path / "auth.json").set_guest(True)
    jan, _ = ids(store)
    url = lambda n: f"/api/mag/{jan}/page/{n % 3}"
    a, b, c = TestClient(app), TestClient(app), TestClient(app)
    for g, origin in ((a, None), (b, "null"), (c, "http://TESTSERVER:80")):  # in-app browsers, odd but same site
        assert g.post("/api/guest", headers=GH | ({"origin": origin} if origin else {})).status_code == 200, origin
    assert [a.get(url(i)).status_code for i in range(4)] == [200, 200, 200, 429]   # one guest: a reader's limit
    assert [b.get(url(i)).status_code for i in range(3)] == [200, 200, 429]        # this IP's guests: 5 in all
    assert c.get(url(0)).status_code == 429
    amy = TestClient(app)                                             # a real account isn't affected
    login(amy, "amy")
    assert amy.get(url(0)).status_code == 200
    clock.t += 60
    assert c.get(url(0)).status_code == 200
    app.state.limiter.rules["feedback_guests_ip"] = [(2, 3600)]       # feedback: all guests on one IP together
    fb = lambda g: g.post("/api/feedback", json={"mag_id": jan, "page": 0, "text": "x"}).status_code
    assert [fb(a), fb(b), fb(c)] == [200, 200, 429]


RH = {"x-maglens": "register"}  # the login page's sign-up form sends this; a cross-site form can't


def test_invite_codes(twolib, tmp_path):
    """Invite codes: the admin makes them, people sign up on the login page as trial readers."""
    app, store = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader")], translate=("1月", "2月"))
    t_ = {m["title"]: m["id"] for m in store.magazines()}
    jan, feb = t_["SAMPLE 2026年1月号"], t_["SAMPLE 2026年2月号"]
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    app.state.jobs.cfg.signup = True                                 # config [signup]: off by default
    app.state.limiter.rules["register_ip"] = [(100, 86400)]          # the daily cap has its own test

    for c, code in ((anon, 401), (amy, 403)):                        # only the admin manages codes
        assert c.post("/api/invites", json={"max": 2, "days": 7}).status_code == code
        assert c.post("/api/invites/X", json={"disabled": True}).status_code == code
    signup = lambda c: c.get("/api/me").json()["signup"]            # anyone may ask: is there a way to sign up
    signup_all = lambda c: c.get("/api/me").json()["signup_all"]    # ... and one that opens every issue
    assert [signup(anon), signup(amy), signup(admin)] == [False] * 3   # switched on, but no code yet
    assert admin.get("/api/users").json()["signup"] is True
    assert admin.post("/api/invites", json={"max": 0, "days": 7}).status_code == 400
    r = admin.post("/api/invites", json={"max": 2, "days": 7, "note": "小红书第一篇"})
    assert r.status_code == 200
    [inv] = r.json()["invites"]
    code = inv["code"]
    assert len(code) == 8 and inv["open"] and inv["state"] == "可用" and inv["used"] == [] and inv["note"] == "小红书第一篇"
    assert inv["trial"] is True                                      # unless the admin says otherwise: a trial
    assert json.loads((tmp_path / "auth.json").read_text())["invites"][0]["code"] == code
    assert [signup(anon), signup(amy)] == [True, True]
    assert signup_all(anon) is False                                 # a trial code: nothing to promise the guests
    assert set(anon.get("/api/me").json()) == {"user", "auth", "model", "signup", "signup_all"}

    sign = lambda c, name, pw="secret-123", k=code, h=RH: c.post("/api/register", headers=h,
                                                                 json={"code": k, "name": name, "password": pw})
    a = TestClient(app)
    assert sign(a, "lily", h={}).status_code == 403                  # not from our login page
    assert sign(admin, "lily").status_code == 409 and sign(amy, "lily").status_code == 409   # logged in already
    assert sign(a, "lily", k="WRONGCODE").status_code == 400
    assert sign(a, "lily", pw="short").status_code == 400
    assert sign(a, "amy").status_code == 400                         # name taken
    assert sign(a, "游客·0123456789ab").status_code == 400            # can't pose as a guest
    r = sign(a, "lily", k=" " + code.lower()[:4] + " " + code.lower()[4:])   # case and spaces don't matter
    assert r.status_code == 200 and r.json()["user"] == {"name": "lily", "role": "reader", "trial": True, "own": True}
    assert a.get("/api/me").json()["user"]["name"] == "lily"        # logged in straight away
    assert {m["id"] for m in a.get("/api/library").json()["magazines"] if m["available"]} == {feb}   # trial
    assert a.get(f"/api/mag/{jan}").status_code == 404
    assert a.post("/api/login", json={"name": "lily", "password": "secret-123"}).status_code == 200

    assert sign(TestClient(app), "mia").status_code == 200
    assert sign(TestClient(app), "noah").status_code == 400          # 2 of 2 used
    bad = json.loads((tmp_path / "auth.json").read_text())
    assert all(isinstance(i["created"], int) for i in bad["invites"])
    [inv] = admin.get("/api/users").json()["invites"]
    assert inv["used"] == ["lily", "mia"] and not inv["open"] and inv["state"] == "已用完"
    admin.delete("/api/users/mia")                                    # the record (and the slot) stays
    [inv] = admin.get("/api/users").json()["invites"]
    assert inv["used"] == ["lily", "mia（已删除）"] and not inv["open"]
    assert sign(TestClient(app), "Lily").status_code == 400            # looks like an existing account
    assert admin.post(f"/api/invites/{code.lower()[:4]}-{code.lower()[4:]}", json={"disabled": True}).status_code == 200
    g = TestClient(app)                                               # a guest can sign up and becomes the account
    app.state.auth.set_guest(True)
    assert g.post("/api/guest", headers=GH).status_code == 200
    assert g.put("/api/reading", json={"mag_id": feb, "page": 0}).status_code == 200
    big = admin.post("/api/invites", json={"max": 5, "days": 7}).json()
    assert big["new"] == big["invites"][0]["code"]                  # newest first, and the one just made
    assert sign(g, "mia2", k=big["new"]).status_code == 200 and g.get("/api/me").json()["user"]["name"] == "mia2"
    # their own account, trial or not: the place they were at as a guest comes along and is kept on the server
    assert g.get("/api/reading").json()["pages"][feb]["page"] == 0
    assert g.put("/api/reading", json={"mag_id": feb, "page": 0}).json().get("saved", True) is True
    add_account(app, admin, "handout", "shared-door-7", trial=True, shared=True)   # the admin's public trial account
    h = TestClient(app)
    assert h.post("/api/login", json={"name": "handout", "password": "shared-door-7"}).status_code == 200
    assert h.put("/api/reading", json={"mag_id": feb, "page": 0}).json()["saved"] is False       # is shared: per browser
    r = sign(h, "hana", k=big["new"])                                 # whoever is on it may sign up for their own
    assert r.status_code == 200 and h.get("/api/me").json()["user"]["name"] == "hana"
    assert h.get("/api/reading").json() == {"last": None, "pages": {}}    # nothing of the shared account's comes along
    assert sign(g, "mia3", k=big["new"]).status_code == 409           # mia2 has an account of their own already
    assert admin.post("/api/users/mia2/password").status_code == 200
    assert app.state.auth.users["mia2"]["invite"] == big["new"]     # a reset password: still their own account

    # the admin can widen a signed-up account, and stop a code (accounts made with it stay)
    r = admin.post("/api/invites", json={"max": 5, "days": 7})
    code2 = r.json()["invites"][0]["code"]
    assert admin.post(f"/api/invites/{code2}", json={"disabled": True}).json()["invites"][0]["disabled"] is True
    assert sign(TestClient(app), "noah", k=code2).status_code == 400
    assert admin.post(f"/api/invites/{code2}", json={"disabled": False}).status_code == 200
    assert admin.post("/api/invites/NOPE", json={"disabled": True}).status_code == 404
    assert amy.post(f"/api/invites/{code2}", json={"disabled": True}).status_code == 403
    app.state.auth.invites[code2]["expires"] = 0                    # expired
    assert sign(TestClient(app), "noah", k=code2).status_code == 400

    # a code for the whole shelf, under a name of the admin's own
    for c, want in ((anon, 401), (amy, 403)):
        assert c.post("/api/invites", json={"max": 2, "days": 7, "trial": False, "code": "POPEYE50"}).status_code == want
    for bad in ("ab", "好的好的好的", "x" * 17, "pop eye!", "--", " - "):   # 4-16 letters and digits
        assert admin.post("/api/invites", json={"max": 2, "days": 7, "code": bad}).status_code == 400
    assert admin.post("/api/invites", json={"max": 2, "days": 7, "trial": "no"}).status_code == 422
    r = admin.post("/api/invites", json={"max": 2, "days": 7, "trial": False, "code": " popeye-50 ", "note": "内测"})
    assert r.status_code == 200 and r.json()["new"] == "POPEYE50"
    inv = r.json()["invites"][0]
    assert (inv["code"], inv["trial"], inv["open"], inv["max"]) == ("POPEYE50", False, True, 2)
    assert admin.post("/api/invites", json={"max": 9, "days": 9, "code": "Popeye50"}).status_code == 409   # there already
    assert admin.post("/api/invites", json={"max": 9, "days": 9, "code": "P0PEYE5O"}).status_code == 409   # reads the same
    assert app.state.auth.invites["POPEYE50"]["max"] == 2 and "P0PEYE5O" not in app.state.auth.invites   # left as it was
    assert signup_all(anon) is True                                  # now the guests' 解锁全部 can say so
    z = TestClient(app)
    r = sign(z, "zoe", k="p0peye5o")                                 # O for 0, typed from a note: the same code
    assert r.status_code == 200 and r.json()["user"] == {"name": "zoe", "role": "reader", "own": True}   # no trial: every issue
    assert {m["id"] for m in z.get("/api/library").json()["magazines"] if m["available"]} == {jan, feb}
    assert z.get(f"/api/mag/{jan}").status_code == 200
    saved = {u["name"]: u for u in json.loads((tmp_path / "auth.json").read_text())["users"]}
    assert "trial" not in saved["zoe"] and "mags" not in saved["zoe"] and saved["lily"]["trial"] is True
    assert (saved["zoe"]["invite"], saved["lily"]["invite"]) == ("POPEYE50", code) and "invite" not in saved["amy"]
    k = TestClient(app)                                               # a guest who signs up keeps their place
    assert k.post("/api/guest", headers=GH).status_code == 200
    assert k.put("/api/reading", json={"mag_id": feb, "page": 0}).status_code == 200
    assert sign(k, "kai", k="POPEYE50").status_code == 200
    kept = k.get("/api/reading").json()
    assert kept["last"]["mag_id"] == feb and kept["pages"][feb]["page"] == 0
    assert z.get("/api/reading").json() == {"last": None, "pages": {}}    # and nobody else gets it
    assert z.post("/api/invites", json={"max": 2, "days": 7}).status_code == 403                 # still only a reader
    assert z.get("/api/users").status_code == 403
    assert admin.post("/api/users/zoe/mags", json={"trial": True}).status_code == 200            # the admin can narrow it again
    assert z.get(f"/api/mag/{jan}").status_code == 404
    for name in [i["code"] for i in admin.get("/api/users").json()["invites"] if i["open"]]:     # no code left to use:
        assert admin.post(f"/api/invites/{name}", json={"disabled": True}).status_code == 200
    assert signup(anon) is False and signup_all(anon) is False       # the way to sign up goes away by itself
    assert admin.post(f"/api/invites/{big['new']}", json={"disabled": False}).status_code == 200
    assert signup(anon) is True and signup_all(anon) is False        # a trial code again: the login page only
    app.state.jobs.cfg.signup = False                                # switched off on the server: nothing, whatever the codes
    assert signup(anon) is False and admin.get("/api/users").json()["signup"] is False


def test_invite_scope_in_auth_json(tmp_path):
    """Codes made before a code could open the whole shelf have no "trial": they stay trial codes. Anything
    but true / false there is refused at load, not read as "every issue"."""
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    old, full = a.create_invite(5, 7)["code"], a.create_invite(5, 7, trial=False, code="whole-shelf")["code"]
    assert full == "WHOLESHELF"
    raw = json.loads((tmp_path / "auth.json").read_text())
    assert [i["trial"] for i in raw["invites"]] == [True, False]
    del raw["invites"][0]["trial"]
    (tmp_path / "auth.json").write_text(json.dumps(raw))
    b = Auth(tmp_path / "auth.json")
    assert b.redeem(old, "lily", "secret-123") == {"name": "lily", "role": "reader", "trial": True, "own": True}
    assert b.redeem(full, "mia", "secret-123") == {"name": "mia", "role": "reader", "own": True}
    assert b.redeem("wh0lesheif", "noa", "secret-123")["name"] == "noa"   # 0 for O, I for L: read the same
    with pytest.raises(ValueError):
        b.create_invite(5, 7, code="no")                             # too short to be a code
    with pytest.raises(KeyError):
        b.create_invite(5, 7, code="WHOLE SHELF")                    # there already
    with pytest.raises(KeyError):
        b.create_invite(5, 7, code="wh0le-she1f")                    # would read the same as one that is
    raw = json.loads((tmp_path / "auth.json").read_text())
    raw["invites"][1]["trial"] = 0
    (tmp_path / "auth.json").write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        Auth(tmp_path / "auth.json")


def test_invite_signup_limits(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    app.state.jobs.cfg.signup = True
    admin = TestClient(app)
    login(admin, "boss")
    code = admin.post("/api/invites", json={"max": 50, "days": 7}).json()["invites"][0]["code"]
    sign = lambda name, k=code: TestClient(app).post("/api/register", headers=RH,
                                                     json={"code": k, "name": name, "password": "secret-123"})
    assert [sign(f"u{i}").status_code for i in range(3)] == [200, 200, 200]
    r = sign("u3")                                                    # 3 accounts a day per IP
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    clock.t += 24 * 3600
    assert sign("u9").status_code == 200
    clock.t += 3600                                                   # earlier sign-ups out of the hour
    app.state.limiter.rules["register_try_ip"] = [(3, 3600)]         # guessing codes is capped too
    bad_pw = TestClient(app).post("/api/register", headers=RH, json={"code": code, "name": "z", "password": "short"})
    assert bad_pw.status_code == 400                                  # typos in the form don't count
    assert [sign("x", k="GUESS" + str(i)).status_code for i in range(4)] == [400, 400, 400, 429]


def test_last_account_removed_closes_invites(tmp_path):
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    code = a.create_invite(5, 7)["code"]
    a.remove_user("boss")
    a.set_user("new", "pw-new-1234", "admin")                       # a fresh first account
    with pytest.raises(ValueError):
        a.redeem(code, "x", "secret-123")


def test_account_saves_never_drop_what_another_process_saved(tmp_path):
    """The CLI holds an old copy (e.g. waiting at its password prompt) while the server signs someone up."""
    server = Auth(tmp_path / "auth.json")
    server.set_user("boss", "pw-boss-123", "admin")
    code = server.create_invite(5, 7)["code"]
    cli = Auth(tmp_path / "auth.json")                              # loaded before the sign-up
    server.redeem(code, "lily", "secret-123")
    cli.set_user("bob", "pw-bob-1234", "reader")                    # saves after it
    again = Auth(tmp_path / "auth.json")
    assert set(again.users) == {"boss", "lily", "bob"} and again.invites[code]["used"] == ["lily"]
    with pytest.raises(ValueError):                                 # a name taken meanwhile isn't overwritten
        Auth(tmp_path / "auth.json").redeem(code, "lily", "another-pw")
    with pytest.raises(ValueError):
        server.redeem(code, "nopw")                                  # no password: refused, not ""


def test_removed_account_cant_sign_up_again_with_the_same_code(tmp_path):
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    code = a.create_invite(5, 7)["code"]
    a.redeem(code, "mia", "secret-123")
    a.remove_user("mia")
    with pytest.raises(ValueError):
        a.redeem(code, "mia", "secret-123")
    with pytest.raises(KeyError):                                     # a reset can't bring a removed account back
        a.set_mags("mia", None)


def test_hand_written_invite_codes_are_normalised(tmp_path):
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    a.create_invite(5, 7)
    raw = json.loads((tmp_path / "auth.json").read_text())
    raw["invites"][0]["code"] = "abcd-efgh"
    (tmp_path / "auth.json").write_text(json.dumps(raw))
    b = Auth(tmp_path / "auth.json")
    assert list(b.invites) == ["ABCDEFGH"] and b.redeem("abcd efgh", "lily", "secret-123")["name"] == "lily"
    raw["invites"].append(dict(raw["invites"][0], code="ABCDEFGH"))  # the same code twice
    (tmp_path / "auth.json").write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        Auth(tmp_path / "auth.json")


def test_broken_invite_in_auth_json_fails_at_load(tmp_path):
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    a.create_invite(5, 7)
    raw = json.loads((tmp_path / "auth.json").read_text())
    raw["invites"][0]["created"] = "2026-11-12"
    (tmp_path / "auth.json").write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        Auth(tmp_path / "auth.json")


def test_no_signup_without_accounts(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path)                               # local single-user mode
    r = TestClient(app).post("/api/register", headers=RH, json={"code": "X", "name": "a", "password": "secret-123"})
    assert r.status_code == 404


def test_trial_and_signup_config(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[trial]\nissues = 2\n[trial.series]\nPOPEYE = 3\nbrutus = 0\n[signup]\nenabled = true\n', encoding="utf-8")
    cfg = load_config(p, data_dir=tmp_path / "d")
    assert (cfg.trial_issues, cfg.trial_series, cfg.signup) == (2, {"popeye": 3, "brutus": 0}, True)
    assert load_config(tmp_path / "none.toml", data_dir=tmp_path / "d").signup is False   # off by default
    # the checked-in config is the server's: sign-up is on there (and waits for the admin to make a code)
    assert load_config(Path(__file__).parent.parent / "config.toml", data_dir=tmp_path / "d").signup is True
    p.write_text('[trial.series]\npopeye = "three"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(p, data_dir=tmp_path / "d")


def test_signup_can_be_switched_off_on_the_server(libdir, tmp_path):
    """config [signup] enabled = false: no sign-up whatever codes there are, and nothing about codes shown."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin")])
    app.state.jobs.cfg.signup = False
    code = app.state.auth.create_invite(5, 7)["code"]
    r = TestClient(app).post("/api/register", headers=RH, json={"code": code, "name": "lily", "password": "secret-123"})
    assert r.status_code == 404 and "lily" not in app.state.auth.users
    admin = TestClient(app)
    login(admin, "boss")
    assert admin.get("/api/users").json()["invites"] == [] and admin.get("/api/users").json()["signup"] is False
    me = TestClient(app).get("/api/me").json()
    assert me["signup"] is False and me["signup_all"] is False        # a usable code, but no sign-up here


def test_trial_from_the_cli(libdir, tmp_path, monkeypatch):
    make_app(libdir, tmp_path, users=[("boss", "admin"), ("t", "reader")])
    from maglens import users
    monkeypatch.setattr(users, "_ask_password", lambda name="": "new-trial-pw")
    users.main(["--data-dir", str(tmp_path), "scope", "t", "--trial"])
    assert Auth(tmp_path / "auth.json").users["t"].get("trial") is True
    users.main(["--data-dir", str(tmp_path), "add", "t"])                 # re-add = new password, still trial
    assert Auth(tmp_path / "auth.json").users["t"].get("trial") is True
    jan, _ = ids(make_app(libdir, tmp_path)[1])
    with pytest.raises(SystemExit):
        users.main(["--data-dir", str(tmp_path), "scope", "t", "--trial", jan])
    users.main(["--data-dir", str(tmp_path), "scope", "t"])                 # back to every issue
    assert "trial" not in Auth(tmp_path / "auth.json").users["t"]


def test_publish_and_serve_without_pdfs(libdir, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _, store = make_app(libdir, src)
    out = tmp_path / "dist"
    publish.main(["--out", str(out), "--dir", str(libdir), "--data-dir", str(src), "--workers", "2"])
    done, todo = ids(store)
    assert sorted(p.name for p in (out / "pages").iterdir()) == [done]   # unfinished issue skipped
    assert len(list((out / "pages" / done).glob("*.webp"))) == 3 * 3
    db = sqlite3.connect(out / "maglens.sqlite3")
    assert db.execute("SELECT path FROM magazines").fetchall() == [("",)]
    assert db.execute("SELECT SUM(cost), MAX(model) FROM pages").fetchone() == (0, "")
    assert "usage" not in db.execute("SELECT data FROM pages LIMIT 1").fetchone()[0]

    # serve it: no library dir, no PDFs
    cfg = load_config(library_dir=tmp_path / "nowhere", data_dir=out, manual=True)
    c = TestClient(create_app(cfg, extract.ManualEngine(cfg)))
    lib = c.get("/api/library").json()
    assert [m["id"] for m in lib["magazines"]] == [done] and lib["magazines"][0]["available"]
    assert lib["more"] == {"sample": {"todo": 1}}        # the unfinished issue is known by name only
    assert db.execute("SELECT id FROM catalog").fetchall() == [(todo,)]
    assert db.execute("SELECT COUNT(*) FROM pages WHERE mag_id=?", (todo,)).fetchone() == (0,)
    assert c.get(f"/api/mag/{todo}").status_code == 404 and not (out / "pages" / todo).exists()
    r = c.get(f"/api/mag/{done}/page/1.png?w=1600")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert c.get(f"/api/mag/{done}/page/1").json()["data"]["blocks"][0]["zh"] == "测"

    # --only renders just that issue but keeps every finished issue in the database
    publish.main(["--out", str(out), "--dir", str(libdir), "--data-dir", str(src), "--only", "nothing-matches"])
    db2 = sqlite3.connect(out / "maglens.sqlite3")
    assert db2.execute("SELECT id FROM magazines").fetchall() == [(done,)]
    assert db2.execute("SELECT id FROM catalog").fetchall() == [(todo,)]
    next((out / "pages" / done).glob("*.webp")).unlink()             # an incomplete local dist: refuse, don't demote
    with pytest.raises(SystemExit):
        publish.main(["--out", str(out), "--dir", str(libdir), "--data-dir", str(src), "--only", "nothing-matches"])
    assert db2.execute("SELECT id FROM magazines").fetchall() == [(done,)]   # database left as it was

    # the account CLI on the server (no PDFs) can still limit a reader to a published issue
    from maglens import users
    Auth(out / "auth.json").set_user("trial", "pw-trial", "reader")
    users.main(["--data-dir", str(out), "scope", "trial", done])
    assert Auth(out / "auth.json").users["trial"]["mags"] == [done]


def test_inserted_promo_pages_are_detected(libdir, tmp_path):
    from maglens.server import inserted_pages
    _, store = make_app(libdir, tmp_path)
    a, _ = ids(store)

    def put(n, summary, ja, zh="", kind="ad"):
        store.save_page(a, n, {"page_kind": kind, "page_summary": summary, "blocks": [
            {"id": "b0", "type": "ad_copy", "bbox": [0, 0, 1, 1], "ja": ja, "zh": zh, "note": ""}],
            "meta": {}}, 0, "m", "v1")
    put(0, "这一页不是 POPEYE 的正文，而是中文推广页（我读网 wodu518.com）", "", "海量高清杂志资源")
    put(1, "Stone Island 品牌广告页（英文原文，并非日文）", "STONE ISLAND", "Stone Island")
    put(2, "店铺介绍：店长推荐的二维码菜单", "店長おすすめのメニューはこちら。QRコードを読み取ってください。" * 3)
    put(3, "这页并非BRUTUS杂志内容，是资料分享的说明", "", "更多杂志请关注")
    assert inserted_pages(store, a) == [0, 3]


def test_table_of_contents(libdir, tmp_path):
    """目录: each page's headline; covers, ads, continuations and repeats left out; same rights as the issue."""
    app, store = make_app(libdir, tmp_path, users=[("amy", "reader"), ("t", "reader")], translate=("1月", "2月"))
    jan, feb = ids(store)
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)    # trial: only the newest issue (Feb)

    def put(n, kind, *titles):
        store.save_page(jan, n, {"page_kind": kind, "page_summary": "s", "meta": {}, "blocks": [
            {"id": f"b{i}", "type": "title", "bbox": [0, 0, 1, 1], "ja": "t", "zh": t, "note": ""}
            for i, t in enumerate(titles)] + [
            {"id": "x", "type": "body", "bbox": [0, 0, 1, 1], "ja": "本文", "zh": "正文", "note": ""}]}, 0, "m", "v1")
    put(0, "toc", "CONTENTS")                                        # the magazine's own contents page
    put(1, "feature_opener", "02", "  我们的\n古着大发现。 ", "THE GOOD VINTAGE")   # "02": a number, not a title
    put(2, "ad", "广告")
    amy, t, anon, boss = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    login(amy, "amy"), login(t, "t")
    assert amy.get(f"/api/mag/{jan}/toc").json() == {"toc": [{"page": 1, "title": "我们的 古着大发现。"}]}
    put(2, "article", "TOP", "旅")                                  # a 3-letter label isn't a title; one kanji is
    assert [(e["page"], e["title"]) for e in amy.get(f"/api/mag/{jan}/toc").json()["toc"]] == [(1, "我们的 古着大发现。"), (2, "旅")]
    put(2, "article", "（题目后半）……")                              # continues the article before
    assert len(amy.get(f"/api/mag/{jan}/toc").json()["toc"]) == 1
    put(2, "article", "(株)ビームスの30年" + "长" * 70)            # a real headline in brackets; long: cut with …
    toc = amy.get(f"/api/mag/{jan}/toc").json()["toc"]
    assert toc[1]["page"] == 2 and toc[1]["title"].startswith("(株)") and toc[1]["title"].endswith("…")
    put(2, "article", "（标题后半）……发现。")                       # a continuation isn't a new article
    assert [e["page"] for e in amy.get(f"/api/mag/{jan}/toc").json()["toc"]] == [1]
    assert "page_kind" not in amy.get(f"/api/mag/{jan}/toc").text
    assert t.get(f"/api/mag/{jan}/toc").status_code == 404           # hidden issue: hidden toc
    assert t.get(f"/api/mag/{feb}/toc").status_code == 200
    assert anon.get(f"/api/mag/{jan}/toc").status_code == 401
    Auth(tmp_path / "auth.json").set_user("boss", "pw-boss", "admin")  # the admin: every issue
    login(boss, "boss")
    assert boss.get(f"/api/mag/{jan}/toc").status_code == 200 and boss.get(f"/api/mag/{feb}/toc").status_code == 200


def test_no_accounts_refuses_proxied_or_remote_requests(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path)
    c = TestClient(app)
    assert c.get("/api/library").status_code == 200                                     # local: admin
    assert c.get("/api/library", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 403
    assert TestClient(app, client=("203.0.113.9", 5000)).get("/").status_code == 403


def test_login_rate_limit(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path, users=[("amy", "reader")])
    c = TestClient(app)
    for _ in range(10):
        assert c.post("/api/login", json={"name": "amy", "password": "nope"}).status_code == 401
    r = c.post("/api/login", json={"name": "amy", "password": "pw-amy"})
    assert r.status_code == 429 and "15 分钟" in r.json()["detail"]   # even the right password waits
    other = TestClient(app, client=("198.51.100.7", 5000))
    assert other.post("/api/login", json={"name": "amy", "password": "pw-amy"}).status_code == 200


def test_password_change_logs_out_old_sessions(tmp_path):
    a = Auth(tmp_path / "auth.json")
    a.set_user("amy", "hunter22", "reader")
    old = a.make_token({"name": "amy"})
    a.set_user("amy", "hunter33", "reader")
    assert a.read_token(old) is None
    assert a.read_token(a.make_token({"name": "amy"})) == {"name": "amy", "role": "reader"}


def test_admin_manages_accounts_from_web(libdir, tmp_path):
    """The admin makes, changes and removes accounts, but never types or sees a password: a new account and a
    reset come with a one-time link, and whoever opens it sets the password."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin, reader, newbie = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(reader, "amy")
    names = lambda r: {u["name"]: u["role"] for u in r.json()["users"]}
    row = lambda r, n: next(u for u in r.json()["users"] if u["name"] == n)

    # readers can't see or touch accounts
    assert reader.get("/api/users").status_code == 403
    assert reader.get("/api/users/activity").status_code == 403
    assert reader.post("/api/users", json={"name": "x"}).status_code == 403
    assert reader.delete("/api/users/boss").status_code == 403
    assert reader.post("/api/users/amy/role", json={"role": "admin"}).status_code == 403
    assert reader.post("/api/users/boss/password").status_code == 403

    assert names(admin.get("/api/users")) == {"boss": "admin", "amy": "reader"}
    r = admin.post("/api/users", json={"name": "小明", "password": "from-the-admin-1"})   # a password from the admin isn't taken
    assert r.status_code == 200 and names(r)["小明"] == "reader"
    link = r.json()["link"]
    assert link["name"] == "小明" and link["days"] == 7 and len(link["token"]) >= 30
    u = row(r, "小明")
    assert u["pending"] is True and u["link_expires"] > time.time() and u["created"] > 0
    assert newbie.post("/api/login", json={"name": "小明", "password": "from-the-admin-1"}).status_code == 401
    # the link: whose account it is (they log in with that name), then the password, once
    assert newbie.post("/api/setup/check", headers=SH, json={"token": link["token"]}).json() == {"name": "小明"}
    bad = newbie.post("/api/setup", headers=SH, json={"token": link["token"], "password": "short"})
    assert bad.status_code == 400 and "8 位" in bad.json()["detail"]                 # too short
    r = newbie.post("/api/setup", headers=SH, json={"token": link["token"], "password": "secret-123"})
    assert r.status_code == 200 and r.json()["user"]["name"] == "小明"
    assert newbie.get("/api/library").status_code == 200                            # logged in by it
    again = TestClient(app).post("/api/setup", headers=SH, json={"token": link["token"], "password": "other-pw-9"})
    assert again.status_code == 400 and "新的" in again.json()["detail"]            # used up
    assert TestClient(app).post("/api/login", json={"name": "小明", "password": "secret-123"}).status_code == 200
    assert "pending" not in row(admin.get("/api/users"), "小明")

    # validation
    assert admin.post("/api/users", json={"name": "小明"}).status_code == 409
    assert admin.post("/api/users", json={"name": "AMY"}).status_code == 409         # looks just like amy
    assert admin.post("/api/users", json={"name": "bad name"}).status_code == 400
    assert admin.post("/api/users", json={"name": "bo", "role": "root"}).status_code == 400
    assert admin.post("/api/users", json={}).status_code == 400

    # reset: the old password and every session stop working at once; the new link sets a new one
    r = admin.post("/api/users/小明/password")
    assert r.status_code == 200 and r.json()["link"]["name"] == "小明" and row(r, "小明")["pending"] is True
    assert newbie.get("/api/library").status_code == 401
    assert TestClient(app).post("/api/login", json={"name": "小明", "password": "secret-123"}).status_code == 401
    r = newbie.post("/api/setup", headers=SH, json={"token": r.json()["link"]["token"], "password": "another-456"})
    assert r.status_code == 200
    assert TestClient(app).post("/api/login", json={"name": "小明", "password": "another-456"}).status_code == 200
    assert admin.post("/api/users/boss/password").status_code == 400                 # not your own: 我的账号
    assert admin.post("/api/users/nobody/password").status_code == 404
    assert admin.get("/api/users").status_code == 200

    # role changes; an admin can't demote or delete themselves (so there is always an admin)
    assert names(admin.post("/api/users/amy/role", json={"role": "admin"}))["amy"] == "admin"
    assert admin.post("/api/users/boss/role", json={"role": "reader"}).status_code == 400
    assert admin.delete("/api/users/boss").status_code == 400
    assert admin.delete("/api/users/nobody").status_code == 404

    r = admin.delete("/api/users/小明")
    assert r.status_code == 200 and "小明" not in names(r)
    assert newbie.get("/api/library").status_code == 401


def test_accounts_added_by_cli_while_running_are_kept(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin")])
    admin = TestClient(app)
    login(admin, "boss")
    Auth(tmp_path / "auth.json").set_user("cli-added", "pw-cli-added", "reader")  # another process
    assert admin.post("/api/users", json={"name": "web-added"}).status_code == 200
    assert set(Auth(tmp_path / "auth.json").users) == {"boss", "cli-added", "web-added"}


def test_account_api_off_without_accounts(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path)
    c = TestClient(app)
    assert c.get("/api/users").status_code == 409
    assert c.post("/api/users", json={"name": "x", "password": "12345678"}).status_code == 409
    assert not (tmp_path / "auth.json").exists()


def test_reader_limited_to_some_issues(libdir, tmp_path):
    """Friends see everything; a public trial account (e.g. posted on 小红书) only sees one issue."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("friend", "reader"), ("trial", "reader")],
                          translate=("1月", "2月"))
    jan, feb = ids(store)
    Auth(tmp_path / "auth.json").set_mags("trial", [jan])
    admin, friend, trial = TestClient(app), TestClient(app), TestClient(app)
    for c, n in ((admin, "boss"), (friend, "friend"), (trial, "trial")):
        login(c, n)
    shelf = lambda c: {m["id"] for m in c.get("/api/library").json()["magazines"]}

    assert shelf(friend) == {jan, feb} and shelf(admin) == {jan, feb}
    assert shelf(trial) == {jan}
    assert {m["id"] for m in trial.get("/api/progress").json()["magazines"]} == {jan}
    assert trial.get(f"/api/mag/{jan}").status_code == 200
    for path in (f"/api/mag/{feb}", f"/api/mag/{feb}/page/0", f"/api/mag/{feb}/page/0.png"):
        assert trial.get(path).status_code == 404, path            # hidden, not just "forbidden"
        assert friend.get(path).status_code == 200, path

    # admin changes the scope from the web; it survives a password reset
    users = lambda r: {u["name"]: u.get("mags") for u in r.json()["users"]}
    r = admin.get("/api/users")
    assert users(r)["trial"] == [jan] and {m["id"] for m in r.json()["magazines"]} == {jan, feb}
    assert trial.post("/api/users/trial/mags", json={"mags": None}).status_code == 403
    assert admin.post("/api/users/trial/mags", json={"mags": ["nope"]}).status_code == 400
    assert admin.post("/api/users/trial/mags", json={"mags": []}).status_code == 400
    assert admin.post("/api/users/boss/mags", json={"mags": [jan]}).status_code == 400
    assert users(admin.post("/api/users/trial/mags", json={"mags": [feb]}))["trial"] == [feb]
    assert shelf(trial) == {feb}                                       # applies to the live session
    assert users(admin.post("/api/users/trial/password"))["trial"] == [feb]
    assert users(admin.post("/api/users/trial/mags", json={"mags": None}))["trial"] is None

    # logged out: nothing
    anon = TestClient(app)
    assert anon.post("/api/users/trial/mags", json={"mags": [jan]}).status_code == 401
    assert anon.post("/api/users", json={"name": "z", "password": "secret-123", "mags": [jan]}).status_code == 401

    # creating a limited account directly
    r = add_account(app, admin, "xhs", "secret-123", mags=[jan])
    assert users(r)["xhs"] == [jan]
    xhs = TestClient(app)
    assert xhs.post("/api/login", json={"name": "xhs", "password": "secret-123"}).status_code == 200
    assert shelf(xhs) == {jan}


def test_scope_only_finished_issues_and_cli_keeps_it(libdir, tmp_path, monkeypatch):
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("trial", "reader")])  # only 1月 finished
    jan, feb = ids(store)
    admin = TestClient(app)
    login(admin, "boss")
    assert {m["id"] for m in admin.get("/api/users").json()["magazines"]} == {jan}
    assert admin.post("/api/users/trial/mags", json={"mags": [feb]}).status_code == 400   # unfinished
    assert admin.post("/api/users/trial/mags", json={"mags": [jan]}).status_code == 200

    from maglens import users
    monkeypatch.setattr(users, "_ask_password", lambda name="": "new-trial-pw")
    users.main(["--data-dir", str(tmp_path), "add", "trial"])                            # re-add = new password
    assert Auth(tmp_path / "auth.json").users["trial"]["mags"] == [jan]
    with pytest.raises(SystemExit):
        users.main(["--data-dir", str(tmp_path), "scope", "trial", "typo"])
    with pytest.raises(SystemExit):
        users.main(["--data-dir", str(tmp_path), "scope", "boss", jan])


def test_broken_or_missing_auth_file_fails_closed(libdir, tmp_path):
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    c = TestClient(app)
    login(c, "amy")
    f = tmp_path / "auth.json"
    good = f.read_text()
    f.write_text(good[:-5])                                    # hand-edit gone wrong
    assert c.get("/api/library").status_code == 200            # still works, old accounts kept
    assert TestClient(app).get("/api/library").status_code == 401
    boss = TestClient(app)
    login(boss, "boss")
    assert boss.get("/api/users").status_code == 503           # account edits refuse to overwrite it
    f.write_text(good.replace('"role": "reader"', '"role": "root"'))   # parses, but bad entry
    assert c.get("/api/library").status_code == 200
    f.unlink()                                                 # file gone: login stays on
    assert TestClient(app).get("/api/library").status_code == 401
    assert boss.post("/api/users", json={"name": "x", "password": "secret-123"}).status_code == 503
    assert not f.exists()                                      # nothing written over the gap
    f.write_text(good)
    assert boss.get("/api/users").status_code == 200

    bak = tmp_path / "auth.bak"                                # moved away and back (same inode/mtime)
    f.rename(bak)
    assert boss.get("/api/users").status_code == 503
    bak.rename(f)
    assert boss.get("/api/users").status_code == 200

    f.write_text(good.replace('"role": "reader"', '"role": "reader", "mags": "387f"'))  # mags not a list
    assert c.get("/api/library").status_code == 200 and boss.get("/api/users").status_code == 503
    with pytest.raises(ValueError, match="格式有误"):          # a fresh start says what is wrong
        Auth(f)


def test_feedback(libdir, tmp_path):
    """Any logged-in user can leave feedback on a page they can see; only admins can read it."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader"), ("trial", "reader")])
    jan, feb = ids(store)                                      # only 1月 is finished
    Auth(tmp_path / "auth.json").set_mags("trial", [jan])
    admin, amy, trial, anon = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    for c, n in ((admin, "boss"), (amy, "amy"), (trial, "trial")):
        login(c, n)
    post = lambda c, **kw: c.post("/api/feedback", json={"mag_id": jan, "page": 1, "text": "译错了", **kw})

    # logged out: nothing
    assert post(anon).status_code == 401
    assert anon.get("/api/feedback").status_code == 401

    assert post(amy, text="  第二段漏译了  ").status_code == 200
    assert post(admin, page=0).status_code == 200
    assert post(trial, page=2).status_code == 200

    # readers can't list anyone's feedback, including their own
    assert amy.get("/api/feedback").status_code == 403
    assert trial.get("/api/feedback").status_code == 403

    # hidden or unfinished issues look like they don't exist; the admin can post about any issue
    assert post(trial, mag_id=feb).status_code == 404          # outside the trial account's scope
    assert post(amy, mag_id=feb).status_code == 404            # not finished yet
    assert post(amy, mag_id="nope").status_code == 404
    assert post(admin, mag_id=feb).status_code == 200

    # validation
    for kw in ({"text": ""}, {"text": "   \n "}, {"text": "字" * 1001}, {"text": 5},
               {"page": -1}, {"page": 3}, {"page": "1"}, {"page": 1.5}, {"page": True}, {"page": None},
               {"mag_id": None}, {"mag_id": ""}):
        assert post(amy, **kw).status_code == 400, kw
    assert post(amy, text="字" * 1000).status_code == 200

    # admin listing: newest first, with who/where/what
    r = admin.get("/api/feedback")
    assert r.status_code == 200
    fb = r.json()["feedback"]
    assert [(f["user"], f["mag_id"], f["page"]) for f in fb] == [
        ("amy", jan, 1), ("boss", feb, 1), ("trial", jan, 2), ("boss", jan, 0), ("amy", jan, 1)]
    assert fb[-1]["text"] == "第二段漏译了" and fb[-1]["title"] == "SAMPLE 2026年1月号"
    assert fb[-1]["time"].endswith("+00:00")
    assert [f["user"] for f in admin.get("/api/feedback?limit=2").json()["feedback"]] == ["amy", "boss"]
    assert len(admin.get("/api/feedback?limit=0").json()["feedback"]) == 1
    assert len((tmp_path / "feedback.jsonl").read_text(encoding="utf-8").splitlines()) == 5

    # a broken line (e.g. hand-edited) is skipped, not fatal
    with (tmp_path / "feedback.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"user": "x", "te\n{"user": "cut short')       # second one has no newline
    assert len(admin.get("/api/feedback").json()["feedback"]) == 5
    assert post(amy, text="接着写").status_code == 200           # not glued onto the cut-short line
    assert admin.get("/api/feedback").json()["feedback"][0]["text"] == "接着写"

    # unusual line separators inside a text don't split the stored entry
    assert post(amy, text="一 二\u0085三\r四").status_code == 200
    assert admin.get("/api/feedback").json()["feedback"][0]["text"] == "一 二\u0085三\r四"


def test_feedback_rate_limit(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path, users=[("amy", "reader"), ("bob", "reader")])
    jan, _ = ids(store)
    amy, bob = TestClient(app), TestClient(app)
    login(amy, "amy"), login(bob, "bob")
    body = {"mag_id": jan, "page": 0, "text": "好"}
    assert amy.post("/api/feedback", json={**body, "text": ""}).status_code == 400  # rejected posts don't count
    for _ in range(20):
        assert amy.post("/api/feedback", json=body).status_code == 200
    r = amy.post("/api/feedback", json=body)
    assert r.status_code == 429 and "频繁" in r.json()["detail"]
    assert bob.post("/api/feedback", json=body).status_code == 200            # per user, not global
    # the shared trial account: another visitor (other IP) on the same account isn't blocked
    amy2 = TestClient(app, client=("198.51.100.7", 5000))
    login(amy2, "amy")
    assert amy2.post("/api/feedback", json=body).status_code == 200
    assert len((tmp_path / "feedback.jsonl").read_text(encoding="utf-8").splitlines()) == 22


def test_feedback_without_accounts_is_local_admin(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path)
    jan, _ = ids(store)
    c = TestClient(app)
    assert c.get("/api/feedback").json() == {"feedback": []}                  # no file yet
    assert c.post("/api/feedback", json={"mag_id": jan, "page": 0, "text": "ok"}).status_code == 200
    assert c.get("/api/feedback").json()["feedback"][0]["user"] == "本机"


# ---------------------------------------------------------------------- rate limits + access log
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def guarded_app(libdir, tmp_path):
    """Small limits and a hand-driven clock, so the tests never sleep."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader"), ("trial", "reader")])
    clock = Clock()
    app.state.limiter = guard.RateLimiter({
        "img": [(3, 60), (5, 3600)], "thumb": [(4, 600)], "data": [(3, 60), (5, 3600)],
        "img_account": [(7, 3600)], "data_account": [(7, 3600)],
        **{k: v for k, v in guard.RULES.items() if any(w in k for w in ("guest", "register", "login", "setup"))}}, clock=clock)
    return app, store, clock


def access_lines(tmp_path):
    return [json.loads(x) for x in (tmp_path / "access.jsonl").read_text(encoding="utf-8").splitlines()]


def test_default_limits_fit_normal_reading():
    """The shipped numbers leave room for fast desktop reading: 30 spreads in one minute."""
    clock = Clock()
    lim = guard.RateLimiter(clock=clock)
    for _ in range(30):                                   # 2 new images + 2 page data per turn
        for _ in range(2):
            assert lim.hit([("img", ("amy", "1.2.3.4")), ("img_account", ("amy",))]) is None
            assert lim.hit([("data", ("amy", "1.2.3.4"))]) is None
        clock.t += 2
    for _ in range(180):                                  # a whole issue's thumbnail strip
        assert lim.hit([("thumb", ("amy", "1.2.3.4"))]) is None


@pytest.mark.parametrize("path,bucket", [("/api/mag/{m}/page/{n}.png?w=1600", "img"),
                                         ("/api/mag/{m}/page/{n}.png", "img"),
                                         ("/api/mag/{m}/page/{n}.png?w=360", "thumb"),
                                         ("/api/mag/{m}/page/{n}", "data")])
def test_reader_hits_each_limit(libdir, tmp_path, path, bucket):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    amy, boss = TestClient(app), TestClient(app)
    login(amy, "amy"), login(boss, "boss")
    limit, window = app.state.limiter.rules[bucket][0]
    url = lambda n: path.format(m=jan, n=n % 3)
    for i in range(limit):
        assert amy.get(url(i)).status_code == 200, i
        clock.t += 1
    r = amy.get(url(0))
    assert r.status_code == 429 and r.json() == {"detail": "看得太快了，休息一下再继续"}
    assert r.headers["Retry-After"] == str(window - limit)  # until the first hit leaves the window
    assert amy.get(url(0)).status_code == 429             # rejected requests don't extend the wait
    clock.t += int(r.headers["Retry-After"])
    assert amy.get(url(0)).status_code == 200
    for _ in range(20):                                   # the admin is never limited
        assert boss.get(url(0)).status_code == 200
    ev = [e for e in access_lines(tmp_path) if e["event"].startswith("limited")]
    assert len(ev) == 1 and ev[0]["event"] == "limited:" + bucket and ev[0]["user"] == "amy"
    assert ev[0]["ip"] == "testclient" and ev[0]["mag_id"] == jan and ev[0]["page"] == 0


def test_hammering_after_429_logs_one_line_per_10s(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    amy = TestClient(app)
    login(amy, "amy")
    for _ in range(3):
        amy.get(f"/api/mag/{jan}/page/0")
    for _ in range(50):                                   # 50 refusals in 25 s
        assert amy.get(f"/api/mag/{jan}/page/0").status_code == 429
        clock.t += 0.5
    assert [e["event"] for e in access_lines(tmp_path)].count("limited:data") == 3   # t = 0, 10, 20 s


def test_hourly_limit_and_probing_counts(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, feb = ids(store)
    Auth(tmp_path / "auth.json").set_mags("trial", [jan])
    trial = TestClient(app)
    login(trial, "trial")
    assert trial.get(f"/api/mag/{feb}/page/0").status_code == 404     # hidden issue: still counted
    assert trial.get("/api/mag/nope/page/0").status_code == 404
    for _ in range(3):                                    # spaced out: never hits the per-minute rule
        clock.t += 61
        assert trial.get(f"/api/mag/{jan}/page/0").status_code == 200
    r = trial.get(f"/api/mag/{jan}/page/1")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) == 3600 - 3 * 61
    # only real views are logged as views; the probes are not
    views = [e for e in access_lines(tmp_path) if e["event"] == "view"]
    assert [(e["mag_id"], e["page"]) for e in views] == [(jan, 0)] * 3


@pytest.mark.parametrize("suffix,bucket", [(".png", "img_account"), ("", "data_account")])
def test_per_account_ceiling_across_ips(libdir, tmp_path, suffix, bucket):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    a, b, c = (TestClient(app, client=(ip, 5000)) for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3"))
    for x in (a, b, c):
        login(x, "trial")
    got = []
    for i in range(9):
        clock.t += 61                                     # nobody trips a per-minute rule
        got.append((a, b, c)[i % 3].get(f"/api/mag/{jan}/page/{i % 3}{suffix}").status_code)
    assert got == [200] * 7 + [429] * 2                   # each IP is at 3/h at most; the account isn't
    amy = TestClient(app, client=("198.51.100.1", 5000))  # other accounts on the same IP are fine
    login(amy, "amy")
    assert amy.get(f"/api/mag/{jan}/page/0{suffix}").status_code == 200
    assert a.get(f"/api/mag/{jan}/page/0.png?w=360").status_code == 200   # thumbnails aren't capped
    assert {e["event"] for e in access_lines(tmp_path) if e["event"] != "view"} == {"limited:" + bucket}


def test_ipv6_keyed_by_64(libdir, tmp_path):
    assert guard.client_key("2001:db8:1:2:aaaa::1") == guard.client_key("2001:db8:1:2:bbbb::9") == "2001:db8:1:2::/64"
    assert guard.client_key("2001:db8:1:3::1") != guard.client_key("2001:db8:1:2::1")
    assert guard.client_key("::ffff:198.51.100.7") == guard.client_key("198.51.100.7") == "198.51.100.7"
    assert guard.client_key("testclient") == "testclient"
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    got = []
    for i in range(4):                                    # a new address in the same /64 each time
        c = TestClient(app, client=(f"2001:db8:1:2::{i + 1}", 5000))
        login(c, "trial")
        got.append(c.get(f"/api/mag/{jan}/page/0").status_code)
    assert got == [200, 200, 200, 429]
    assert access_lines(tmp_path)[-1]["ip"] == "2001:db8:1:2::4"   # the log keeps the real address


def test_access_log_failure_does_not_block_reading(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    amy = TestClient(app)
    login(amy, "amy")
    app.state.access_log.path = tmp_path / "no-such-dir" / "file" / "access.jsonl"
    (tmp_path / "no-such-dir").write_text("a file, so mkdir fails")
    assert amy.get(f"/api/mag/{jan}/page/0").json()["status"] == "done"


def test_access_log_and_rotation(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    amy, boss = TestClient(app), TestClient(app)
    login(amy, "amy"), login(boss, "boss")
    assert amy.get(f"/api/mag/{jan}/page/1").status_code == 200
    assert amy.get(f"/api/mag/{jan}/page/1.png").status_code == 200      # images aren't logged
    assert boss.get(f"/api/mag/{jan}/page/2").status_code == 200         # admins aren't logged
    [e] = access_lines(tmp_path)
    assert set(e) == {"time", "user", "ip", "mag_id", "page", "event"}
    assert (e["user"], e["ip"], e["mag_id"], e["page"], e["event"]) == ("amy", "testclient", jan, 1, "view")
    assert e["time"].endswith("+00:00")

    app.state.access_log.max_bytes = 300
    for i in range(8):
        clock.t += 3600
        assert amy.get(f"/api/mag/{jan}/page/{i % 3}").status_code == 200
    cur, old = tmp_path / "access.jsonl", tmp_path / "access.jsonl.1"
    assert old.exists() and not (tmp_path / "access.jsonl.2").exists()
    assert old.stat().st_size > 300 and cur.stat().st_size <= 300 + 200
    kept = len(cur.read_text().splitlines()) + len(old.read_text().splitlines())
    assert 1 < kept < 9                                   # one old file is kept, older lines dropped
    assert boss.get("/api/access/summary").json()["users"]["amy"]["views"] == kept  # reads both files


def test_access_summary(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    jan, _ = ids(store)
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    t1, t2 = TestClient(app, client=("198.51.100.1", 5000)), TestClient(app, client=("198.51.100.2", 5000))
    for c, n in ((admin, "boss"), (amy, "amy"), (t1, "trial"), (t2, "trial")):
        login(c, n)
    old = {"time": "2020-01-01T00:00:00+00:00", "user": "amy", "ip": "x", "mag_id": jan, "page": 0, "event": "view"}
    odd = {**old, "time": guard.utc_now(), "user": "odd", "ip": [1], "mag_id": {"x": 1}}   # hand-edited
    (tmp_path / "access.jsonl").write_text(json.dumps(old) + "\n" + json.dumps(odd) + "\n" + '{"broken\n',
                                           encoding="utf-8")
    for n in (0, 0, 1):
        assert t1.get(f"/api/mag/{jan}/page/{n}").status_code == 200
    for _ in range(3):
        assert t2.get(f"/api/mag/{jan}/page/2").status_code == 200
    assert t2.get(f"/api/mag/{jan}/page/2").status_code == 429
    assert amy.get(f"/api/mag/{jan}/page/2").status_code == 200

    assert anon.get("/api/access/summary").status_code == 401
    assert amy.get("/api/access/summary").status_code == 403
    r = admin.get("/api/access/summary")
    assert r.status_code == 200
    s = r.json()
    assert s["hours"] == 24 and set(s["users"]) == {"trial", "amy", "odd"}   # 2020 is outside 24h
    t = s["users"]["trial"]
    assert {k: t[k] for k in ("views", "distinct_pages", "ips", "limited")} == {
        "views": 6, "distinct_pages": 3, "ips": 2, "limited": 1}
    assert t["last_seen"].endswith("+00:00")
    assert s["users"]["amy"]["views"] == 1 and s["users"]["amy"]["limited"] == 0
    assert s["mags"][jan] == {"views": 7, "readers": 2, "title": "SAMPLE 2026年1月号", "series": "sample", "open": True}
    assert s["guests"] == {"views": 0, "distinct_pages": 0, "ips": 0, "last_seen": None, "limited": 0,
                           "people": 0, "arrived": 0}
    [lim] = s["recent_limited"]
    assert (lim["user"], lim["ip"], lim["event"], lim["page"]) == ("trial", "198.51.100.2", "limited:data", 2)
    assert admin.get("/api/access/summary?hours=0").json()["hours"] == 1
    assert admin.get("/api/access/summary?hours=999999").json()["hours"] == 24 * 30


def test_access_summary_adds_guests_up(libdir, tmp_path):
    """Guests are one block (how many came in, how many different ones, what they read), not a row each."""
    app, store, clock = guarded_app(libdir, tmp_path)
    Auth(tmp_path / "auth.json").set_guest(True)
    jan, _ = ids(store)
    admin, amy = TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    a, b = TestClient(app, client=("198.51.100.1", 5000)), TestClient(app, client=("198.51.100.2", 5000))
    for g in (a, b):
        assert g.post("/api/guest", headers=GH).status_code == 200
    assert a.get(f"/api/mag/{jan}/page/0").status_code == 200
    assert a.get(f"/api/mag/{jan}/page/1").status_code == 200
    assert amy.get(f"/api/mag/{jan}/page/1").status_code == 200
    s = admin.get("/api/access/summary").json()
    assert set(s["users"]) == {"amy"}                                 # no row per guest
    g = s["guests"]
    assert (g["arrived"], g["people"], g["views"], g["distinct_pages"], g["ips"]) == (2, 2, 2, 2, 2)
    assert s["mags"][jan]["views"] == 3 and s["mags"][jan]["readers"] == 2   # guest a and amy
    for _ in range(4):                                                  # a guest's 429 shows as 「（游客）」
        a.get(f"/api/mag/{jan}/page/2")
    s = admin.get("/api/access/summary").json()
    assert s["guests"]["limited"] == 1 and s["recent_limited"][0]["user"] == "（游客）"


def test_access_summary_account_named_youke():
    """An account called 「游客」 is an account, not part of the guests block."""
    now = guard.utc_now()
    rows = [{"time": now, "user": "游客", "ip": "1.1.1.1", "mag_id": "m", "page": 0, "event": "view"},
            {"time": now, "user": "游客·0123456789ab", "ip": "2.2.2.2", "mag_id": "m", "page": 1, "event": "view"}]
    s = guard.summarize(rows, 24)
    assert set(s["users"]) == {"游客"} and s["users"]["游客"]["views"] == 1
    assert s["guests"]["views"] == 1 and s["guests"]["people"] == 1


def test_reader_behaviour_events(libdir, tmp_path):
    """/api/events: readers and guests only, known events only; /api/analytics: the admin's summary."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    store._q("UPDATE magazines SET pages=10 WHERE id=?", (jan,), commit=True)  # room for 6 pages read
    for n in range(3, 10):
        store.save_page(jan, n, {"page_kind": "article", "blocks": [], "meta": {}}, 0, "m", "v1")
    log = tmp_path / "events.jsonl"
    post = lambda c, events, sid="s1": c.post("/api/events", json={"sid": sid, "events": events})

    session = {"e": "session", "p": {"device": "phone", "browser": "wechat", "app": False, "orient": "portrait",
                                     "mode": "bi", "tap": "sheet", "fs": 1}}
    pages = [{"e": "page", "p": {"mag": jan, "page": n, "ms": 20000}, "ago": 1000 * (60 - n)} for n in range(6)]
    r = post(amy, [session, {"e": "open", "p": {"mag": jan}}, *pages, {"e": "end", "p": {"mag": jan}},
                   {"e": "turn", "p": {"how": "swipe"}}, {"e": "mode", "p": {"to": "zh"}}, {"e": "toc", "p": {"act": "jump"}},
                   {"e": "nope"}, {"e": "page", "p": {"mag": jan, "page": "x"}}, {"e": "turn", "p": {"how": "teleport"}}])
    assert r.status_code == 200 and r.json()["kept"] == 12          # the 3 junk events are dropped
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert {x["user"] for x in lines} == {"amy"} and "ip" not in lines[0]   # no IPs
    times = sorted({x["time"] for x in lines if x["e"] == "page"})
    assert len(times) >= 5                                            # filed when they happened, not all at once
    assert amy.post("/api/events", content="sid=s1", headers={"content-type": "text/plain"}).status_code == 415
    assert post(amy, "not a list").status_code == 400
    assert post(admin, [session]).status_code == 204                 # admins aren't recorded
    assert anon.post("/api/events", json={"sid": "x", "events": []}).status_code == 401
    assert len(log.read_text(encoding="utf-8").splitlines()) == 12

    assert amy.get("/api/analytics").status_code == 403 and anon.get("/api/analytics").status_code == 401
    a = admin.get("/api/analytics?hours=24").json()
    assert a["funnel"] == {"people": 1, "guests": 0, "opened": 1, "read5": 1, "finished": 1, "returned": 0}
    assert a["time"]["median_page_seconds"] == 20 and a["time"]["median_pages"] == 6
    assert a["settings"]["browser"] == {"wechat": 1} and a["settings"]["device"] == {"phone": 1}
    assert a["uses"]["mode"] == 1 and a["uses"]["toc_jump"] == 1 and a["turns"]["swipe"] == 1
    m = a["mags"][jan]
    assert (m["readers"], m["finished"], m["deepest"], m["title"]) == (1, 1, [6], "SAMPLE 2026年1月号")

    # made-up or hidden issue ids are dropped; jumping to the end without reading isn't 「翻到最后」
    _, feb = ids(store)
    r = post(amy, [{"e": "page", "p": {"mag": "made-up", "page": 1, "ms": 5000}},
                   {"e": "page", "p": {"mag": jan, "page": 999999, "ms": 5000}}], sid="s2")
    assert r.json()["kept"] == 0                                      # made-up issue, made-up page
    jumper = TestClient(app)
    Auth(tmp_path / "auth.json").set_user("zoe", "pw-zoe", "reader")
    login(jumper, "zoe")
    post(jumper, [{"e": "page", "p": {"mag": jan, "page": n, "ms": 300}} for n in range(6)]   # flicked through
         + [{"e": "end", "p": {"mag": jan}}], sid="s3")
    a = admin.get("/api/analytics?hours=24").json()
    assert a["funnel"]["finished"] == 1 and a["mags"][jan]["finished"] == 1 and "made-up" not in a["mags"]
    assert a["mags"][jan]["readers"] == 1                             # the flicker read nothing of it
    assert a["funnel"]["read5"] == 1                                  # flicking 6 pages isn't reading them


def test_behaviour_days_are_beijing_days():
    """Two visits one Beijing morning (23:30 and 00:30 UTC) aren't 「隔天又来」; next day's are."""
    from maglens import analytics
    from datetime import datetime, timezone
    now = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
    ev = lambda t, u: {"time": t, "user": u, "sid": "x" + t, "e": "shelf", "p": {}}
    rows = [ev("2026-11-12T23:30:00+00:00", "a"), ev("2026-11-13T00:30:00+00:00", "a"),
            ev("2026-11-13T01:00:00+00:00", "b"), ev("2026-11-14T01:00:00+00:00", "b")]
    assert analytics.summarize(rows, 72, now)["funnel"]["returned"] == 1


def test_shared_trial_account_counts_each_browser(libdir, tmp_path):
    """Strangers on the public trial account are different people; one account's sessions stay its own."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("t", "reader"), ("amy", "reader")])
    jan, _ = ids(store)
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)
    Auth(tmp_path / "auth.json").set_shared("t", True)   # its password is posted publicly
    clients = [TestClient(app) for _ in range(3)]
    for c in clients:
        login(c, "t")
    for i, c in enumerate(clients):
        c.post("/api/events", json={"sid": "same", "vid": f"browser{i}", "events": [{"e": "shelf"}]})
    amy = TestClient(app)
    login(amy, "amy")
    amy.post("/api/events", json={"sid": "same", "events": [{"e": "shelf"}]})
    admin = TestClient(app)
    login(admin, "boss")
    a = admin.get("/api/analytics").json()
    assert a["funnel"]["people"] == 4
    lines = (tmp_path / "access.jsonl")
    assert not lines.exists() or "limited:events" not in lines.read_text(encoding="utf-8")


def test_events_from_guests_and_rate_limit(libdir, tmp_path):
    app, store, clock = guarded_app(libdir, tmp_path)
    app.state.limiter.rules["events"] = [(2, 60)]
    Auth(tmp_path / "auth.json").set_guest(True)
    g = TestClient(app)
    assert g.post("/api/guest", headers=GH).status_code == 200
    ok = lambda: g.post("/api/events", json={"sid": "g", "events": [{"e": "shelf"}]}).status_code
    assert [ok(), ok(), ok()] == [200, 200, 429]
    assert "limited:events" not in (tmp_path / "access.jsonl").read_text(encoding="utf-8") if (tmp_path / "access.jsonl").exists() else True
    a = TestClient(app)
    login(a, "boss")
    assert a.get("/api/analytics").json()["funnel"]["guests"] == 1


def test_summary_recent_limited_is_newest_20():
    from datetime import datetime, timezone
    es = [{"time": f"2026-11-11T00:{i:02d}:00+00:00", "user": "u", "ip": "i", "mag_id": "m", "page": i,
           "event": "limited:img"} for i in range(30)]
    s = guard.summarize(es, 24, now=datetime(2026, 11, 11, 12, tzinfo=timezone.utc))
    assert [e["page"] for e in s["recent_limited"]] == list(range(29, 9, -1))
    assert s["users"]["u"]["limited"] == 30 and s["users"]["u"]["last_seen"] == "2026-11-11T00:29:00+00:00"


def test_limiter_prunes_idle_keys():
    clock = Clock()
    lim = guard.RateLimiter({"img": [(2, 60)], "data": [(2, 3600)]}, clock=clock)
    for i in range(100):
        assert lim.hit([("img", ("u", f"10.0.0.{i}"))]) is None
    assert lim.hit([("data", ("u", "x"))]) is None
    assert len(lim) == 101
    clock.t += 61
    assert lim.hit([("img", ("u", "fresh"))]) is None     # the sweep runs on the next request
    assert len(lim) == 2                                  # idle img keys gone; the hourly one stays
    clock.t += 3600
    lim.hit([("img", ("u", "fresh"))])
    assert len(lim) == 1
    for _ in range(500):                                  # a busy key holds one window's worth at most
        lim.hit([("img", ("u", "busy"))])
        clock.t += 31
    assert len(lim._hits[("img", ("u", "busy"))]) <= 2


# ---------------------------------------------------------------------- reading position (继续阅读)
def test_reading_position_per_account(libdir, tmp_path):
    """Each account keeps its own reading position on the server; only issues it can open come back."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader"), ("bob", "reader"),
                                                   ("trial", "reader")])
    jan, feb = ids(store)                                      # only 1月 is finished
    Auth(tmp_path / "auth.json").set_mags("trial", [jan])
    Auth(tmp_path / "auth.json").set_shared("trial", True)   # its password is posted publicly
    admin, amy, bob, trial, anon = (TestClient(app) for _ in range(5))
    for c, n in ((admin, "boss"), (amy, "amy"), (bob, "bob"), (trial, "trial")):
        login(c, n)
    put = lambda c, **kw: c.put("/api/reading", json={"mag_id": jan, "page": 1, **kw})

    # logged out: nothing
    assert anon.get("/api/reading").status_code == 401
    assert put(anon).status_code == 401

    assert amy.get("/api/reading").json() == {"last": None, "pages": {}}
    r = put(amy, page=2, at="1999-01-01T00:00:00Z")            # the client's clock is ignored
    assert r.status_code == 200 and r.json()["ok"] and not r.json()["at"].startswith("1999")
    st = amy.get("/api/reading").json()
    assert st["last"] == {"mag_id": jan, "page": 2, "at": r.json()["at"]}
    assert st["pages"] == {jan: {"page": 2, "at": r.json()["at"]}}

    # validation, like feedback
    for body, code in (({"page": 1}, 400), ({"mag_id": "", "page": 1}, 400), ({"mag_id": 5, "page": 1}, 400),
                       ({"mag_id": "nope", "page": 1}, 404), ({"mag_id": jan}, 400),
                       ({"mag_id": jan, "page": 3}, 400), ({"mag_id": jan, "page": -1}, 400),
                       ({"mag_id": jan, "page": True}, 400), ({"mag_id": jan, "page": 1.0}, 400),
                       ({"mag_id": jan, "page": "1"}, 400)):
        assert amy.put("/api/reading", json=body).status_code == code, body
    assert amy.get("/api/reading").json()["pages"][jan]["page"] == 2   # rejected writes change nothing

    # unfinished issue: 404 for readers (as if it didn't exist), fine for the admin
    assert put(amy, mag_id=feb).status_code == 404
    assert put(admin, mag_id=feb).status_code == 200
    assert put(admin, page=0).status_code == 200
    st = admin.get("/api/reading").json()
    assert st["last"]["mag_id"] == jan and list(st["pages"]) == [jan, feb]   # newest first

    # accounts never see each other's position
    assert bob.get("/api/reading").json() == {"last": None, "pages": {}}
    assert put(bob, page=0).status_code == 200
    assert amy.get("/api/reading").json()["pages"][jan]["page"] == 2
    assert bob.get("/api/reading").json()["pages"][jan]["page"] == 0

    # a scoped reader: hidden issues are 404, and positions in issues hidden later are left out
    assert put(trial).status_code == 200
    Auth(tmp_path / "auth.json").set_mags("trial", [feb])
    assert put(trial).status_code == 404
    assert trial.get("/api/reading").json() == {"last": None, "pages": {}}
    Auth(tmp_path / "auth.json").set_mags("trial", [jan])
    assert trial.get("/api/reading").json() == {"last": None, "pages": {}}   # shared accounts keep none

    # it survives a restart (a new app on the same data dir), and removing an account forgets it
    cfg = load_config(library_dir=libdir, data_dir=tmp_path, manual=True)
    app2 = create_app(cfg, extract.ManualEngine(cfg))
    amy2, admin2 = TestClient(app2), TestClient(app2)
    login(amy2, "amy"), login(admin2, "boss")
    assert amy2.get("/api/reading").json()["pages"][jan]["page"] == 2
    assert admin2.delete("/api/users/amy").status_code == 200
    add_account(app2, admin2, "amy", "back-again-9")
    amy3 = TestClient(app2)
    assert amy3.post("/api/login", json={"name": "amy", "password": "back-again-9"}).status_code == 200
    assert amy3.get("/api/reading").json() == {"last": None, "pages": {}}
    assert "amy" not in json.loads((tmp_path / "reading.json").read_text(encoding="utf-8"))


def test_reading_without_accounts_is_local_admin(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path)
    jan, _ = ids(store)
    c = TestClient(app)
    assert c.put("/api/reading", json={"mag_id": jan, "page": 1}).status_code == 200
    assert c.get("/api/reading").json()["last"]["page"] == 1
    assert "本机" in json.loads((tmp_path / "reading.json").read_text(encoding="utf-8"))


def test_reading_cap_and_damaged_file(tmp_path):
    from maglens.reading import ReadingState
    rs = ReadingState(tmp_path / "reading.json", max_mags=3)
    for i in range(5):
        rs.put("amy", f"m{i}", i, f"2026-11-11T00:00:0{i}+00:00")
    rs.put("amy", "m2", 9, "2026-11-11T00:00:09+00:00")         # re-reading an issue moves it to the front
    assert list(rs.get("amy")) == ["m2", "m4", "m3"]
    assert rs.get("amy")["m2"]["page"] == 9 and rs.get("bob") == {}
    (tmp_path / "reading.json").write_text("{not json", encoding="utf-8")
    assert rs.get("amy") == {}                                  # a damaged file is set aside, not fatal
    assert (tmp_path / "reading.json.bad").read_text(encoding="utf-8") == "{not json"
    rs.put("amy", "m0", 0, "2026-11-11T00:01:00+00:00")
    assert list(rs.get("amy")) == ["m0"]


def test_reading_concurrent_puts_keep_the_file_whole(libdir, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin")] + [(f"r{i}", "reader") for i in range(4)])
    jan, _ = ids(store)
    clients = []
    for i in range(4):
        c = TestClient(app)
        login(c, f"r{i}")
        clients.append(c)

    def work(i):
        return clients[i % 4].put("/api/reading", json={"mag_id": jan, "page": i % 3}).status_code

    with ThreadPoolExecutor(8) as ex:
        assert set(ex.map(work, range(80))) == {200}
    data = json.loads((tmp_path / "reading.json").read_text(encoding="utf-8"))  # still valid JSON
    assert set(data) == {f"r{i}" for i in range(4)}                  # no account's write was lost
    for c in clients:
        assert c.get("/api/reading").json()["last"]["mag_id"] == jan
    assert not list(tmp_path.glob("reading.json.*.tmp"))        # no temp files left behind


def test_reading_rate_limit(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    clock = Clock()
    app.state.limiter = guard.RateLimiter({**guard.RULES, "reading": [(3, 60)]}, clock=clock)
    amy, boss = TestClient(app), TestClient(app)
    login(amy, "amy"), login(boss, "boss")
    for _ in range(3):
        assert amy.put("/api/reading", json={"mag_id": jan, "page": 0}).status_code == 200
    r = amy.put("/api/reading", json={"mag_id": jan, "page": 1})
    assert r.status_code == 429 and "Retry-After" in r.headers
    assert amy.get("/api/reading").json()["last"]["page"] == 0  # the refused write didn't land
    for _ in range(10):                                           # the admin is never limited
        assert boss.put("/api/reading", json={"mag_id": jan, "page": 0}).status_code == 200
    clock.t += 61
    assert amy.put("/api/reading", json={"mag_id": jan, "page": 1}).status_code == 200
    assert guard.RULES["reading"] == [(60, 60)]


def test_reading_file_errors_fail_soft(libdir, tmp_path, monkeypatch):
    from maglens.reading import ReadingState
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    amy = TestClient(app)
    login(amy, "amy")

    def broken(*a, **k):
        raise PermissionError("nope")
    monkeypatch.setattr(ReadingState, "_load", broken)
    assert amy.get("/api/reading").json() == {"last": None, "pages": {}}
    assert amy.put("/api/reading", json={"mag_id": jan, "page": 0}).status_code == 503


def test_shared_trial_account_keeps_no_server_position(libdir, tmp_path):
    """An issue-limited account is shared by strangers: one visitor's page must not show up for the next."""
    app, store = make_app(libdir, tmp_path, users=[("trial", "reader"), ("amy", "reader")], translate=("1月", "2月"))
    jan, _ = ids(store)
    Auth(tmp_path / "auth.json").set_mags("trial", [jan])
    Auth(tmp_path / "auth.json").set_shared("trial", True)   # its password is posted publicly
    a, b, amy = TestClient(app), TestClient(app), TestClient(app)
    login(a, "trial"), login(b, "trial"), login(amy, "amy")
    r = a.put("/api/reading", json={"mag_id": jan, "page": 2})
    assert r.status_code == 200 and r.json()["saved"] is False
    assert b.get("/api/reading").json() == {"last": None, "pages": {}}
    assert amy.put("/api/reading", json={"mag_id": jan, "page": 1}).status_code == 200   # friends still sync
    assert amy.get("/api/reading").json()["last"]["page"] == 1


def test_news_access_sanitization_and_publish(libdir, tmp_path):
    """Tokyo dispatch (/api/news*): login required (reader, guest, admin may read), strict path checks,
    noindex, rate-limited for readers, no admin/model metadata leaked, and synced by maglens.publish."""
    from PIL import Image
    from maglens import news

    # Build a small sample digest Markdown + local image and import it
    src_dir = tmp_path / "src_digest"
    (src_dir / "assets" / "2026-11-18").mkdir(parents=True)
    Image.new("RGB", (800, 600), (40, 60, 50)).save(src_dir / "assets" / "2026-11-18" / "hero.jpg", "JPEG")
    md = src_dir / "2026-11-18.md"
    md.write_text(
        "# 日潮一手情报简报 · 2026-11-18\n\n"
        "> 模式：AI 提炼 (secret-model)\n\n"
        "## 本期核心风向\n\n"
        "1. **机能冬装迭代**：测试风向。\n\n"
        "## 🔥 重点关注品牌与重磅发售\n\n"
        "* **[Engineered Garments × NANGA](https://mastered.jp/news/demo/)** — Mastered / [FASHIONSNAP](https://www.fashionsnap.com/demo/)\n"
        "  12D 防水透气尼龙羽绒。\n\n"
        "  ![EG](assets/2026-11-18/hero.jpg)\n\n"
        "---\n\n"
        "### 本期数据源健康状态\n\n"
        "- ✅ **Mastered**：抓取 10 条\n",
        encoding="utf-8",
    )

    data_dir = tmp_path / "data"
    imported = news.import_markdown_digest(md, data_dir / "news")
    assert imported["date"] == "2026-11-18" and imported["item_count"] == 1
    first_item = imported["sections"][0]["items"][0]
    assert first_item["sources"] == [
        {"name": "Mastered", "url": "https://mastered.jp/news/demo/"},
        {"name": "FASHIONSNAP", "url": "https://www.fashionsnap.com/demo/"},
    ]
    assert first_item["body"] == "12D 防水透气尼龙羽绒。"
    img_name = first_item["images"][0]
    assert img_name.endswith(".webp") and (data_dir / "news" / "2026-11-18" / img_name).is_file()
    # each picture comes with its width and height (the page shapes the photo frame after the picture)
    assert first_item["sizes"] == [[800, 600]]

    # Importing the issue again with another picture gives that picture another name (browsers keep news
    # pictures for a day: under the old name they would go on showing the old one); the same picture keeps its name
    assert news.import_markdown_digest(md, data_dir / "news")["sections"][0]["items"][0]["images"] == [img_name]
    Image.new("RGB", (600, 900), (200, 30, 30)).save(src_dir / "assets" / "2026-11-18" / "hero.jpg", "JPEG")
    again = news.import_markdown_digest(md, data_dir / "news")["sections"][0]["items"][0]
    assert again["images"] != [img_name] and again["sizes"] == [[600, 900]]
    assert sorted(f.name for f in (data_dir / "news" / "2026-11-18").iterdir()) == sorted(["issue.json", again["images"][0]])
    # A photo stored on its side with a note to turn it (phone photos) is imported turned upright
    turned = Image.Exif()
    turned[0x0112] = 6
    Image.new("RGB", (800, 600), (10, 90, 160)).save(src_dir / "assets" / "2026-11-18" / "hero.jpg", "JPEG", exif=turned)
    assert news.import_markdown_digest(md, data_dir / "news")["sections"][0]["items"][0]["sizes"] == [[600, 800]]
    Image.new("RGB", (800, 600), (40, 60, 50)).save(src_dir / "assets" / "2026-11-18" / "hero.jpg", "JPEG")
    assert news.import_markdown_digest(md, data_dir / "news")["sections"][0]["items"][0]["images"] == [img_name]

    # Inject extra internal/admin fields into issue.json to verify the reader API strips them
    raw_meta = json.loads((data_dir / "news" / "2026-11-18" / "issue.json").read_text(encoding="utf-8"))
    raw_meta["model"] = "secret-model"
    raw_meta["cost"] = 9.99
    # sizes are measured from the files, never taken from what the file says; a picture that is gone has none
    raw_item = raw_meta["sections"][0]["items"][0]
    raw_item["sizes"] = [[1, 1], [2, 2]]
    raw_item["images"] = [img_name, "gone.webp"]
    (data_dir / "news" / "2026-11-18" / "issue.json").write_text(json.dumps(raw_meta), encoding="utf-8")

    app, _ = make_app(libdir, data_dir, users=[("boss", "admin"), ("amy", "reader")])
    Auth(data_dir / "auth.json").set_guest(True)
    anon, amy, boss, guest = (TestClient(app) for _ in range(4))
    login(amy, "amy"), login(boss, "boss")
    assert guest.post("/api/guest", headers={"X-MagLens": "guest"}).status_code == 200

    # Unauthenticated: 401 on every news endpoint
    for p in ("/api/news", "/api/news/2026-11-18", f"/api/news/2026-11-18/img/{img_name}"):
        assert anon.get(p).status_code == 401, p

    # Reader, guest, and admin all get 200 with clean sanitized payload
    for client in (amy, guest, boss):
        r_list = client.get("/api/news")
        assert r_list.status_code == 200 and "noindex" in r_list.headers["x-robots-tag"]
        assert len(r_list.json()["issues"]) == 1 and r_list.json()["issues"][0]["date"] == "2026-11-18"

        r_issue = client.get("/api/news/2026-11-18")
        assert r_issue.status_code == 200
        body = r_issue.json()
        assert "model" not in body and "cost" not in body
        assert body["sections"][0]["kind"] == "drops" and body["trends"][0]["lead"] == "机能冬装迭代"
        item = body["sections"][0]["items"][0]
        assert item["images"] == [img_name] and item["sizes"] == [[800, 600]]

        r_img = client.get(f"/api/news/2026-11-18/img/{img_name}")
        assert r_img.status_code == 200 and r_img.headers["content-type"].startswith("image/")
        assert "private" in r_img.headers["cache-control"]

    # Path traversal and invalid ids/filenames are rejected with 404
    for bad in ("/api/news/2026-01-01", "/api/news/bad-date",
                "/api/news/2026-11-18/img/issue.json", "/api/news/2026-11-18/img/nope.webp"):
        assert amy.get(bad).status_code == 404, bad

    # publish syncs news/ into dist/news/ cleanly
    dist = tmp_path / "dist"
    publish.main(["--dir", str(libdir), "--data-dir", str(data_dir), "--out", str(dist)])
    assert (dist / "news" / "2026-11-18" / "issue.json").is_file()
    assert (dist / "news" / "2026-11-18" / img_name).is_file()
    dist_meta = json.loads((dist / "news" / "2026-11-18" / "issue.json").read_text(encoding="utf-8"))
    assert "model" not in dist_meta and "cost" not in dist_meta
    assert dist_meta["sections"][0]["items"][0]["sizes"] == [[800, 600]]


def test_news_rate_limit(libdir, tmp_path):
    from maglens import news
    data_dir = tmp_path / "data"
    d = data_dir / "news" / "2026-11-18"
    d.mkdir(parents=True)
    (d / "issue.json").write_text(json.dumps({
        "date": "2026-11-18", "title": "日潮速报 · 2026-11-18", "trends": [],
        "sections": [{"id": "s0", "title": "重磅", "kind": "drops",
                      "items": [{"title": "Demo", "url": "https://example.com", "body": "x", "images": []}]}],
    }), encoding="utf-8")
    app, _ = make_app(libdir, data_dir, users=[("boss", "admin"), ("amy", "reader")])
    app.state.limiter = guard.RateLimiter({**guard.RULES, "data": [(2, 60)], "data_account": [(10, 60)]})
    amy, boss = TestClient(app), TestClient(app)
    login(amy, "amy"), login(boss, "boss")
    assert amy.get("/api/news/2026-11-18").status_code == 200
    assert amy.get("/api/news/2026-11-18").status_code == 200
    assert amy.get("/api/news/2026-11-18").status_code == 429
    assert boss.get("/api/news/2026-11-18").status_code == 200
    assert news.valid_date("2026-11-18") and not news.valid_date("../2026-11-18")
    # All Japanese fashion style headings + the drops section map to their dedicated layout kinds
    for heading, expected in (
        ("本周发售 · 活动", "drops"),
        ("都市极简 · 质感静奢", "quiet_craft"),
        ("质感工艺 · 静奢选物", "quiet_craft"),
        ("City Boy · 都市通勤", "city_boy"),
        ("阿美咔叽 · 美式复古 & Ivy", "amekaji_ivy"),
        ("都市机能 · 山系户外", "tech_outdoor"),
        ("东京街头 · 球鞋联名", "street_sneaker"),
        ("先锋设计师 · 时装秀场", "avant_designer"),
    ):
        assert news._section_kind(heading)[0] == expected


def test_wardrobe_access_sanitization_and_publish(libdir, tmp_path):
    """Film wardrobe (/api/wardrobe*): login required (reader, guest, admin may read), strict path checks,
    noindex, no prompt/model/cost/local-path fields leaked, and synced cleanly by maglens.publish."""
    from PIL import Image
    from maglens import wardrobe

    proj = tmp_path / "hand_drawn"
    (proj / "episodes" / "ouatih").mkdir(parents=True)
    stickers = proj / "out" / "ouatih" / "stickers"
    stickers.mkdir(parents=True)
    (proj / "out" / "ouatih" / "raw" / "nano_banana").mkdir(parents=True)
    Image.new("RGBA", (600, 900), (180, 120, 70, 200)).save(stickers / "duo_rick_cliff.png")
    Image.new("RGBA", (320, 900), (140, 80, 50, 255)).save(stickers / "figure_rick.png")
    fig = Image.new("RGBA", (300, 1000), (0, 0, 0, 0))          # a figure whose torso is x 100..220 at chest height
    fig.paste((90, 60, 40, 255), (100, 0, 220, 1000))
    fig.save(stickers / "figure_rick_lancer.png")
    Image.new("RGBA", (300, 320), (160, 90, 45, 255)).save(stickers / "rick_car_coat.png")
    Image.new("RGB", (900, 600), (220, 190, 140)).save(proj / "out" / "ouatih" / "raw" / "nano_banana" / "scene_hills.png")
    (proj / "assets" / "ouatih" / "posters").mkdir(parents=True)
    Image.new("RGB", (400, 600), (200, 150, 90)).save(proj / "assets" / "ouatih" / "posters" / "p1.jpg")
    (proj / "episodes" / "ouatih" / "episode.yaml").write_text(
        "episode_id: ouatih\n"
        "issue_no: VOL.01\n"
        "published_at: '2026-12-04'\n"
        "film:\n"
        "  zh: 好莱坞往事\n"
        "  en: Once Upon a Time in Hollywood\n"
        "  year: 2019\n"
        "  costume_designer: Arianne Phillips\n"
        "cover: duo_rick_cliff\n"
        "hero_scene: hills\n"
        "assets:\n"
        "  scenes:\n"
        "    - id: other\n"
        "      caption: NOT THIS ONE\n"
        "    - id: hills\n"
        "      caption: HOLLYWOOD HILLS\n"
        "mag_tags: [美式休闲, 牛仔, 非法标签]\n"
        "characters:\n"
        "  rick:\n"
        "    name: Rick Dalton\n"
        "    zh_role: 西部片明星\n"
        "    clothing_ref: /secret/local/path.jpg\n"
        "    person_desc: SECRET PERSON PROMPT\n"
        "    actor: 某演员\n"
        "    intro: 过气的西部片明星。\n"
        "    portrait: assets/ouatih/posters/p1.jpg\n"
        "    looks:\n"
        "      - id: musso\n"
        "        figure: figure_rick\n"
        "        label: 焦糖皮夹克\n"
        "        when: 1969 年 2 月 8 日\n"
        "        timecode: '0:12'\n"
        "        outfit_desc: SECRET OUTFIT PROMPT\n"
        "        palette: ['#8B4B2B', 'bad-color']\n"
        "        annotations:\n"
        "          - title: 焦糖色皮夹克\n"
        "            tier: confirmed\n"
        "            anchor: [0.7, 0.3]\n"
        "            note: 四粒包皮扣。\n"
        "            source: https://bamfstyle.com/demo/\n"
        "            sticker: rick_car_coat\n"
        "            sticker_prompt: SECRET STICKER PROMPT\n"
        "          - title: 危险链接测试\n"
        "            tier: unknown_tier\n"
        "            source: javascript:alert(1)\n"
        "            sticker: not_drawn_yet\n"
        "        how_to_wear:\n"
        "          tip: 短款皮夹克叠穿高领。\n"
        "          keywords: [焦糖皮夹克]\n"
        "      - id: lancer\n"
        "        label: 橙色皮西装\n"
        "        annotations:\n"
        "          - title: 芥末黄高领\n"
        "            region: chest\n"
        "            side: left\n"
        "      - id: airport\n"
        "        label: 一身黑（还没画）\n"
        "      - id: party\n"
        "        draft: true\n"
        "        figure: figure_rick\n"
        "  cliff:\n"
        "    name: Cliff Booth\n"
        "    looks:\n"
        "      - id: aloha\n"
        "        label: 没有人物图\n"
        "posters:\n"
        "  - id: duo\n"
        "    file: assets/ouatih/posters/p1.jpg\n"
        "    label: 双人\n"
        "    cast: {rick: musso}\n"
        "    pins: [{item: rick_car_coat, at: [0.3, 0.4]}]\n",
        encoding="utf-8",
    )

    data_dir = tmp_path / "data"
    warnings: list[str] = []
    imported = wardrobe.import_episode(proj / "episodes" / "ouatih", data_dir / "wardrobe", warn=warnings.append)
    assert imported["slug"] == "ouatih" and imported["film"]["zh"] == "好莱坞往事"
    assert imported["mag_tags"] == ["美式休闲", "牛仔"]
    assert imported["scene"]["caption"] == "HOLLYWOOD HILLS"            # the hero scene named, not the first one
    # A look without its figure, a draft and a character left with no look are skipped, and each is reported.
    assert [c["id"] for c in imported["characters"]] == ["rick"]
    looks = imported["characters"][0]["looks"]
    assert [lk["id"] for lk in looks] == ["musso", "lancer"]
    assert any("airport" in w for w in warnings) and any("party" in w for w in warnings)
    assert any("cliff" in w for w in warnings)
    assert not any("not_drawn_yet" in w for w in warnings)     # a poster shows the garments: no drawing needed
    assert looks[0]["when"] == "1969 年 2 月 8 日" and looks[0]["timecode"] == "0:12"
    # A pin given as a body region lands inside the figure's widest run at that height (torso x 100..220).
    x, y = looks[1]["annotations"][0]["anchor"]
    assert y == wardrobe.REGIONS["chest"] and abs(x - (100 + 120 * 0.3) / 300) < 0.01
    cover_name = imported["cover"]
    fig_name = looks[0]["figure"]
    st_name = looks[0]["annotations"][0]["sticker"]
    assert cover_name.endswith(".webp") and fig_name.endswith(".webp") and st_name.endswith(".webp")
    assert looks[0]["annotations"][1]["sticker"] is None
    # Transparent RGBA preserved in exported WebP
    with Image.open(data_dir / "wardrobe" / "ouatih" / cover_name) as im:
        assert im.mode == "RGBA" and im.size == (600, 900)
    # Unsafe source URL stripped; invalid tier normalized; prompts never leave the workspace
    assert looks[0]["annotations"][0]["source_label"] == "BAMF Style"
    assert looks[0]["annotations"][1]["source"] == ""
    assert looks[0]["annotations"][1]["tier"] == "confirmed"
    stored = (data_dir / "wardrobe" / "ouatih" / "episode.json").read_text(encoding="utf-8")
    assert "SECRET" not in stored and "/secret/" not in stored and "assets/ouatih" not in stored
    poster_name = imported["posters"][0]["poster"]
    assert poster_name.startswith("poster_duo_") and imported["posters"][0]["pins"][0]["item"] == 0

    # Inject sensitive/internal fields into episode.json to verify reader API strips them
    raw_meta = json.loads((data_dir / "wardrobe" / "ouatih" / "episode.json").read_text(encoding="utf-8"))
    raw_meta["model"] = "secret-model"
    raw_meta["cost"] = 1.23
    raw_meta["prompt"] = "secret-prompt"
    raw_meta["characters"][0]["clothing_ref"] = "/Users/secret/x.jpg"
    raw_meta["characters"][0]["looks"][0]["outfit_desc"] = "secret-prompt"
    (data_dir / "wardrobe" / "ouatih" / "episode.json").write_text(json.dumps(raw_meta), encoding="utf-8")

    app, _ = make_app(libdir, data_dir, users=[("boss", "admin"), ("amy", "reader")])
    Auth(data_dir / "auth.json").set_guest(True)
    anon, amy, boss, guest = (TestClient(app) for _ in range(4))
    login(amy, "amy"), login(boss, "boss")
    assert guest.post("/api/guest", headers={"X-MagLens": "guest"}).status_code == 200

    for p in ("/api/wardrobe", "/api/wardrobe/ouatih", f"/api/wardrobe/ouatih/img/{cover_name}",
              f"/api/wardrobe/ouatih/img/{poster_name}"):
        assert anon.get(p).status_code == 401, p

    for client in (amy, guest, boss):
        r_list = client.get("/api/wardrobe")
        assert r_list.status_code == 200 and "noindex" in r_list.headers["x-robots-tag"]
        assert len(r_list.json()["episodes"]) == 1 and r_list.json()["episodes"][0]["slug"] == "ouatih"

        r_ep = client.get("/api/wardrobe/ouatih")
        assert r_ep.status_code == 200
        body = r_ep.json()
        assert "model" not in body and "cost" not in body and "prompt" not in body
        assert "clothing_ref" not in body["characters"][0] and "outfit_desc" not in body["characters"][0]["looks"][0]
        assert body["characters"][0]["looks"][0]["palette"] == ["#8B4B2B"]
        listed = r_list.json()["episodes"][0]
        assert listed["look_count"] == 2 and listed["item_count"] == 3

        r_img = client.get(f"/api/wardrobe/ouatih/img/{cover_name}")
        assert r_img.status_code == 200 and r_img.headers["content-type"] == "image/webp"
        assert "private" in r_img.headers["cache-control"]
        # the posters, with their pins, and the person card's own picture (its name only, never the workspace path)
        poster = body["posters"][0]
        assert poster["poster"] == poster_name and poster["pins"][0]["character"] == "rick" and "file" not in poster
        face = body["characters"][0]["portrait"]
        assert body["characters"][0]["intro"] == "过气的西部片明星。" and face.startswith("face_rick")
        assert client.get(f"/api/wardrobe/ouatih/img/{poster_name}").status_code == 200
        assert client.get(f"/api/wardrobe/ouatih/img/{face}").status_code == 200
        assert listed["poster_count"] == 1

    for bad in ("/api/wardrobe/nope", "/api/wardrobe/BAD!",
                "/api/wardrobe/ouatih/img/episode.json", "/api/wardrobe/ouatih/img/nope.webp"):
        assert amy.get(bad).status_code == 404, bad
    assert wardrobe.valid_slug("ouatih") and not wardrobe.valid_slug("../ouatih")

    dist = tmp_path / "dist"
    publish.main(["--dir", str(libdir), "--data-dir", str(data_dir), "--out", str(dist)])
    assert (dist / "wardrobe" / "ouatih" / "episode.json").is_file()
    assert (dist / "wardrobe" / "ouatih" / cover_name).is_file()
    assert (dist / "wardrobe" / "ouatih" / poster_name).is_file()
    assert (dist / "wardrobe" / "ouatih" / imported["posters"][0]["thumb"]).is_file()
    dist_meta = json.loads((dist / "wardrobe" / "ouatih" / "episode.json").read_text(encoding="utf-8"))
    assert "model" not in dist_meta and "prompt" not in dist_meta


def test_wardrobe_failed_import_keeps_episode_and_export_follows_removal(tmp_path):
    """A re-import that does not pass leaves the episode readers have untouched; ids and yaml shapes the site
    cannot use are reported, not dropped in silence; an episode taken away leaves the export, the last one too."""
    import pytest
    from PIL import Image
    from maglens import wardrobe

    proj = tmp_path / "hd"
    ep_dir = proj / "episodes" / "film1"
    ep_dir.mkdir(parents=True)
    stickers = proj / "out" / "film1" / "stickers"
    stickers.mkdir(parents=True)
    Image.new("RGBA", (300, 900), (140, 80, 50, 255)).save(stickers / "figure_ann_day.png")
    head = "film:\n  zh: 某部电影\n"
    look = "    looks:\n      - id: day\n        annotations: [{title: 外套}]\n"
    (ep_dir / "episode.yaml").write_text(head + "characters:\n  ann:\n    name: Ann\n" + look, encoding="utf-8")
    w_dir = tmp_path / "data" / "wardrobe"
    first = wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    fig = first["characters"][0]["looks"][0]["figure"]
    before = (w_dir / "film1" / "episode.json").read_text(encoding="utf-8")

    # The figure has gone missing in the workspace and the look lists no garment: every look is skipped, so
    # nothing is left to show. (A look with garments but no figure is kept: the posters show it.)
    bare = head + "characters:\n  ann:\n    name: Ann\n    looks:\n      - id: day\n"
    (ep_dir / "episode.yaml").write_text(bare, encoding="utf-8")
    (stickers / "figure_ann_day.png").rename(stickers / "moved.png")
    with pytest.raises(ValueError):
        wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    assert (w_dir / "film1" / "episode.json").read_text(encoding="utf-8") == before
    assert (w_dir / "film1" / fig).is_file() and wardrobe.load_episode(w_dir, "film1")
    assert not (w_dir / "film1" / "episode.json.tmp").exists()
    (stickers / "moved.png").rename(stickers / "figure_ann_day.png")

    # Ids the site cannot use, and a character without a name, are reported by name.
    warned: list[str] = []
    (ep_dir / "episode.yaml").write_text(
        head + "characters:\n  ann:\n    name: Ann\n" + look
        + "  Bad Id:\n    name: X\n" + look
        + "  noname:\n" + look
        + "  bob:\n    name: Bob\n    looks:\n      - id: 'Day 2'\n", encoding="utf-8")
    again = wardrobe.import_episode(ep_dir, w_dir, warn=warned.append)
    assert [c["id"] for c in again["characters"]] == ["ann"]
    assert any("Bad Id" in w for w in warned) and any("noname" in w for w in warned)
    assert any("bob 的第 1 套造型" in w for w in warned)

    # A yaml field of the wrong shape stops the import with its name, before anything is written.
    kept = (w_dir / "film1" / "episode.json").read_text(encoding="utf-8")
    for bad in ("film: 某部电影\ncharacters: {}\n", head + "characters: [ann]\n", head + "characters: {}\n"):
        (ep_dir / "episode.yaml").write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    assert (w_dir / "film1" / "episode.json").read_text(encoding="utf-8") == kept
    assert sorted(f.name for f in (w_dir / "film1").iterdir()) == sorted(["episode.json", fig])

    # A picture that cannot be read partway through: the pictures already written for this import go again.
    (ep_dir / "episode.yaml").write_text(head + "cover: cover\ncharacters:\n  ann:\n    name: Ann\n"
                                         "    looks:\n      - id: day\n        annotations: [{title: 外套, sticker: broken}]\n",
                                         encoding="utf-8")
    Image.new("RGBA", (200, 300), (10, 200, 10, 255)).save(stickers / "cover.png")
    (stickers / "broken.png").write_bytes(b"not a png")
    with pytest.raises(OSError):
        wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    assert sorted(f.name for f in (w_dir / "film1").iterdir()) == sorted(["episode.json", fig])
    (ep_dir / "episode.yaml").write_text("film: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="格式不对"):
        wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)

    # Ids that differ only in case are reported; a default figure name keeps the ids as written (film_gen.py).
    Image.new("RGBA", (300, 900), (140, 80, 50, 255)).save(stickers / "figure_Cara_Night.png")
    warned.clear()
    (ep_dir / "episode.yaml").write_text(
        head + "characters:\n  ann:\n    name: Ann\n" + look + "      - id: DAY\n"
        + "  Ann:\n    name: Ann 2\n" + look
        + "  Cara:\n    name: Cara\n    looks:\n      - id: Night\n        annotations: [{title: 裙}]\n",
        encoding="utf-8")
    dup = wardrobe.import_episode(ep_dir, w_dir, warn=warned.append)
    assert [c["id"] for c in dup["characters"]] == ["ann", "cara"] and len(dup["characters"][0]["looks"]) == 1
    assert any("ann/DAY" in w for w in warned) and any(w.startswith("Ann：") for w in warned)

    # A folder whose episode.json does not pass any more: a failed import leaves the files that were there.
    on_disk = sorted(f.name for f in (w_dir / "film1").iterdir())
    good = (w_dir / "film1" / "episode.json").read_text(encoding="utf-8")
    (w_dir / "film1" / "episode.json").write_text('{"film": {}}', encoding="utf-8")
    (stickers / "figure_ann_day.png").rename(stickers / "moved.png")
    Image.new("RGBA", (200, 300), (200, 10, 10, 255)).save(stickers / "cover.png")   # a picture not there yet
    (ep_dir / "episode.yaml").write_text(bare.replace("characters:", "cover: cover\ncharacters:"), encoding="utf-8")
    with pytest.raises(ValueError):
        wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    assert sorted(f.name for f in (w_dir / "film1").iterdir()) == on_disk
    (stickers / "moved.png").rename(stickers / "figure_ann_day.png")
    (w_dir / "film1" / "episode.json").write_text(good, encoding="utf-8")

    # A character key yaml reads as a number is reported, not looked up under another name.
    warned.clear()
    (ep_dir / "episode.yaml").write_text(head + "characters:\n  ann:\n    name: Ann\n" + look
                                         + "      - id: 007\n  007:\n    name: Bond\n" + look, encoding="utf-8")
    wardrobe.import_episode(ep_dir, w_dir, warn=warned.append)
    assert sum("加上引号" in w for w in warned) == 2

    # A first import that does not pass leaves nothing behind.
    other = proj / "episodes" / "film2"
    other.mkdir()
    (other / "episode.yaml").write_text(bare, encoding="utf-8")
    with pytest.raises(ValueError):
        wardrobe.import_episode(other, w_dir, warn=lambda m: None)
    assert not (w_dir / "film2").exists()
    with pytest.raises(ValueError):                    # into a data dir with no wardrobe yet: none is left
        wardrobe.import_episode(other, tmp_path / "fresh" / "wardrobe", warn=lambda m: None)
    assert not (tmp_path / "fresh" / "wardrobe").exists()

    # Export: the episode is copied; once it is taken away from the data dir, it leaves the export too.
    dist = tmp_path / "dist" / "wardrobe"
    assert wardrobe.sync_wardrobe(w_dir, dist)[0] == 1 and (dist / "film1" / "episode.json").is_file()
    import shutil
    shutil.rmtree(w_dir / "film1")
    assert wardrobe.sync_wardrobe(w_dir, dist) == (0, 0)
    assert not (dist / "film1").exists()
    # No wardrobe folder at all (a wrong --data-dir): the export is left as it is, as for news.
    (dist / "film1").mkdir()
    (dist / "film1" / "episode.json").write_text("{}", encoding="utf-8")
    shutil.rmtree(w_dir)
    assert wardrobe.sync_wardrobe(w_dir, dist) == (0, 0) and (dist / "film1" / "episode.json").is_file()


def test_wardrobe_rate_limit(libdir, tmp_path):
    data_dir = tmp_path / "data"
    d = data_dir / "wardrobe" / "ouatih"
    d.mkdir(parents=True)
    (d / "episode.json").write_text(json.dumps({
        "slug": "ouatih", "issue_no": "VOL.01", "film": {"zh": "好莱坞往事"},
        "characters": [{"id": "rick", "name": "Rick", "looks": [{"id": "musso", "annotations": [{"title": "夹克"}]}]}],
    }), encoding="utf-8")
    app, _ = make_app(libdir, data_dir, users=[("boss", "admin"), ("amy", "reader")])
    app.state.limiter = guard.RateLimiter({**guard.RULES, "data": [(2, 60)], "data_account": [(10, 60)]})
    amy, boss = TestClient(app), TestClient(app)
    login(amy, "amy"), login(boss, "boss")
    assert amy.get("/api/wardrobe/ouatih").status_code == 200
    assert amy.get("/api/wardrobe/ouatih").status_code == 200
    assert amy.get("/api/wardrobe/ouatih").status_code == 429
    assert boss.get("/api/wardrobe/ouatih").status_code == 200


# ---------------------------------------------------------------------------- passwords stay with their owner
def test_set_password_links(libdir, tmp_path):
    """A one-time link sets the password: only from our own page, only once, only while it is new; a newer link
    replaces an older one; auth.json keeps its hash, never the link itself."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin, c = TestClient(app), TestClient(app)
    login(admin, "boss")
    tok = admin.post("/api/users", json={"name": "lily"}).json()["link"]["token"]
    text = (tmp_path / "auth.json").read_text(encoding="utf-8")
    assert tok not in text and hashlib.sha256(tok.encode()).hexdigest() in text

    body = {"token": tok, "password": "secret-123"}
    assert c.post("/api/setup", json=body).status_code == 403                       # no header: not our page
    assert c.post("/api/setup", json=body, headers={**SH, "sec-fetch-site": "cross-site"}).status_code == 403
    assert c.post("/api/setup", json=body, headers={**SH, "origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/setup/check", json={"token": tok}).status_code == 403
    for t in (None, 5, "", "x" * 19, "x" * 65, tok[:-1] + ("A" if tok[-1] != "A" else "B")):
        assert c.post("/api/setup/check", headers=SH, json={"token": t}).status_code == 400, t
    assert c.post("/api/setup", headers=SH, json={"token": tok}).status_code == 400   # no password
    assert c.post("/api/setup", headers=SH, json={"token": tok, "password": "1234567"}).status_code == 400  # 7: too short

    # a newer link (a reset before the first was used) replaces the older one
    tok2 = admin.post("/api/users/lily/password").json()["link"]["token"]
    assert c.post("/api/setup/check", headers=SH, json={"token": tok}).status_code == 400
    # an expired link
    a = Auth(tmp_path / "auth.json")
    a._commit(lambda: a.users["lily"]["setup"].update(expires=int(time.time()) - 1))
    assert c.post("/api/setup/check", headers=SH, json={"token": tok2}).status_code == 400
    row = next(u for u in admin.get("/api/users").json()["users"] if u["name"] == "lily")
    assert row["pending"] is True and row["link_expires"] < time.time()               # the page says: make a new one

    # a guest who opens a link becomes that account (any session the browser had is replaced)
    tok3 = admin.post("/api/users/lily/password").json()["link"]["token"]
    app.state.auth.set_guest(True)
    g = TestClient(app)
    assert g.post("/api/guest", headers=GH).status_code == 200
    jan, _ = ids(app.state.store)
    assert g.put("/api/reading", json={"mag_id": jan, "page": 1}).status_code == 200
    assert g.post("/api/setup", headers=SH, json={"token": tok3, "password": "secret-123"}).json()["user"]["name"] == "lily"
    assert g.get("/api/me").json()["user"]["name"] == "lily"
    assert "setup" not in Auth(tmp_path / "auth.json").users["lily"]
    assert g.get("/api/reading").json()["pages"][jan]["page"] == 1           # the guest's place came along

    # an admin who sets their password with a link is not recorded (数据 never counts admins)
    tok5 = admin.post("/api/users", json={"name": "boss2", "role": "admin"}).json()["link"]["token"]
    assert TestClient(app).post("/api/setup", headers=SH, json={"token": tok5, "password": "secret-123"}).status_code == 200
    users_logged = {json.loads(x)["user"] for x in (tmp_path / "access.jsonl").read_text(encoding="utf-8").splitlines()}
    assert "lily" in users_logged and "boss2" not in users_logged

    # an account removed before its link was used
    tok4 = admin.post("/api/users", json={"name": "gone"}).json()["link"]["token"]
    admin.delete("/api/users/gone")
    assert c.post("/api/setup", headers=SH, json={"token": tok4, "password": "secret-123"}).status_code == 400

    # flooding: every check and every try counts, per IP
    app.state.limiter.rules["setup_try_ip"] = [(2, 3600)]
    app.state.limiter._hits.clear()
    other = TestClient(app, client=("198.51.100.9", 5000))
    codes = [other.post("/api/setup/check", headers=SH, json={"token": "y" * 32}).status_code for _ in range(3)]
    assert codes == [400, 400, 429]


def test_owner_changes_their_password(twolib, tmp_path):
    """Logged in, knowing the old password: other devices are logged out, this one stays in. Not on an account
    that is handed around, not for guests; a wrong old password counts like a failed login."""
    app, _ = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader"), ("t", "reader")])
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)    # the public trial account
    Auth(tmp_path / "auth.json").set_shared("t", True)   # its password is posted publicly
    amy, amy_phone, t, anon = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    login(amy, "amy"), login(amy_phone, "amy"), login(t, "t")
    PH = {"x-maglens": "password"}
    change = lambda c, old, new, h=PH: c.post("/api/me/password", headers=h, json={"old": old, "new": new})

    assert change(anon, "pw-amy", "brand-new-9").status_code == 401
    assert change(amy, "pw-amy", "brand-new-9", {}).status_code == 403                  # not from our page
    assert change(amy, "pw-amy", "brand-new-9", {**PH, "origin": "https://evil.example"}).status_code == 403
    assert change(t, "pw-t", "brand-new-9").status_code == 403                          # many people share it
    r = change(amy, "wrong-one", "brand-new-9")
    assert r.status_code == 401 and r.json()["detail"] == "当前密码不对"
    assert change(amy, "pw-amy", "short").status_code == 400                            # too short
    assert change(amy, "pw-amy", "pw-amy").status_code == 400
    assert change(amy, "pw-amy", "brand-new-9").status_code == 200
    assert amy.get("/api/library").status_code == 200                                  # still in here
    assert amy_phone.get("/api/library").status_code == 401                             # the other device is out
    assert TestClient(app).post("/api/login", json={"name": "amy", "password": "pw-amy"}).status_code == 401
    assert TestClient(app).post("/api/login", json={"name": "amy", "password": "brand-new-9"}).status_code == 200

    app.state.auth.set_guest(True)
    g = TestClient(app)
    g.post("/api/guest", headers=GH)
    assert change(g, "x", "brand-new-9").status_code == 403
    # someone who signed up with a code: their own account even as a trial reader
    code = TestClient(app)
    login(code, "boss")
    k = code.post("/api/invites", json={"max": 1, "days": 1}).json()["new"]
    lily = TestClient(app)
    assert lily.post("/api/register", headers=RH, json={"code": k, "name": "lily", "password": "secret-123"}).status_code == 200
    assert change(lily, "secret-123", "another-456").status_code == 200

    # wrong old passwords add up with failed logins from the same IP
    app.state.limiter.rules["login_fail_ip"] = [(3, 900)]
    app.state.limiter._hits.clear()
    assert [change(amy, "nope-nope", "brand-new-8").status_code for _ in range(3)] == [401, 401, 401]
    assert change(amy, "brand-new-9", "brand-new-8").status_code == 429


def test_login_limits_per_account_across_addresses(libdir, tmp_path):
    """Many addresses can't take turns guessing one account, but one address (or a few) can't lock it either.
    A locked account stops only new devices: its sessions keep working and a browser it logged in on with its
    current password still gets in, while that browser's wrong guesses still count against its IP. The public
    trial account is never locked. Logging in right doesn't wipe an IP's mistakes, made-up names take no memory."""
    app, _ = make_app(libdir, tmp_path, users=[("amy", "reader"), ("bob", "reader"), ("t", "reader")])
    Auth(tmp_path / "auth.json").set_mags("t", None, trial=True)
    Auth(tmp_path / "auth.json").set_shared("t", True)   # its password is posted publicly
    app.state.limiter.rules.update({"login_fail_ip": [(3, 900)], "login_fail_pair": [(2, 3600)],
                                    "login_fail_account": [(4, 3600)]})
    try_ = lambda ip, name, pw: TestClient(app, client=(ip, 5000)).post(
        "/api/login", json={"name": name, "password": pw}).status_code
    me, laptop = TestClient(app, client=("198.51.100.1", 5000)), TestClient(app, client=("198.51.100.2", 5000))
    login(me, "amy"), login(laptop, "amy")
    assert "maglens_known" in laptop.cookies and "amy" not in laptop.cookies["maglens_known"]   # tags, not names
    laptop.post("/api/logout")
    assert [try_("203.0.113.1", "amy", "x") for _ in range(3)] == [401, 401, 401]
    assert try_("203.0.113.9", "amy", "pw-amy") == 200                       # one address can't lock it
    assert [try_("203.0.113.2", "amy", "x") for _ in range(2)] == [401, 401]
    r = TestClient(app, client=("203.0.113.10", 5000)).post("/api/login", json={"name": "amy", "password": "pw-amy"})
    assert r.status_code == 429 and "这个账号" in r.json()["detail"] and int(r.headers["retry-after"]) > 0
    assert me.get("/api/library").status_code == 200                         # a live session keeps reading
    assert laptop.post("/api/login", json={"name": "amy", "password": "pw-amy"}).status_code == 200  # a known device
    forged = TestClient(app, client=("203.0.113.11", 5000))
    forged.cookies.set("maglens_known", laptop.cookies["maglens_known"][:-2] + "AA")
    assert forged.post("/api/login", json={"name": "amy", "password": "pw-amy"}).status_code == 429
    # a known device's wrong guesses still count against its IP, even with the account's count full
    assert [laptop.post("/api/login", json={"name": "amy", "password": "x"}).status_code for _ in range(4)] == [401] * 3 + [429]
    assert laptop.post("/api/login", json={"name": "amy", "password": "pw-amy"}).status_code == 429
    assert try_("203.0.113.12", "bob", "pw-bob") == 200                      # another account is not affected
    # a new password forgets the browsers that knew the old one
    assert me.post("/api/me/password", headers={"x-maglens": "password"},       # from the logged-in browser
                   json={"old": "pw-amy", "new": "brand-new-9"}).status_code == 200
    me.post("/api/logout")
    assert me.post("/api/login", json={"name": "amy", "password": "brand-new-9"}).status_code == 200  # (re-tagged)
    other = TestClient(app, client=("198.51.100.4", 5000))
    other.cookies.set("maglens_known", laptop.cookies["maglens_known"])        # knew only the old password
    assert other.post("/api/login", json={"name": "amy", "password": "brand-new-9"}).status_code == 429
    # the public trial account: its password is posted, so guessing it is no threat and it is never locked
    for ip in ("203.0.113.20", "203.0.113.21", "203.0.113.22"):
        assert [try_(ip, "t", "x") for _ in range(2)] == [401, 401]
    assert try_("203.0.113.23", "t", "pw-t") == 200
    # an IP's mistakes stay counted after it logs in right
    assert [try_("203.0.113.30", "bob", "x"), try_("203.0.113.30", "bob", "x")] == [401, 401]
    assert try_("203.0.113.30", "bob", "pw-bob") == 200
    assert try_("203.0.113.30", "bob", "x") == 401
    assert try_("203.0.113.30", "bob", "pw-bob") == 429
    # names that can't be accounts: refused like any wrong password, but never kept per account
    for i, name in enumerate(("x" * 100_000, "a b", "nobody")):
        assert try_(f"203.0.113.{40 + i}", name, "x") == 401
    kept = {k[1][0] for k in app.state.limiter._hits if k[0] in ("login_fail_account", "login_fail_pair")}
    assert kept == {"amy", "bob", "nobody"}                                  # (not t: shared, not counted)


def test_a_failed_login_costs_the_same_whatever_the_name(tmp_path, monkeypatch):
    """One scrypt for a wrong password, an unknown name, or an account still waiting for its link: the time a
    failed login takes says nothing about whether the name exists."""
    from maglens import auth as auth_mod
    a = Auth(tmp_path / "auth.json")
    a.set_user("amy", "pw-amy-123", "reader")
    a.add_pending("lily", "reader")
    a.check_login("warm", "up")                                   # the stand-in hash is made once
    calls = []
    real = auth_mod._scrypt
    monkeypatch.setattr(auth_mod, "_scrypt", lambda *x: calls.append(1) or real(*x))
    for name, pw in (("amy", "wrong"), ("nobody", "wrong"), ("lily", "wrong"), ("lily", "")):
        calls.clear()
        assert a.check_login(name, pw) is None
        assert len(calls) == 1, name
    assert a.check_login("amy", "pw-amy-123") == {"name": "amy", "role": "reader"}


def test_no_password_hash_or_link_leaves_the_server(twolib, tmp_path):
    """Whatever the admin's page or anyone else gets: no hash, no stored link hash."""
    app, _ = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin, amy = TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    admin.post("/api/users", json={"name": "lily"})
    k = admin.post("/api/invites", json={"max": 3, "days": 1}).json()["new"]
    new = TestClient(app)
    answers = [new.post("/api/register", headers=RH, json={"code": k, "name": "mia", "password": "secret-123"}).text,
               admin.get("/api/users").text, admin.get("/api/users/activity").text, admin.get("/api/me").text,
               amy.get("/api/me").text, admin.post("/api/login", json={"name": "boss", "password": "pw-boss"}).text,
               admin.get("/api/access/summary?hours=24").text, admin.get("/api/analytics").text]
    stored = Auth(tmp_path / "auth.json")
    secrets_ = [u["hash"] for u in stored.users.values()] + [u["setup"]["hash"] for u in stored.users.values() if "setup" in u]
    for text in answers:
        assert "scrypt" not in text and '"hash"' not in text and '"setup"' not in text
        assert not any(s in text for s in secrets_)


def test_admin_pages_only_for_the_admin(libdir, tmp_path):
    """用户 / 数据 are pages of their own: readers and guests don't get them or their script (sent to the shelf),
    logged-out visitors go to the login page. Any letter case."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    app.state.auth.set_guest(True)
    g = TestClient(app)
    g.post("/api/guest", headers=GH)
    for path in ("/admin.html", "/admin.js", "/admin.css", "/ADMIN.HTML", "/Admin.js", "http://testserver//admin.html",
                 "/admin.html/", "http://testserver///admin.js", "/admin.css//"):   # the static files serve all of these
        for c in (amy, g):
            r = c.get(path, follow_redirects=False)
            assert r.status_code == 303 and r.headers["location"] == "/", (path, r.status_code)
            assert "noindex" in r.headers["x-robots-tag"]
        r = anon.get(path, follow_redirects=False)
        back = "#next=admin" if "html" in path.lower() else ""                # login.js goes back to the page
        assert r.status_code == 303 and r.headers["location"] == "/login.html" + back, (path, r.headers["location"])
        assert amy.head(path, follow_redirects=False).status_code == 303
    for path in ("/admin.html", "/admin.js", "/admin.css"):
        r = admin.get(path)
        assert r.status_code == 200 and "noindex" in r.headers["x-robots-tag"], path
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    for gone in ('id="users"', 'id="acdlg"', 'id="inv-list"', "/api/users", "/api/invites", "/api/access/summary",
                 "/api/analytics"):
        assert gone not in index and gone not in app_js, gone   # the reader's page carries no admin tools


def test_a_codes_accounts_change_scope_together(twolib, tmp_path):
    """「先暂时给全部」 is over: everyone who came with a code, and whoever still comes, becomes a trial reader
    in one go (and back). Admins and other accounts stay as they are."""
    app, store = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader")], translate=("1月", "2月"))
    admin, amy = TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    k = admin.post("/api/invites", json={"max": 5, "days": 7, "trial": False}).json()["new"]
    other = admin.post("/api/invites", json={"max": 5, "days": 7, "trial": False}).json()["new"]
    sign = lambda name, code, ip="testclient": TestClient(app, client=(ip, 50000)).post(
        "/api/register", headers=RH, json={"code": code, "name": name, "password": "secret-123"})
    lily, mia, zoe = TestClient(app), sign("mia", k), sign("zoe", other)
    assert lily.post("/api/register", headers=RH, json={"code": k, "name": "lily", "password": "secret-123"}).status_code == 200
    assert mia.status_code == 200 and zoe.status_code == 200
    admin.post("/api/users/mia/role", json={"role": "admin"})                   # made an admin since: stays one
    shelf = lambda c: {m["id"] for m in c.get("/api/library").json()["magazines"]}
    everything = shelf(amy)
    assert shelf(lily) == everything

    assert amy.post(f"/api/invites/{k}/scope", json={"trial": True}).status_code == 403
    assert admin.post("/api/invites/NOPE1234/scope", json={"trial": True}).status_code == 404
    assert admin.post(f"/api/invites/{k}/scope", json={"trial": "yes"}).status_code == 422
    kim = TestClient(app, client=("198.51.100.41", 50000))                   # (3 sign-ups a day per network)
    assert kim.post("/api/register", headers=RH, json={"code": k, "name": "kim", "password": "secret-123"}).status_code == 200
    jan_only = next(m["id"] for m in store.magazines() if m["title"] == "SAMPLE 2026年1月号")
    r = admin.post("/api/users/kim/mags", json={"mags": [jan_only]})            # changed by hand: left alone
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/invites/{k.lower()}/scope", json={"trial": True})
    assert r.status_code == 200 and r.json()["changed"] == ["lily"] and r.json()["kept"] == ["kim"]
    assert shelf(kim) == {jan_only}
    by = {u["name"]: u for u in r.json()["users"]}
    assert by["lily"].get("trial") is True and by["mia"]["role"] == "admin" and "trial" not in by["zoe"]
    assert "trial" not in by["amy"] and next(i for i in r.json()["invites"] if i["code"] == k)["trial"] is True
    assert shelf(lily) < everything                                           # the live session follows
    assert sign("nina", k, "198.51.100.40").status_code == 200   # (3 sign-ups a day per network) and Auth(tmp_path / "auth.json").users["nina"].get("trial") is True
    r = admin.post(f"/api/invites/{k}/scope", json={"trial": False})
    assert r.json()["changed"] == ["lily", "nina"] and r.json()["kept"] == ["kim"] and shelf(lily) == everything


def test_account_activity_for_the_admin(libdir, tmp_path):
    """用户 page: last seen, pages this week, and when they signed up (from the access log); no guests."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    admin, amy = TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    for n in (0, 1, 1):
        assert amy.get(f"/api/mag/{jan}/page/{n}").status_code == 200
    k = admin.post("/api/invites", json={"max": 2, "days": 1}).json()["new"]
    assert TestClient(app).post("/api/register", headers=RH,
                                json={"code": k, "name": "lily", "password": "secret-123"}).status_code == 200
    old = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat(timespec="seconds")
    with (tmp_path / "access.jsonl").open("a", encoding="utf-8") as f:   # long ago: seen, but not this week
        f.write(json.dumps({"time": old, "user": "amy", "ip": "x", "mag_id": jan, "page": 2, "event": "view"}) + "\n")
        f.write(json.dumps({"time": old, "user": "游客·0123456789ab", "ip": "x", "mag_id": jan, "page": 2, "event": "view"}) + "\n")
        f.write("not json\n")
    a = admin.get("/api/users/activity").json()["users"]
    assert set(a) == {"amy", "lily"}
    assert a["amy"]["views"] == 3 and a["amy"]["last_seen"] > old and a["amy"]["joined"] is None
    assert a["lily"]["joined"] is not None and a["lily"]["views"] == 0
    s = admin.get("/api/access/summary?hours=24").json()["signups"]
    assert s["total"] == 1 and sum(s["days"].values()) == 1


def test_account_edits_with_an_unreadable_auth_file_are_503(libdir, tmp_path, monkeypatch):
    from maglens.auth import AuthFileError
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin = TestClient(app)
    login(admin, "boss")
    k = admin.post("/api/invites", json={"max": 2, "days": 1}).json()["new"]

    def broken(*_a, **_k):
        raise AuthFileError("auth.json 读取失败，没有保存：先修好它")
    monkeypatch.setattr(app.state.auth, "_commit", broken)   # it broke between the handler's check and the save
    for r in (admin.post("/api/users", json={"name": "lily"}), admin.post("/api/users/amy/password"),
              admin.post(f"/api/invites/{k}/scope", json={"trial": False})):
        assert r.status_code == 503 and "auth.json" in r.json()["detail"]


def test_password_rule_is_only_a_minimum_length():
    """The user (2026-12-01): 「对密码规则不用限制太严」 -- at least 8 characters, nothing more."""
    from maglens.auth import weak_password
    for pw in ("", "short", "1234567", "猫猫和狗狗都爱读"[:7]):
        assert weak_password(pw) == "密码至少 8 位", pw
    for pw in ("12345678", "woaini1314", "lily-2026", "aaaaaaaa", "猫猫和狗狗都爱读"):
        assert weak_password(pw) is None, pw


def test_setup_and_created_in_auth_json(tmp_path):
    f = tmp_path / "auth.json"
    a = Auth(f)
    a.set_user("boss", "pw-boss-123", "admin")
    tok = a.add_pending("lily", "reader", trial=True)
    b = Auth(f)                                                   # read back
    assert b.users["lily"]["created"] > 0 and b.users["lily"]["setup"]["expires"] > time.time()
    assert b.setup_account(tok)["name"] == "lily" and b.check_login("lily", "") is None
    raw = json.loads(f.read_text(encoding="utf-8"))
    for bad in ({"hash": 1, "expires": 1}, {"hash": "x"}, "x", {"hash": "x", "expires": True}):
        u = next(u for u in raw["users"] if u["name"] == "lily")
        u["setup"] = bad
        f.write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(ValueError):
            Auth(f)
    u["setup"], u["created"] = {"hash": "x", "expires": 1}, "yesterday"
    f.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError):
        Auth(f)


def test_login_tries_sent_together_are_all_counted(libdir, tmp_path, monkeypatch):
    """A burst sent at once can't slip past the failure count by more than the tries allowed in flight; a burst of
    right passwords (many people behind one carrier address) is never refused, and right ones never add up."""
    from concurrent.futures import ThreadPoolExecutor
    from maglens import auth as auth_mod
    app, _ = make_app(libdir, tmp_path, users=[("amy", "reader"), ("t", "reader")])
    Auth(tmp_path / "auth.json").set_shared("t", True)
    app.state.limiter.rules.update({"login_fail_ip": [(3, 900)]})
    app.state.login_in_flight = 4
    real = auth_mod._scrypt
    monkeypatch.setattr(auth_mod, "_scrypt", lambda *a: (time.sleep(0.15), real(*a))[1])   # make them overlap
    post = lambda name, pw: TestClient(app).post("/api/login", json={"name": name, "password": pw}).status_code
    with ThreadPoolExecutor(12) as ex:
        codes = list(ex.map(lambda _: post("amy", "nope"), range(12)))
    assert 1 <= codes.count(401) <= 3 + 4 and codes.count(401) + codes.count(429) == 12
    app.state.limiter._hits.clear()
    with ThreadPoolExecutor(4) as ex:                                       # the public trial, all at once
        assert list(ex.map(lambda _: post("t", "pw-t"), range(4))) == [200] * 4
    for _ in range(5):
        login(TestClient(app), "amy")
    assert [post("amy", "nope") for _ in range(4)] == [401, 401, 401, 429]


def test_names_made_of_dots_are_refused(libdir, tmp_path):
    """"." and ".." would become other paths in /api/users/<name>/…, so the 用户 page couldn't manage them."""
    from maglens.auth import name_ok
    assert not name_ok(".") and not name_ok("..") and not name_ok("...") and name_ok("a.b") and name_ok(".a")
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin")])
    admin = TestClient(app)
    login(admin, "boss")
    assert admin.post("/api/users", json={"name": ".."}).status_code == 400
    k = admin.post("/api/invites", json={"max": 2, "days": 1}).json()["new"]
    r = TestClient(app).post("/api/register", headers=RH, json={"code": k, "name": ".", "password": "secret-123"})
    assert r.status_code == 400


def test_a_reset_link_keeps_the_accounts_own_reading_place(libdir, tmp_path):
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    admin, amy = TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    assert amy.put("/api/reading", json={"mag_id": jan, "page": 2}).status_code == 200
    tok = admin.post("/api/users/amy/password").json()["link"]["token"]
    app.state.auth.set_guest(True)
    g = TestClient(app)
    g.post("/api/guest", headers=GH)
    assert g.put("/api/reading", json={"mag_id": jan, "page": 0}).status_code == 200
    assert g.post("/api/setup", headers=SH, json={"token": tok, "password": "secret-123"}).status_code == 200
    assert g.get("/api/reading").json()["pages"][jan]["page"] == 2      # hers, not the guest's


def test_activity_of_a_reused_name_and_where_the_log_starts(libdir, tmp_path):
    """A new account with a removed one's name doesn't inherit its lines; the summary says when the log starts
    if that is inside the range asked for."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("mia", "reader")])
    jan, _ = ids(store)
    admin, anon = TestClient(app), TestClient(app)
    login(admin, "boss")
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
    with (tmp_path / "access.jsonl").open("a", encoding="utf-8") as f:
        for _ in range(5):
            f.write(json.dumps({"time": old, "user": "mia", "ip": "x", "mag_id": jan, "page": 0, "event": "view"}) + "\n")
    a = Auth(tmp_path / "auth.json")
    assert "mia" not in admin.get("/api/users/activity").json()["users"]   # made just now: those lines aren't hers
    a._commit(lambda: a.users["mia"].pop("created"))                       # an account from before it was kept
    assert admin.get("/api/users/activity").json()["users"]["mia"]["views"] == 5
    admin.delete("/api/users/mia")
    admin.post("/api/users", json={"name": "mia"})
    assert "mia" not in admin.get("/api/users/activity").json()["users"]
    since = admin.get("/api/access/summary?hours=720").json()["since"]
    assert since == old
    assert admin.get("/api/access/summary?hours=24").json()["since"] is None    # the log reaches back further
    # logged out: neither of the new admin endpoints
    assert anon.get("/api/users/activity").status_code == 401
    k = admin.post("/api/invites", json={"max": 2, "days": 1}).json()["new"]
    assert anon.post(f"/api/invites/{k}/scope", json={"trial": True}).status_code == 401


def test_shared_accounts_are_marked_by_the_admin(twolib, tmp_path):
    """Handed around (password posted) is what the admin says, not a guess from the scope: a 试读 account made for
    one friend is that friend's own. Accounts from before the flag keep the old rule."""
    app, _ = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    row = lambda r, n: next(u for u in r.json()["users"] if u["name"] == n)
    r = add_account(app, admin, "xm", "xm-secret-9", trial=True)               # a friend on the trial: their own
    assert "shared" not in row(r, "xm")
    xm = TestClient(app)
    assert xm.post("/api/login", json={"name": "xm", "password": "xm-secret-9"}).status_code == 200
    assert xm.post("/api/me/password", headers={"x-maglens": "password"},
                   json={"old": "xm-secret-9", "new": "xm-other-77"}).status_code == 200
    r = admin.post("/api/users", json={"name": "pub", "trial": True, "shared": True})
    assert row(r, "pub")["shared"] is True
    assert amy.post("/api/users/xm/shared", json={"shared": True}).status_code == 403
    assert anon.post("/api/users/xm/shared", json={"shared": True}).status_code == 401
    assert admin.post("/api/users/xm/shared", json={"shared": "yes"}).status_code == 422
    assert admin.post("/api/users/boss/shared", json={"shared": True}).status_code == 400   # an admin: never
    assert row(admin.post("/api/users/xm/shared", json={"shared": True}), "xm")["shared"] is True
    assert xm.get("/api/me").json()["user"]["shared"] is True                  # the live session follows
    k = admin.post("/api/invites", json={"max": 2, "days": 1}).json()["new"]
    assert TestClient(app).post("/api/register", headers=RH,
                                json={"code": k, "name": "lily", "password": "secret-123"}).status_code == 200
    assert admin.post("/api/users/lily/shared", json={"shared": True}).status_code == 400   # signed up: their own
    # an account from before the flag (no "created"): admin-made and limited = handed around, as it was
    a = Auth(tmp_path / "auth.json")
    a.set_mags("amy", None, trial=True)
    assert "shared" not in Auth.public(a.users["amy"])
    a._commit(lambda: a.users["amy"].pop("created"))
    assert Auth.public(Auth(tmp_path / "auth.json").users["amy"])["shared"] is True
    a.set_shared("amy", False)                                                  # and the admin can say otherwise
    assert "shared" not in Auth.public(Auth(tmp_path / "auth.json").users["amy"])
    # an old code saved without "trial" is a trial code, and the 用户 page is told so
    raw = json.loads((tmp_path / "auth.json").read_text(encoding="utf-8"))
    raw["invites"][0].pop("trial")
    (tmp_path / "auth.json").write_text(json.dumps(raw), encoding="utf-8")
    assert next(i for i in admin.get("/api/users").json()["invites"] if i["code"] == k)["trial"] is True


def test_set_password_page_tries_dont_use_up_the_budget(libdir, tmp_path):
    """Opening a link and trying passwords the strength check refuses cost nothing; only links that don't work
    count (against guessing)."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin")])
    admin = TestClient(app)
    login(admin, "boss")
    app.state.limiter.rules["setup_try_ip"] = [(2, 3600)]
    tok = admin.post("/api/users", json={"name": "lily"}).json()["link"]["token"]
    c = TestClient(app)
    for _ in range(5):
        assert c.post("/api/setup/check", headers=SH, json={"token": tok}).status_code == 200
        assert c.post("/api/setup", headers=SH, json={"token": tok, "password": "short"}).status_code == 400
    assert [c.post("/api/setup/check", headers=SH, json={"token": "z" * 32}).status_code for _ in range(3)] == [400, 400, 429]


def test_an_expired_known_cookie_is_not_renewed(tmp_path, monkeypatch):
    a = Auth(tmp_path / "auth.json")
    a.set_user("amy", "pw-amy-123", "reader"), a.set_user("bob", "pw-bob-123", "reader")
    old = a.make_known(None, "amy")
    assert a.known_here(old, "amy")
    later = time.time() + 400 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    renewed = a.make_known(old, "bob")                     # a login to another account, after the cookie ran out
    assert a.known_here(renewed, "bob") and not a.known_here(renewed, "amy")


def test_fifth_review_edge_cases(twolib, tmp_path):
    """A by-hand change survives a code's batch changes both ways; lone surrogates are a 400, not a 500; a
    shared flag doesn't come back after a round trip through admin; a shared account's strangers don't count
    against whoever owns it later; making an account is no row in 数据 → 账号; an old account keeps what it was
    when its scope changes."""
    app, store = make_app(twolib, tmp_path, users=[("boss", "admin"), ("amy", "reader")], translate=("1月", "2月"))
    admin = TestClient(app)
    login(admin, "boss")
    k = admin.post("/api/invites", json={"max": 5, "days": 7, "trial": True}).json()["new"]
    for i, n in enumerate(("u1", "u2")):
        assert TestClient(app, client=(f"198.51.100.{60 + i}", 5000)).post(
            "/api/register", headers=RH, json={"code": k, "name": n, "password": "secret-123"}).status_code == 200
    admin.post("/api/users/u2/mags", json={"mags": None})                     # u2: every issue, by hand
    r = admin.post(f"/api/invites/{k}/scope", json={"trial": False}).json()
    assert (r["changed"], r["kept"]) == (["u1"], ["u2"])
    r = admin.post(f"/api/invites/{k}/scope", json={"trial": True}).json()
    assert (r["changed"], r["kept"]) == (["u1"], ["u2"])                      # still by hand: not taken back
    assert "trial" not in Auth(tmp_path / "auth.json").users["u2"]
    assert next(u for u in r["users"] if u["name"] == "u2")["by_hand"] is True

    # lone surrogates (sent as JSON escapes: the client itself can't encode them)
    tok = admin.post("/api/users", json={"name": "lily"}).json()["link"]["token"]
    raw = lambda c, url, body, h: c.post(url, content=body, headers={**h, "content-type": "application/json"})
    assert raw(TestClient(app), "/api/setup/check", '{"token": "\\ud800' + "a" * 30 + '"}', SH).status_code == 400
    r = raw(TestClient(app), "/api/setup", '{"token": "%s", "password": "\\ud800Xq9!zzLm"}' % tok, SH)
    assert r.status_code == 400 and "字符" in r.json()["detail"]
    amy = TestClient(app)
    login(amy, "amy")
    assert raw(amy, "/api/me/password", '{"old": "pw-amy", "new": "\\ud800Xq9!zzLm"}', {"x-maglens": "password"}).status_code == 400
    assert raw(TestClient(app), "/api/login", '{"name": "amy", "password": "\\ud800"}', {}).status_code == 401

    # 公用 doesn't come back after admin and back
    admin.post("/api/users", json={"name": "pub", "trial": True, "shared": True})
    admin.post("/api/users/pub/role", json={"role": "admin"})
    r = admin.post("/api/users/pub/role", json={"role": "reader"})
    assert "shared" not in next(u for u in r.json()["users"] if u["name"] == "pub")

    # wrong guesses on a shared account aren't counted against the account
    app.state.limiter.rules.update({"login_fail_pair": [(5, 3600)], "login_fail_account": [(2, 3600)]})
    add_account(app, admin, "t", "shared-door-7", trial=True, shared=True)
    for i in range(4):
        assert TestClient(app, client=(f"203.0.113.{70 + i}", 5000)).post(
            "/api/login", json={"name": "t", "password": "x"}).status_code == 401
    admin.post("/api/users/t/shared", json={"shared": False})                # now one person's
    assert TestClient(app, client=("203.0.113.90", 5000)).post(
        "/api/login", json={"name": "t", "password": "shared-door-7"}).status_code == 200

    # signing up / setting a password: counted as a sign-up, but no empty row under 账号
    s = admin.get("/api/access/summary?hours=24").json()
    assert s["signups"]["total"] == 2 and not ({"u1", "u2", "lily", "t"} & set(s["users"]))

    # an account from before the flag keeps what it was when the admin changes its scope
    a = Auth(tmp_path / "auth.json")
    a._commit(lambda: a.users["amy"].pop("created"))                          # an old friend's account
    admin.post("/api/users/amy/mags", json={"trial": True})
    assert "shared" not in Auth.public(Auth(tmp_path / "auth.json").users["amy"])
    assert amy.get("/api/reading").status_code == 200 and amy.get("/api/me").json()["user"].get("shared") is None


def test_sixth_review_edge_cases(twolib, tmp_path):
    """A role change from the CLI does what the 用户 page does; a shared account gets no guest's places from its
    link; new accounts take only true / false for 试读 and 公用."""
    app, store = make_app(twolib, tmp_path, users=[("boss", "admin")], translate=("1月", "2月"))
    admin = TestClient(app)
    login(admin, "boss")
    a = Auth(tmp_path / "auth.json")
    a.add_pending("pub", "reader", trial=True, shared=True)
    a.set_user("pub", "pub-secret-9", "admin")                                 # the CLI: maglens.users add pub --role admin
    assert "shared" not in a.users["pub"]
    a.set_role("pub", "reader")
    assert not Auth.is_shared(a.users["pub"])
    k = a.create_invite(3, 1, trial=True)["code"]
    a.redeem(k, "lily", "secret-123")
    a.set_user("lily", "secret-456", "admin"), a.set_user("lily", "secret-789", "reader")
    assert a.users["lily"]["by_hand"] is True and a.users["lily"]["invite"] == k
    a.set_user("lily", "secret-000", "reader")                                 # a plain password reset: no change
    assert a.set_invite_scope(k, False) == ([], ["lily"])

    # a shared account's link opened in a guest window: nothing of the guest's goes into the shared record
    tok = admin.post("/api/users", json={"name": "t", "trial": True, "shared": True}).json()["link"]["token"]
    app.state.auth.set_guest(True)
    g = TestClient(app)
    g.post("/api/guest", headers=GH)
    jan = next(m["id"] for m in store.magazines() if m["title"] == "SAMPLE 2026年1月号")
    g.put("/api/reading", json={"mag_id": jan, "page": 1})
    assert g.post("/api/setup", headers=SH, json={"token": tok, "password": "shared-door-7"}).status_code == 200
    assert app.state.reading.get("t") == {}

    for body in ({"name": "x1", "shared": "on"}, {"name": "x2", "shared": 1}, {"name": "x3", "trial": "yes"}):
        assert admin.post("/api/users", json=body).status_code == 422, body


def test_account_changes_only_from_the_admin_page(libdir, tmp_path):
    """Account changes (some take no body) need the header admin.js sends, from our own origin: a form on any
    other page can't reset or delete an account even while the admin is logged in."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    boss = TestClient(app)
    assert boss.post("/api/login", json={"name": "boss", "password": "pw-boss"}).status_code == 200
    for h in ({}, {"x-maglens": "guest"}, {"x-maglens": "admin", "sec-fetch-site": "cross-site"},
              {"x-maglens": "admin", "origin": "https://evil.example"}):
        assert boss.post("/api/users/amy/password", headers=h).status_code == 403, h
        assert boss.delete("/api/users/amy", headers=h).status_code == 403, h
        assert boss.post("/api/users", headers=h, json={"name": "x"}).status_code == 403, h
        assert boss.post("/api/guest/settings", headers=h, json={"enabled": True}).status_code == 403, h
        assert boss.post("/api/invites", headers=h, json={"max": 1, "days": 1}).status_code == 403, h
    ok = {"x-maglens": "admin", "origin": "http://testserver"}
    assert boss.get("/api/users").status_code == 200                       # reading needs nothing more
    assert boss.post("/api/invites", headers=ok, json={"max": 1, "days": 1}).status_code == 200
    assert boss.post("/api/users/amy/password", headers=ok).status_code == 200


def test_typos_on_a_shared_account_have_their_own_count(libdir, tmp_path):
    """Many people behind one carrier address mistyping the public trial password don't lock that address out of
    other accounts, and the shared account's typos have a looser count of their own."""
    app, _ = make_app(libdir, tmp_path, users=[("amy", "reader"), ("t", "reader")])
    Auth(tmp_path / "auth.json").set_shared("t", True)
    app.state.limiter.rules.update({"login_fail_ip": [(3, 900)], "login_fail_shared_ip": [(5, 900)]})
    post = lambda name, pw: TestClient(app).post("/api/login", json={"name": name, "password": pw}).status_code
    assert [post("t", "typo") for _ in range(5)] == [401] * 5
    assert post("t", "typo") == 429 and post("t", "pw-t") == 429           # bounded all the same
    assert post("amy", "pw-amy") == 200                                    # but other accounts aren't touched
    assert [post("amy", "x") for _ in range(4)] == [401, 401, 401, 429]


def test_an_admin_changes_their_own_password(libdir, tmp_path):
    """Admins change theirs in 我的账号 too (the 用户 page won't reset your own): other devices out, this one in."""
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin")])
    boss, laptop = TestClient(app), TestClient(app)
    login(boss, "boss"), login(laptop, "boss")
    r = boss.post("/api/me/password", headers={"x-maglens": "password"}, json={"old": "pw-boss", "new": "harbor-light-9"})
    assert r.status_code == 200
    assert boss.get("/api/users").status_code == 200 and laptop.get("/api/users").status_code == 401
    assert TestClient(app).post("/api/login", json={"name": "boss", "password": "harbor-light-9"}).status_code == 200


def test_a_codes_batch_change_to_what_it_gives_already_changes_nothing(twolib, tmp_path):
    app, _ = make_app(twolib, tmp_path, users=[("boss", "admin")])
    admin = TestClient(app)
    login(admin, "boss")
    k = admin.post("/api/invites", json={"max": 3, "days": 1, "trial": False}).json()["new"]
    assert TestClient(app).post("/api/register", headers=RH,
                                json={"code": k, "name": "lily", "password": "secret-123"}).status_code == 200
    r = admin.post(f"/api/invites/{k}/scope", json={"trial": False}).json()        # another tab, a double click
    assert (r["changed"], r["kept"], r["same"]) == ([], ["lily"], True)
    r = admin.post(f"/api/invites/{k}/scope", json={"trial": True}).json()
    assert (r["changed"], r["same"]) == (["lily"], False)


def test_invite_codes_with_no_end_date(libdir, tmp_path, monkeypatch):
    """A code can be made, or changed later, to have no end date: it then works until its places are used or it
    is stopped. Its places and who signed up stay as they were. Also from the CLI."""
    from maglens import users
    app, _ = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    admin, amy, anon = TestClient(app), TestClient(app), TestClient(app)
    login(admin, "boss"), login(amy, "amy")
    k = admin.post("/api/invites", json={"max": 50, "days": 14, "trial": False, "code": "BETA2026"}).json()["new"]
    sign = lambda name, ip: TestClient(app, client=(ip, 5000)).post(
        "/api/register", headers=RH, json={"code": k, "name": name, "password": "secret-123"}).status_code
    assert sign("lily", "198.51.100.80") == 200
    inv = lambda r: next(i for i in r.json()["invites"] if i["code"] == k)

    assert amy.post(f"/api/invites/{k}/expiry", json={"days": None}).status_code == 403
    assert anon.post(f"/api/invites/{k}/expiry", json={"days": None}).status_code == 401
    assert admin.post("/api/invites/NOPE1234/expiry", json={"days": None}).status_code == 404
    for bad in ({"days": 0}, {"days": 366}):
        assert admin.post(f"/api/invites/{k}/expiry", json=bad).status_code == 400, bad
    for bad in ({"days": "30"}, {}, {"days": 1.5}):
        assert admin.post(f"/api/invites/{k}/expiry", json=bad).status_code == 422, bad
    r = admin.post(f"/api/invites/{k}/expiry", json={"days": None})
    assert r.status_code == 200 and inv(r)["expires"] is None and inv(r)["max"] == 50 and inv(r)["used"] == ["lily"]
    assert inv(r)["state"] == "可用" and inv(r)["trial"] is False

    later = time.time() + 3 * 365 * 86400                                       # years later: still open
    monkeypatch.setattr(time, "time", lambda: later)
    assert app.state.auth.invite_open(app.state.auth.invites[k]) and TestClient(app).get("/api/me").json()["signup"] is True
    monkeypatch.undo()
    assert sign("mia", "198.51.100.81") == 200

    r = admin.post(f"/api/invites/{k}/expiry", json={"days": 30})               # and back to a date
    assert 29 * 86400 < inv(r)["expires"] - time.time() <= 30 * 86400
    r = admin.post("/api/invites", json={"max": 5, "days": None})               # made with no end date
    assert r.status_code == 200 and inv_of(r, r.json()["new"])["expires"] is None
    assert admin.post("/api/invites", json={"max": 5, "days": 0}).status_code == 400
    for bad in (True, "30", 1.5):                                                # true / false / numbers only
        assert admin.post("/api/invites", json={"max": 5, "days": bad}).status_code == 422, bad

    # the CLI (on the server: maglens.users invite-expiry BETA2026 --forever)
    cfg_dir = ["--data-dir", str(tmp_path)]
    users.main(cfg_dir + ["invite-expiry", "beta2026", "--forever"])
    assert Auth.invite_no_end(Auth(tmp_path / "auth.json").invites[k])
    users.main(cfg_dir + ["invite-expiry", k, "--days", "7"])
    e = Auth(tmp_path / "auth.json").invites[k]
    assert not Auth.invite_no_end(e) and 6 * 86400 < e["expires"] - time.time() <= 7 * 86400
    with pytest.raises(SystemExit):
        users.main(cfg_dir + ["invite-expiry", "NOPE1234", "--forever"])
    assert Auth(tmp_path / "auth.json").invites[k]["max"] == 50


def inv_of(r, code):
    return next(i for i in r.json()["invites"] if i["code"] == code)


def test_invite_with_no_end_date_in_auth_json(tmp_path):
    """Stored as a date far off (2100), not null: code from before reads it as a plain date, so going back to an
    older version never breaks auth.json."""
    from maglens.auth import NO_END
    f = tmp_path / "auth.json"
    a = Auth(f)
    a.set_user("boss", "pw-boss-123", "admin")
    a.create_invite(3, None, code="FOREVER1")
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert raw["invites"][0]["expires"] == NO_END and isinstance(NO_END, int) and NO_END > time.time() + 70 * 365 * 86400
    assert Auth(f).invite_open(Auth(f).invites["FOREVER1"])
    raw["invites"][0]["expires"] = None                                         # null was never a format: refused
    f.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError):
        Auth(f)
    del raw["invites"][0]["expires"]                                             # missing: refused too
    f.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError):
        Auth(f)


def test_cli_says_when_auth_json_cant_be_read(tmp_path, monkeypatch):
    from maglens import users
    from maglens.auth import AuthFileError
    a = Auth(tmp_path / "auth.json")
    a.set_user("boss", "pw-boss-123", "admin")
    a.create_invite(50, 14, code="BETA2026")

    def broken(self, change):
        raise AuthFileError("auth.json 读取失败，没有保存：先修好它")
    monkeypatch.setattr(Auth, "_commit", broken)
    with pytest.raises(SystemExit) as e:
        users.main(["--data-dir", str(tmp_path), "invite-expiry", "BETA2026", "--forever"])
    assert "auth.json" in str(e.value.code)                                   # a message, not a traceback


@pytest.fixture(scope="module")
def shelflib(tmp_path_factory):
    """Four magazines: BRUTUS (two issues), POPEYE, FUDGE, LIGHTNING."""
    d = tmp_path_factory.mktemp("shelflib")
    for name in ("BRUTUS 2026年1月号", "BRUTUS 2026年2月号", "POPEYE 2026年1月号", "FUDGE 2026年1月号", "LIGHTNING 2026年1月号"):
        build_pdf([page1()], d / f"{name}.pdf", [True])
    return d


def test_shelf_order_puts_popeye_and_fudge_first_then_the_most_read(shelflib, tmp_path):
    """config [shelf] first (POPEYE, FUDGE), then by how many people read each magazine lately, then the most
    translated. The same order for every account; only names go out, no counts."""
    cfg = load_config(library_dir=shelflib, data_dir=tmp_path, manual=True)
    cfg.shelf_first = ["popeye", "fudge"]
    a = Auth(tmp_path / "auth.json")
    for n, r in (("boss", "admin"), ("amy", "reader"), ("t", "reader"), ("one", "reader")):
        a.set_user(n, "pw-" + n, r)
    a.set_mags("t", None, trial=True)
    app = create_app(cfg, extract.ManualEngine(cfg))
    app.state.heat_inline = True
    store = app.state.store
    for m in store.magazines():
        store.save_page(m["id"], 0, {"page_kind": "article", "page_summary": "s", "blocks": [], "meta": {}, "new_terms": []},
                        0.0, "x", "v1")
    by = {m["title"]: m["id"] for m in store.magazines()}
    a.set_mags("one", [by["BRUTUS 2026年1月号"], by["POPEYE 2026年1月号"], by["LIGHTNING 2026年1月号"]])
    now = datetime.now(timezone.utc)
    # written in time order, as the server appends them
    lines = [(by["BRUTUS 2026年2月号"], u, now - timedelta(days=40)) for u in ("x", "y", "z", "w")]   # too long ago
    lines += [(by["LIGHTNING 2026年1月号"], u, now) for u in ("amy", "游客·000000000001", "游客·000000000002")]
    lines += [(by["BRUTUS 2026年1月号"], "amy", now)] * 5                        # many pages, one person
    with (tmp_path / "access.jsonl").open("a", encoding="utf-8") as f:
        for mag, user, t in lines:
            f.write(json.dumps({"time": t.isoformat(timespec="seconds"), "user": user, "ip": "x", "mag_id": mag,
                                "page": 0, "event": "view"}) + "\n")
    order = lambda name: (c := TestClient(app), login(c, name), c.get("/api/library").json()["order"])[2]
    assert order("amy") == ["popeye", "fudge", "lightning", "brutus"]          # lightning: 3 people; brutus: 1
    assert order("boss") == order("t") == order("amy")                         # the same for every account
    assert order("one") == ["popeye", "lightning", "brutus"]                   # only what it may open, same order
    body = TestClient(app).get("/api/library")
    assert body.status_code == 401


def test_shelf_order_without_any_reading_yet(shelflib, tmp_path):
    cfg = load_config(library_dir=shelflib, data_dir=tmp_path, manual=True)
    cfg.shelf_first = ["popeye", "fudge", "nope"]                               # a name with no magazine: skipped
    Auth(tmp_path / "auth.json").set_user("amy", "pw-amy", "reader")
    app = create_app(cfg, extract.ManualEngine(cfg))
    app.state.heat_inline = True
    store = app.state.store
    for m in store.magazines():
        store.save_page(m["id"], 0, {"page_kind": "article", "page_summary": "s", "blocks": [], "meta": {}, "new_terms": []},
                        0.0, "x", "v1")
    c = TestClient(app)
    login(c, "amy")
    assert c.get("/api/library").json()["order"] == ["popeye", "fudge", "brutus", "lightning"]   # then most translated


def test_series_readers_counts_people():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    t = lambda d: (now - timedelta(days=d)).isoformat()
    e = [{"time": t(1), "user": "amy", "mag_id": "a1", "event": "view"},
         {"time": t(1), "user": "amy", "mag_id": "a2", "event": "view"},        # another issue, same person
         {"time": t(2), "user": "游客·1", "mag_id": "a1", "event": "view"},
         {"time": t(2), "user": "bob", "mag_id": "a1", "event": "limited:img"},  # not a view
         {"time": t(31), "user": "cat", "mag_id": "a1", "event": "view"},        # too long ago
         {"time": t(1), "user": "dan", "mag_id": "gone", "event": "view"},      # an issue no longer here
         {"time": "bad", "user": "eve", "mag_id": "b1", "event": "view"}, {"user": "x"},
         {"time": t(40), "user": "old", "mag_id": "b1", "event": "view"},       # well past the cutoff: stop here
         {"time": t(1), "user": "never-read", "mag_id": "b1", "event": "view"}]  # (the log is newest first)
    assert guard.series_readers(e, {"a1": "popeye", "a2": "popeye", "b1": "brutus"}, 30, now) == {"popeye": 2}


def test_series_readers_reads_the_log_lazily(tmp_path):
    """The shelf's count stops once it is past the window: the older part of a big log is never parsed."""
    log = guard.JsonlFile(tmp_path / "access.jsonl")
    now = datetime.now(timezone.utc)
    for d in (60, 50, 2, 1):
        log.append({"time": (now - timedelta(days=d)).isoformat(), "user": f"u{d}", "mag_id": "a", "event": "view"})
    seen = []
    lazy = (seen.append(e) or e for e in log.newest_first())
    assert guard.series_readers(lazy, {"a": "popeye"}, 30) == {"popeye": 2}
    assert len(seen) == 3                                                         # u1, u2, then u50: stop
    assert [e["user"] for e in log.entries()] == ["u1", "u2", "u50", "u60"]      # entries() as before


def test_shelf_config(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[shelf]\nfirst = ["POPEYE ", "Fudge"]\ndays = 14\n', encoding="utf-8")
    cfg = load_config(p, data_dir=tmp_path)
    assert (cfg.shelf_first, cfg.shelf_days) == (["popeye", "fudge"], 14)
    p.write_text('[shelf]\nfirst = ["popeye", "fudge", "POPEYE"]\n', encoding="utf-8")
    assert load_config(p, data_dir=tmp_path).shelf_first == ["popeye", "fudge"]   # each once, as first written
    for bad in ('[shelf]\nfirst = "popeye"\n', '[shelf]\nfirst = [1]\n', '[shelf]\ndays = 0\n', '[shelf]\ndays = true\n',
                '[shelf]\ndays = 10000000000\n'):
        p.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            load_config(p, data_dir=tmp_path)
    assert load_config(ROOT / "config.toml", data_dir=tmp_path).shelf_first == ["popeye", "fudge"]   # as shipped


def test_library_topics_for_each_kind_of_reader(libdir, tmp_path):
    """/api/library: each card it may open carries its theme line and tags (maglens.tags), with the topic list and
    the magazines' one-line introductions; readers and admins alike, nothing for the logged out. No source or
    version of the tags goes out (those are for maglens.tags)."""
    from maglens import tags
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader"), ("one", "reader")],
                          translate=("1月", "2月"))
    app.state.jobs.cfg.shelf_about = {"sample": "一本样例杂志"}
    jan, feb = ids(store)
    store.set_issue_tags(jan, "古着大发现", ["古着", "牛仔"], "hand", tags.VERSION)
    Auth(tmp_path / "auth.json").set_mags("one", [feb])
    for name, sees in (("boss", True), ("amy", True), ("one", False)):
        c = TestClient(app)
        login(c, name)
        lib = c.get("/api/library").json()
        card = next((m for m in lib["magazines"] if m["id"] == jan), None)
        assert (card is not None and card.get("theme") == "古着大发现" and card["tags"] == ["古着", "牛仔"]) is sees, name
        assert lib["topics"] == [list(g) for g in tags.GROUPS] and lib["about"] == {"sample": "一本样例杂志"}
        assert '"source"' not in json.dumps(lib) and '"version"' not in json.dumps(lib)
    assert TestClient(app).get("/api/library").status_code == 401


def test_wardrobe_withdraw_takes_an_episode_down_until_it_is_imported_again(tmp_path):
    """Withdrawing deletes the imported copy and notes the slug; the export carries the note (deploy/sync.sh removes
    only noted episodes online); importing it again lifts the note."""
    import pytest
    from PIL import Image
    from maglens import wardrobe

    proj = tmp_path / "hd"
    ep_dir = proj / "episodes" / "film1"
    ep_dir.mkdir(parents=True)
    stickers = proj / "out" / "film1" / "stickers"
    stickers.mkdir(parents=True)
    Image.new("RGBA", (300, 900), (140, 80, 50, 255)).save(stickers / "figure_ann_day.png")
    (ep_dir / "episode.yaml").write_text(
        "film:\n  zh: 某部电影\ncharacters:\n  ann:\n    name: Ann\n"
        "    looks:\n      - id: day\n        annotations: [{title: 外套}]\n", encoding="utf-8")
    w_dir, dist = tmp_path / "data" / "wardrobe", tmp_path / "dist" / "wardrobe"
    wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    wardrobe.sync_wardrobe(w_dir, dist)
    assert (dist / "film1" / "episode.json").is_file() and not (dist / "withdrawn.txt").exists()

    assert wardrobe.withdraw_episode(w_dir, "film1") is True
    assert not (w_dir / "film1").exists() and wardrobe.withdrawn(w_dir) == {"film1"}
    assert wardrobe.list_episodes(w_dir) == []
    wardrobe.sync_wardrobe(w_dir, dist)
    assert not (dist / "film1").exists()
    assert (dist / "withdrawn.txt").read_text(encoding="utf-8") == "film1\n"
    assert wardrobe.withdraw_episode(w_dir, "film1") is False        # again: nothing left to delete, still noted
    with pytest.raises(ValueError):
        wardrobe.withdraw_episode(w_dir, "../data")
    with pytest.raises(SystemExit):
        wardrobe.main(["--data-dir", str(tmp_path / "data"), "withdraw", "Bad Slug"])
    # a data dir without wardrobe/ (a wrong --data-dir) is refused, and nothing is created there
    with pytest.raises(ValueError):
        wardrobe.withdraw_episode(tmp_path / "elsewhere" / "wardrobe", "film1")
    assert not (tmp_path / "elsewhere").exists()
    # a damaged note keeps what it can read
    (w_dir / "withdrawn.txt").write_bytes(b"film1\n\xff\xfe junk\n")
    assert wardrobe.withdrawn(w_dir) == {"film1"}
    (w_dir / "withdrawn.txt").write_bytes(b"\xef\xbb\xbffilm1\r\n")   # saved by an editor that adds a BOM
    assert wardrobe.withdrawn(w_dir) == {"film1"}

    wardrobe.import_episode(ep_dir, w_dir, warn=lambda m: None)
    assert wardrobe.withdrawn(w_dir) == set() and not (w_dir / "withdrawn.txt").exists()
    wardrobe.sync_wardrobe(w_dir, dist)
    assert (dist / "film1" / "episode.json").is_file() and not (dist / "withdrawn.txt").exists()


def test_security_audit_fixes(libdir, tmp_path):
    """ADMIN_ONLY blocks signed/formatted page ints (+0/-0/0_0), OpenAPI/docs are disabled, readers never
    get page_kind/meta/usage/new_terms, early middleware returns carry security headers & HSTS, page bounds
    and private Cache-Control are enforced, truncated UTF-8 & surrogates don't 500, and glossary rolls back."""
    app, store = make_app(libdir, tmp_path, users=[("boss", "admin"), ("amy", "reader")])
    jan, _ = ids(store)
    store.save_page(jan, 0, {
        "page_kind": "article", "page_summary": "s",
        "blocks": [{"id": "b0", "type": "body", "bbox": [0, 0, 1, 1], "ja": "日", "zh": "中", "note": ""}],
        "new_terms": [{"ja": "x", "zh": "y"}],
        "meta": {"engine": "agy", "seconds": 12.3, "usage": [{"model": "secret-model", "cost": 0.05}]},
    }, 0.05, "secret-model", "v2")
    Auth(tmp_path / "auth.json").set_mags("amy", ["other-nonexistent-id"])
    Auth(tmp_path / "auth.json").set_guest(True)
    anon, amy, boss = TestClient(app), TestClient(app), TestClient(app)
    login(amy, "amy")
    login(boss, "boss")

    # 1. ADMIN_ONLY cannot be bypassed with +0, -0, 0_0, %2B0; ManualEngine refuses /region even for admin
    for seg in ("0", "+0", "-0", "0_0", "%2B0"):
        assert amy.post(f"/api/mag/{jan}/page/{seg}/region", json={"bbox": [0, 0, 1, 1]}).status_code == 403
        assert amy.post(f"/api/mag/{jan}/page/{seg}/retranslate").status_code == 403
    assert boss.post(f"/api/mag/{jan}/page/0/region", json={"bbox": [0, 0, 1, 1]}).status_code == 409

    # 2. FastAPI OpenAPI / docs / redoc are disabled
    for p in ("/openapi.json", "/docs", "/redoc"):
        assert boss.get(p).status_code == 404
        assert amy.get(p).status_code == 404

    # 3. Readers never receive page_kind, meta, usage, model, cost, or new_terms
    Auth(tmp_path / "auth.json").set_mags("amy", None)
    rd = amy.get(f"/api/mag/{jan}/page/0").json()
    assert set(rd["data"].keys()) == {"page_summary", "blocks"}
    assert "secret-model" not in json.dumps(rd) and "agy" not in json.dumps(rd)
    bd = boss.get(f"/api/mag/{jan}/page/0").json()
    assert bd["data"]["page_kind"] == "article" and bd["data"]["meta"]["engine"] == "agy"

    # 4. Early middleware returns (401/403/303) still include SECURITY_HEADERS & HSTS over HTTPS
    https_anon = TestClient(app, base_url="https://maglens.net")
    for r in (https_anon.get("/api/library"), https_anon.get("/admin.html", follow_redirects=False)):
        assert r.headers.get("x-content-type-options") == "nosniff"
        assert "noindex" in r.headers.get("x-robots-tag", "")
        assert "max-age=" in r.headers.get("strict-transport-security", "")
    https_amy = TestClient(app, base_url="https://maglens.net")
    login(https_amy, "amy")
    r_forbid = https_amy.get("/api/feedback")
    assert r_forbid.status_code == 403 and r_forbid.headers.get("x-content-type-options") == "nosniff"
    assert "max-age=" in r_forbid.headers.get("strict-transport-security", "")

    # 5. Page bounds check & Cache-Control: private on page_png
    assert amy.get(f"/api/mag/{jan}/page/-1").status_code == 404
    assert amy.get(f"/api/mag/{jan}/page/999").status_code == 404
    assert amy.get(f"/api/mag/{jan}/page/-1.png").status_code == 404
    assert amy.get(f"/api/mag/{jan}/page/999.png").status_code == 404
    r_img = amy.get(f"/api/mag/{jan}/page/0.png?w=360")
    assert r_img.status_code == 200 and "private" in r_img.headers.get("cache-control", "")

    # 6. Truncated multi-byte UTF-8 in JsonlFile does not crash reads; lone surrogates return 400
    (tmp_path / "feedback.jsonl").write_bytes(b'{"time":"2026-12-12T00:00:00+00:00","user":"amy","text":"\xe4\xb8\xad"}\n{"text":"\xe4\xb8')
    assert boss.get("/api/feedback").status_code == 200
    assert len(boss.get("/api/feedback").json()["feedback"]) == 1
    assert amy.post("/api/feedback", content=b'{"mag_id":"' + jan.encode() + b'","page":0,"text":"\\ud800"}',
                    headers={"content-type": "application/json"}).status_code == 400
    assert amy.post("/api/events", content=b'{"sid":"\\ud800","events":[]}',
                    headers={"content-type": "application/json"}).status_code == 400

    # 7. admin.html and about.html get ?v= cache-busting and If-None-Match: * returns 304
    adm_r = boss.get("/admin.html")
    assert "admin.js?v=" in adm_r.text and "admin.css?v=" in adm_r.text and "style.css?v=" in adm_r.text
    assert boss.get("/admin.html", headers={"if-none-match": "*"}).status_code == 304
    ab_r = anon.get("/about.html")
    assert "style.css?v=" in ab_r.text

    # 8. Store.replace_glossary rolls back on exception and glossary prioritizes locked terms first
    store.add_terms("sample", [{"ja": "A-Brand", "zh": "甲牌", "kind": "brand"}])
    store.replace_glossary("sample", [
        {"ja": "A-Brand", "zh": "甲牌", "kind": "brand", "locked": 0},
        {"ja": "Z-Shop", "zh": "尾店", "kind": "shop", "locked": 1},
    ])
    assert store.glossary("sample")[0]["ja"] == "Z-Shop"
    try:
        store.replace_glossary("sample", [{"ja": "ok", "zh": "ok", "locked": "not-an-int"}])
    except ValueError:
        pass
    assert len(store.glossary("sample")) == 2  # rolled back, not wiped

    # 9. Analytics ignores <1s flicks in session page counts and shared account named "游客" isn't counted as guest
    from maglens import analytics
    flick_only = [{"time": "2026-12-12T10:00:00+00:00", "user": "amy", "sid": "s1", "e": "page",
                   "p": {"mag": jan, "page": 0, "ms": 300}}]
    sm = analytics.summarize(flick_only, 24, now=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc))
    assert sm["time"]["sessions"] == 0 and sm["time"]["median_pages"] == 0
    Auth(tmp_path / "auth.json").set_user("游客", "shared-pass-123", "reader")
    Auth(tmp_path / "auth.json").set_shared("游客", True)
    sh = TestClient(app)
    assert sh.post("/api/login", json={"name": "游客", "password": "shared-pass-123"}).status_code == 200
    assert sh.post("/api/events", json={"sid": "s9", "vid": "v9", "events": [{"e": "shelf", "p": {}}]}).status_code == 200
    an = boss.get("/api/analytics?hours=24").json()
    assert an["funnel"]["people"] == 1 and an["funnel"]["guests"] == 0

    # 10. Oversized password rejected before scrypt; trailing-slash HTML redirects cleanly; //api/users returns 403 JSON
    assert anon.post("/api/login", json={"name": "amy", "password": "x" * 10000}).status_code == 401
    assert amy.get("/index.html/", follow_redirects=False).status_code == 302
    assert anon.get("/login.html/", follow_redirects=False).status_code == 302
    assert anon.get("/about.html/", follow_redirects=False).status_code == 302
    assert amy.get("/admin.html/", follow_redirects=False).status_code == 303
    assert boss.get("/admin.html/", follow_redirects=False).status_code == 302
    r_double = amy.get("http://testserver//api/users", follow_redirects=False)
    assert r_double.status_code == 403 and r_double.json()["detail"] == "admin only"
    r_double_anon = anon.get("http://testserver//api/users", follow_redirects=False)
    assert r_double_anon.status_code == 401 and r_double_anon.json()["detail"] == "login required"
    # Invalid glossary payload returns 400 instead of 500
    assert boss.put("/api/glossary/sample", json={"terms": [{"ja": "x", "zh": "y", "locked": "bad"}]}).status_code == 400
    assert boss.put("/api/glossary/sample", json={"terms": [{"ja": 123, "zh": "y", "locked": 1}]}).status_code == 400
    assert boss.put("/api/glossary/sample", json={"terms": [{"ja": "ok", "zh": "好", "locked": 1}]}).status_code == 200
