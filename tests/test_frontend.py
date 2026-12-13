"""Cheap checks on web/app.js that need no browser (skipped when node is not installed)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
APP = WEB / "app.js"

# Evaluate the reader's state object with an empty store and print it.
SCRIPT = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const m = src.match(/const S = \{[\s\S]*?\n\};/);
if (!m) { console.log("null"); process.exit(0); }
const store = { get: (k, d) => d };
eval(m[0].replace("const S", "var S"));
console.log(JSON.stringify(S));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_reader_state_has_every_field():
    # A comment pasted mid-line once swallowed `data`/`polls`, and every translation failed to load.
    out = subprocess.run(["node", "-e", SCRIPT, str(APP)], capture_output=True, text=True, check=True).stdout
    state = json.loads(out)
    assert state is not None, "const S = {...} not found in app.js"
    for key in ["mag", "page", "mode", "spread", "rtl", "boxes", "selecting", "data", "polls", "fit", "zoom", "tap"]:
        assert key in state, key
    assert state["rtl"] is False and state["data"] == {} and state["polls"] == {}


# The two helpers that let several paragraphs stand behind one box on the page.
MATES = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
eval(src.match(/const boxKey = .*\n/)[0].replace("const", "var") + src.match(/const boxMates = .*\n/)[0].replace("const", "var"));
const blocks = [{ id: "b0", bbox: [0.1, 0.1, 0.9, 0.3] }, { id: "b0.1", bbox: [0.1, 0.1, 0.9, 0.3] },
  { id: "b1", bbox: [0.1, 0.32, 0.9, 0.5] }, { id: "b1.1", bbox: [0.1, 0.32, 0.9, 0.5] }, { id: "b2", bbox: [0.1, 0.6, 0.9, 0.7] },
  { id: "b7", bbox: [0, 0, 1, 1] }, { id: "b8", bbox: [0, 0, 1, 1] }];     // two blocks the model gave no box: not one box
console.log(JSON.stringify(["b0", "b0.1", "b1.1", "b2", "b8", "nope"].map(id => boxMates(blocks, id).map(b => b.id)).concat([boxMates(undefined, "b0")])));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_paragraphs_of_one_column_share_its_box():
    out = subprocess.run(["node", "-e", MATES, str(APP)], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [["b0", "b0.1"], ["b0", "b0.1"], ["b1", "b1.1"], ["b2"], ["b8"], [], []]
    src = APP.read_text(encoding="utf-8")
    assert "drawn.has(boxKey(b))" in src        # one box drawn for them
    assert "(box && mates.length ? mates : [id])" in src    # pointing at it lights up all of them


# Which pages are on screen together, for each setting of the 跨页 button.
PAGES = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const pick = re => src.match(re)[0];
var WIDE = { matches: true };
var S = { page: 0, spread: "auto", mag: { pages: 8, skip: [5], spreads: { binding: "rb", pairs: [[1, 2], [4, 6], [3, 7]] } } };
eval(pick(/const autoSpread = .*\n/).replace("const", "var") + pick(/const spreadLayout = .*\n/).replace("const", "var"));
eval(pick(/const posOf = .*\n/).replace("const", "var"));
eval(pick(/function setOrder\(\) \{[\s\S]*?\n\}/) + pick(/function visiblePages\(\) \{[\s\S]*?\n\}/));
setOrder();
const at = (p, mode, wide = true) => { S.page = p; S.spread = mode; WIDE.matches = wide; const v = visiblePages(); return [v, spreadLayout(v)]; };
console.log(JSON.stringify([at(1, "auto"), at(2, "auto"), at(3, "auto"), at(6, "auto"), at(7, "auto"), at(1, "auto", false),
  at(2, "off"), at(0, "all"), at(2, "all"), at(3, "all")]));
S.mag.spreads = null; setOrder();
console.log(JSON.stringify([at(1, "auto"), at(2, "all")]));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_pages_that_are_one_picture_are_shown_together():
    out = subprocess.run(["node", "-e", PAGES, str(APP)], capture_output=True, text=True, check=True).stdout.split("\n")
    assert json.loads(out[0]) == [
        [[1, 2], True], [[1, 2], True],     # either page of a spread opens the spread, across the window
        [[3], False],                       # an ordinary page stays a page ([3, 7] do not follow each other)
        [[4, 6], True],                     # across a page left out of the reading order
        [[7], False],
        [[1], False],                       # not on a small screen
        [[2], False],                       # 关
        [[0], False], [[1, 2], False], [[3, 4], False]]     # 全部: every two pages, side by side as before
    assert json.loads(out[1]) == [[[1], False], [[1, 2], False]]    # an issue nobody looked at: as before
    src = APP.read_text(encoding="utf-8")
    assert 'store.get("spread", false) === true ? "all" : "auto"' in src    # the old on/off setting carries over


# The dispatch page's full-screen view steps over pictures that would not load.
LIGHTBOX = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const els = {};
var $ = sel => els[sel] || (els[sel] = { hidden: true, focus() {} });
var document = { activeElement: null };
var NEWS = { gallery: [], lbIdx: -1 };
var closed = 0;
function closeNewsLightbox() { closed++; NEWS.lbIdx = -1; }
eval(src.match(/function openNewsLightbox\([\s\S]*?\n}\n/)[0]);
const pics = gone => "abcde".split("").map((c, i) => ({ src: c, title: c, url: "", gone: gone.includes(i) }));
const at = () => [NEWS.lbIdx, $("#nlb-count").textContent, $("#nlb-img").src];
const out = [];
NEWS.gallery = pics([]);        openNewsLightbox(4 + 1); out.push(at()); openNewsLightbox(0 - 1, -1); out.push(at());
NEWS.gallery = pics([0, 1, 3]); openNewsLightbox(0); out.push(at());          // opened on one that is gone: the next
openNewsLightbox(NEWS.lbIdx + 1); out.push(at());                             // forward over a gone one
openNewsLightbox(NEWS.lbIdx + 1); out.push(at());                             // forward past the end, over two gone
openNewsLightbox(NEWS.lbIdx - 1, -1); out.push(at());                         // back over the same two
NEWS.gallery = pics([0, 1, 2, 3, 4]); openNewsLightbox(2); out.push([NEWS.lbIdx, closed]);   // none left: closed, no endless loop
NEWS.gallery = []; openNewsLightbox(0); out.push([NEWS.lbIdx, closed]);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_dispatch_lightbox_steps_over_pictures_that_did_not_load():
    out = subprocess.run(["node", "-e", LIGHTBOX, str(APP)], capture_output=True, text=True, check=True, timeout=20).stdout
    assert json.loads(out) == [[0, "1 / 5", "a"], [4, "5 / 5", "e"],
                               [2, "1 / 2", "c"], [4, "2 / 2", "e"], [2, "1 / 2", "c"], [4, "2 / 2", "e"],
                               [-1, 1], [-1, 2]]


# What the dispatch page does about a picture that did not load depends on what the server says of it.
FAILED = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
var NEWS = { gallery: [], imgWait: 0 };
var location = { href: "" };
var dropped = [], retried = [], asked = [], later = [], answers = {};
function dropNewsPhoto(i) { dropped.push(i); NEWS.gallery[i].gone = true; }
function retryNewsPhoto(i) { retried.push(i); }
function newsAskLater(i) { later.push(i); }
globalThis.fetch = async (url, opt) => {
  asked.push(url);
  if (answers[url] === "offline") throw new Error("offline");
  if (answers[url] === "silent") return new Promise((_, no) => opt.signal.addEventListener("abort", () => no(new Error("aborted"))));
  return { status: answers[url][0], headers: { get: () => answers[url][1] || null }, blob: async () => ({}) };
};
eval(src.match(/const retryAfter = .*\n/)[0].replace("const", "var"));
eval(src.match(/let newsAsking = [\s\S]*?\n}\n/)[0].replace("let newsAsking", "var newsAsking").replace("8000", "50"));
const fail = async (...idx) => { for (const i of idx) newsPhotoFailed(i); await newsAsking; };
const secs = t => Math.round((NEWS.imgWait - t) / 1000);
(async () => {
  const out = [];
  NEWS.gallery = "abcdefghij".split("").map(c => ({ src: c }));
  answers = { a: [404], b: [200], c: [429, "30"], d: [404], e: "offline", f: [503], g: [503], h: [503], i: "silent", j: [401] };
  await fail(0); out.push([dropped.slice(), retried.slice()]);            // not there any more: off the page
  await fail(1); out.push([dropped.slice(), retried.slice()]);            // still there: one more try ...
  await fail(1); out.push([dropped.slice(), retried.slice()]);            // ... and then left as it is, never dropped
  let t = Date.now();
  await fail(2); out.push([dropped.slice(), secs(t), later.slice()]);     // turned away: it stays, for as long as told
  let n = asked.length;
  await fail(3); out.push([dropped.slice(), asked.length - n, later.slice()]);   // meanwhile nothing is asked, only noted
  NEWS.imgWait = 0; await fail(3); out.push(dropped.slice());             // the wait over: asked, and gone
  answers.c = [404]; await fail(2); out.push(dropped.slice());            // so is the one turned away before, by now gone
  later = []; t = Date.now(); await fail(4); out.push([dropped.slice(), secs(t), later.slice()]);   // no connection: it stays
  NEWS.imgWait = 0; n = asked.length; later = [];
  await fail(5, 6, 7); out.push([dropped.slice(), asked.length - n, later.slice()]);   // many at once: one question, then the wait
  NEWS.imgWait = 0; later = []; t = Date.now();
  await fail(8); out.push([dropped.slice(), secs(t), later.slice()]);     // no answer at all: given up on, and the rest goes on
  NEWS.imgWait = 0; await fail(9); out.push([dropped.slice(), location.href, NEWS.imgWait]);   // the login has run out
  n = asked.length;
  NEWS.gallery = [{ src: "a" }]; newsPhotoFailed(0); NEWS.gallery = [{ src: "a" }]; await newsAsking;
  out.push([dropped.slice(), asked.length - n]);                          // another issue on the page by then: left alone
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_dispatch_picture_that_did_not_load_leaves_only_when_it_is_gone():
    """The picture endpoint is rate-limited and the service restarts on every sync: a picture that did not
    load is taken off the page only when the server says it is not there, never because requests are being
    turned away or because one more try did not help."""
    out = subprocess.run(["node", "-e", FAILED, str(APP)], capture_output=True, text=True, check=True, timeout=20).stdout
    assert json.loads(out) == [[[0], []], [[0], [1]], [[0], [1]],
                               [[0], 30, [2]], [[0], 0, [2, 3]], [0, 3], [0, 3, 2],
                               [[0, 3, 2], 60, [4]], [[0, 3, 2], 1, [5, 6, 7]],
                               [[0, 3, 2], 60, [8]], [[0, 3, 2], "/", 0], [[0, 3, 2], 0]]


def test_dispatch_items_without_a_picture_are_set_as_text_in_every_place():
    """An item with no picture (none could be had, or it did not load) is marked .no-media wherever it is
    placed, and the stylesheet sets each of those places as a text item."""
    src = APP.read_text(encoding="utf-8")
    css = (APP.parent / "style.css").read_text(encoding="utf-8")
    assert src.count('${media ? "" : " no-media"}') == 3            # the lead, the shop strips, every dealt card
    assert 'art.classList.add("no-media")' in src                   # ... and an item whose pictures all failed
    for place in ("ndrop-lead", "ncard", "nmedia", "nbrief", "nshop"):
        assert f".{place}.no-media " in css, place


# The login page signs people up with an invite code; guests get there from 解锁全部.
SIGNUP = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const els = {}, el = id => els[id] || (els[id] = { id, hidden: id !== "name" && id !== "pw" && id !== "go" && id !== "err" && id !== "f",
  value: "", textContent: "", focus() { focused = id; } });
var focused = "", sent = [], replaced = "";
var document = { getElementById: el, title: "" };
var location = { hash: process.argv[2], replace(u) { replaced = u; } };
var answers = { "/api/me": { user: JSON.parse(process.argv[4] || "null"), signup: process.argv[3] === "open", signup_all: false },
                "/api/guest": { enabled: true } };
globalThis.fetch = async (url, opt) => {
  if (opt) { sent.push([url, opt.headers["X-MagLens"] || "", JSON.parse(opt.body)]); return { ok: true, json: async () => ({}) }; }
  return { ok: true, json: async () => answers[url] };
};
eval(src.replace('"use strict";', ""));
(async () => {
  await new Promise(r => setTimeout(r, 20));
  const shown = () => ["code-row", "pw-hint", "mode", "guest"].filter(id => !el(id).hidden);
  const out = [shown(), el("go").textContent, el("code").value, focused];
  if (process.argv[4]) { console.log(JSON.stringify(replaced)); return; }   // logged in: sent to the shelf, or left to sign up
  if (!el("mode").hidden && el("go").textContent !== "注册并登录") { el("mode").onclick(); out.push(shown(), el("mode").textContent); }
  el("code").value = out[2] || "abcd 2345"; el("name").value = " lily "; el("pw").value = "secret-123";
  await el("f").onsubmit({ preventDefault() {} });
  out.push(sent, replaced);
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_login_page_signs_up_with_an_invite_code():
    """The way to sign up shows only while a code can be used (/api/me "signup"), or when the page was opened
    for it (#signup from 解锁全部, #invite=CODE from a link); the form then goes to /api/register with the
    header that says it comes from our own page."""
    run = lambda hash_, state, user=None: json.loads(subprocess.run(
        ["node", "-e", SIGNUP, str(WEB / "login.js"), hash_, state] + ([json.dumps(user)] if user else []),
        capture_output=True, text=True, check=True, timeout=20).stdout)
    # no code to use: a plain login page, and the form logs in
    assert run("", "shut") == [["guest"], "", "", "", [["/api/login", "", {"name": "lily", "password": "secret-123"}]], "/"]
    # a code can be used: the link is there, and takes the form to sign-up (no 「先随便看看」 next to it)
    out = run("", "open")
    assert out[0] == ["mode", "guest"] and out[4] == ["code-row", "pw-hint", "mode"] and out[5] == "已经有账号？登录"
    assert out[6] == [["/api/register", "register", {"name": "lily", "password": "secret-123", "code": "abcd 2345"}]]
    # opened for signing up: the form is ready even before the server has answered, the code filled in from a link
    assert run("#signup", "shut")[:4] == [["code-row", "pw-hint", "mode"], "注册并登录", "", "code"]
    out = run("#invite=POPEYE50", "open")
    assert out[:4] == [["code-row", "pw-hint", "mode"], "注册并登录", "POPEYE50", "name"]
    assert out[4] == [["/api/register", "register", {"name": "lily", "password": "secret-123", "code": "POPEYE50"}]]
    # logged in already: to the shelf -- unless here to sign up from an account that is handed around
    handout, own, friend = ({"name": "t", "role": "reader", "trial": True, "shared": True}, {"name": "l", "role": "reader", "trial": True, "own": True},
                            {"name": "amy", "role": "reader"})
    assert [run("", "open", handout), run("#signup", "open", handout), run("#invite=X", "open", handout)] == ["/", "", ""]
    assert [run("#signup", "open", u) for u in (own, friend, {"name": "boss", "role": "admin"})] == ["/", "/", "/"]
    assert run("#signup", "open", {"name": "one", "role": "reader", "mags": ["abc"], "shared": True}) == ""
    assert run("#signup", "open", {"name": "xm", "role": "reader", "trial": True}) == "/"   # one friend's own trial
    # sent here from an admin page while logged out: back there once logged in (only there)
    assert run("#next=admin", "shut")[-1] == "/admin.html" and run("#next=evil.example", "shut")[-1] == "/"
    assert run("#next=admin", "shut", {"name": "boss", "role": "admin"}) == "/admin.html"


def test_sign_up_entries_are_on_the_pages():
    login, index, app = (WEB / "login.html").read_text(), (WEB / "index.html").read_text(), APP.read_text()
    admin, admin_js = (WEB / "admin.html").read_text(), (WEB / "admin.js").read_text()
    for part in ('id="code-row" hidden', 'id="pw-hint" hidden', 'id="mode" hidden', 'id="go"', 'id="setup-hint" hidden'):
        assert part in login
    for part in ('id="unlock-open" hidden', 'id="unlock-shut"', 'href="/login.html#signup"', 'id="unlock-join" hidden'):
        assert part in index
    for part in ('id="inv-box" class="adm-sec" hidden', 'id="inv-scope"', 'id="inv-code"'):   # the admin's 用户 page
        assert part in admin
    assert "ME.signup = !!me.signup_all" in app and "unlockSignup(me.signup_all)" in app   # the dialog promises every issue
    assert '$("#inv-box").hidden = !j.signup' in admin_js


def test_admin_pages_never_handle_a_password():
    """The 用户 page has no password field and sends none: accounts and resets come back as a one-time link."""
    admin, admin_js = (WEB / "admin.html").read_text(), (WEB / "admin.js").read_text()
    assert 'type="password"' not in admin and "password:" not in admin_js and "genPassword" not in admin_js
    assert "login.html#setup=" in admin_js
    # 我的账号 (reader page): the owner's own change, old password first, with the header the server wants
    app = APP.read_text()
    assert '"/api/me/password"' in app and '"X-MagLens": "password"' in app
    # its 关闭 button closes the dialog even with a half-typed password (no browser validation in the way)
    assert '<form method="dialog" id="me-form" novalidate>' in (WEB / "index.html").read_text()


# The login page opened from a set-your-password link: asks whose account it is, then sets the password once.
SETUP = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const els = {}, el = id => els[id] || (els[id] = { id, hidden: !["name", "pw", "go", "err", "f"].includes(id),
  value: "", textContent: id === "setup-hint" ? "给这个账号设个密码。" : "", focus() {} });
var sent = [], replaced = "";
var document = { getElementById: el, title: "" };
var location = { hash: process.argv[2], replace(u) { replaced = u; } };
const ok = process.argv[3] === "ok";
var answers = { "/api/me": { user: JSON.parse(process.argv[4] || "null"), signup: true }, "/api/guest": { enabled: true } };
globalThis.fetch = async (url, opt) => {
  if (opt) {
    sent.push([url, opt.headers["X-MagLens"] || "", JSON.parse(opt.body)]);
    if (url === "/api/setup/check") return ok ? { ok: true, json: async () => ({ name: "lily" }) }
      : { ok: false, status: 400, json: async () => ({ detail: "这个链接用不了了" }) };
    return { ok: true, json: async () => ({}) };
  }
  return { ok: true, json: async () => answers[url] };
};
eval(src.replace('"use strict";', ""));
(async () => {
  await new Promise(r => setTimeout(r, 20));
  const out = [["code-row", "mode", "guest", "setup-hint"].filter(id => !el(id).hidden), el("name").value, el("name").readOnly,
               el("go").textContent, el("go").disabled, el("err").textContent, el("setup-hint").textContent, replaced];
  el("pw").value = "secret-123";
  await el("f").onsubmit({ preventDefault() {} });
  out.push(sent, replaced);
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_login_page_sets_a_password_from_a_link():
    run = lambda state, user=None: json.loads(subprocess.run(
        ["node", "-e", SETUP, str(WEB / "login.js"), "#setup=tok-123", state] + ([json.dumps(user)] if user else []),
        capture_output=True, text=True, check=True, timeout=20).stdout)
    shown, name, ro, go, disabled, error, hint, replaced, sent, after = run("ok")
    assert shown == ["setup-hint"] and (name, ro, disabled, error, replaced) == ("lily", True, False, "", "")
    assert sent == [["/api/setup/check", "setup", {"token": "tok-123"}],
                    ["/api/setup", "setup", {"token": "tok-123", "password": "secret-123"}]] and after == "/"
    # someone already logged in on this device: stays on the page, and is told whose place it takes
    out = run("ok", {"name": "boss", "role": "admin"})
    assert out[7] == "" and "boss" in out[6]
    # a link that can't be used: the reason, and back to the plain login form (a password set before still works)
    out = run("bad")
    assert (out[1], out[2], out[3], out[4]) == ("", False, "登录", False) and out[5].startswith("这个链接用不了了")
    assert out[0] == [] and out[8][-1][0] == "/api/login"


def test_shelf_has_topics():
    """The shelf's left side (wide screens) and its topic chips (narrow ones), #/t/<topic>, the theme line."""
    index, app, css = (WEB / "index.html").read_text(), APP.read_text(), (WEB / "style.css").read_text()
    assert '<aside id="side" aria-label="书架分区"></aside>' in index
    assert "const shelfTopic = ()" in app and "#\\/t\\/" in app and 'track("topic")' in app
    assert '<div class="th">' in app and "series-about" in app
    for rule in ("#side:not(:empty)", ".topic-grid", ".topic-chip", ".card .th"):
        assert rule in css, rule


def test_wardrobe_channel_wiring_and_csp():
    """The film wardrobe channel (#/wardrobe): topnav tab, main section, interactive pin hooks, and CSP clean."""
    index, app, css = (WEB / "index.html").read_text(), APP.read_text(), (WEB / "style.css").read_text()
    assert 'href="#/wardrobe" data-tab="wardrobe">电影衣橱</a>' in index
    assert '<main id="wardrobe" hidden>' in index
    assert "onclick=" not in index
    assert "openWardrobe(" in app and '"/api/wardrobe"' in app and "setWardrobeActive(" in app
    # an episode reads top down: the film and its people (each card jumps to their clothes), then the posters:
    # a rail grouped by kind, arrows and a swipe to change poster, pins, and the panel about the pin picked
    assert "film.synopsis" in app and "data-wgo=" in app and 'id="wx"' in app
    assert "data-wposter=" in app and "data-wstep=" in app and "data-wpin=" in app and "data-wwho=" in app
    assert "WD_GROUPS" in app and "wardrobeCrop(" in app
    for kind in ("official", "regional", "still", "in_film"):   # every kind the import keeps has a heading
        assert re.search(rf"WD_GROUPS = \{{[^}}]*\b{kind}:", app), kind
    # pins on the picture have a see-through fill until picked or pointed at (ring and number stay solid)
    assert re.search(r"\.wp-frame \.w-pin \{[^}]*background: var\(--w-pin-fill\)", css)
    assert re.search(r"\.wp-frame \.w-pin\.on \{[^}]*background: var\(--yellow\)", css)
    # pointing makes a pin solid only where there is a pointer: a tap leaves :hover stuck on a phone
    assert re.search(r"@media \(hover: hover\) and \(pointer: fine\) \{\s*\.wp-frame \.w-pin:hover \{ background: var\(--yellow\)", css)
    # a still keeps the panel beside it, like a poster; the panel keeps one width so paging never moves the text,
    # and the rail has no scrollbar (it fades at an end with more past it)
    assert ".wp.wide .wp-panel" not in css and 'style.setProperty("--wp-r"' in app
    assert re.search(r"\.wp \{[^}]*grid-template-columns: var\(--wp-rail\) minmax\(0, 1fr\) var\(--wp-side\)", css)
    # on one column the garment picked sits right under the picture; each person's looks open their picture
    assert 'id="wp-pick"' in app and "pickHere ? card" in app and 'data-wat="' in app
    # a redrawn control hands the focus on (after any click, and after an arrow key); only a key's moves the page
    # to it; the rail keeps its arrows
    assert re.search(r'addEventListener\("click", e => \{[^}]*wardrobeClick\(e\);\s*if \(back && !back\.isConnected\) wardrobeRefocus\(', app)
    assert re.search(r"wardrobeShowPoster\(to\);\s*if \(back && !back\.isConnected\) wardrobeRefocus\(", app)
    assert "rail && WD_ROW.matches && rail.scrollWidth > rail.clientWidth" in app   # only a row that scrolls keeps them
    assert 'WD_ROW = matchMedia("(max-width: 1199px)")' in app and "@media (max-width: 1199px)" in css
    assert "const back = (key ? document.activeElement : e.target)?.closest?.(WD_REFOCUS)" in app
    assert "wardrobeRefocus(back, false, key)" in app and "wardrobeRefocus(back, true, true)" in app
    # paging scrolls the rail to its thumb, never the page (the rail is above the picture on one column)
    assert "function wardrobeRailShow(t)" in app and "t.scrollIntoView(" not in app
    assert re.search(r"\.wp-rail \{[^}]*scrollbar-width: none", css) and ".wp-rail::-webkit-scrollbar { display: none; }" in css
    assert "wardrobeRailEnds" in app and ".wp-rail.more-down" in css
    assert 'classList.toggle("wide"' in app
    # beside a still, how to wear it goes under the still where there is room (on a wide screen only)
    assert 'id="wp-more" aria-live="polite"' in app and 'more.closest(".wp.wide") && !wardrobeNarrow()' in app
    assert ".wp-more:not(:empty)" in css
    assert re.search(r"@media not all and \(hover: hover\) and \(pointer: fine\) \{[^@]*\.wp-frame \.w-pin \{ background: var\(--w-pin-fill-touch\)", css)
    assert "--w-pin-fill:" in css and "--w-pin-fill-touch:" in css
    # the pager sits above the picture, where a wide still and a tall poster both start: it stays under the pointer
    assert 'class="wp-bar"' in app and app.index('class="wp-bar"') < app.index('class="wp-frame-wrap')
    # every entry (shelf banner, catalog, archive) counts the same way: pictures and looks
    assert "function wdCounts(e)" in app and "张图" in app and "wdCounts(e).split" in app   # banner, catalog: wdLine
    assert "[e.issue_no, wdCounts(e)]" in app   # the archive
    # the shelf banner and the catalog card say what the issue is about (its subtitle), not only who is in it
    assert "const line = ep.film?.subtitle || (ep.character_names" in app
    assert "const line = f.subtitle || (e.character_names" in app
    # ... with each count whole on a line, and no line starting with a 「·」 (held to what is before it)
    assert app.count("${wdLine(line, ") == 2 and ".wdisp .sub .n, .wcat-s .n { white-space: nowrap; }" in css
    assert 'function wdGlue(t) { return String(t).replace(/ ·/g, "\\u00a0·"); }' in app
    assert '<span class="wp-thumb-t">${wdSegs(b.label)}</span>' in app and "<b>${wdSegs(b.label)}</b>" in app
    assert ".w-seg { display: inline-block; }" in css and ".seg { display: inline-flex;" in css
    # the display font has a 期, but 期 only comes among other Chinese characters (「看本期速报」), where its one
    # ultra-bold glyph read as a black blot: the font's range leaves it out
    face = re.search(r"@font-face \{[^}]*\}", css).group(0)
    assert "DelaGothicOne-subset.woff2" in face and "unicode-range: U+20-7E" in face and "671F" not in face
    # one way to say how many issues there are; the archive under an issue is all of them (this one marked)
    assert "· 共 ${newsIssues.length} 期" in app and "· 共 ${wardrobeEpisodes.length} 期" in app
    assert "全部速报 · 共 ${issues.length} 期" in app and "全部电影衣橱 · 共 ${episodes.length} 期" in app
    assert "往期电影衣橱" not in app and "往期速报" not in app
    # the archive heading mixes Dela's digits with the Chinese fallback: the fallback heavy too
    assert re.search(r"\.narch-head \{[^}]*font-weight: 800; font-synthesis: none", css)
    assert "看本期衣橱 →" in app and "打开衣橱" not in app
    # two shelf banners side by side only where there is room for their titles and buttons
    assert re.search(r"@media \(max-width: 1279px\) \{\s*\.shelf-banners \{ grid-template-columns: 1fr; \}", css)
    for rule in (".shelf-banners", ".wdisp", ".wi-card", ".wi-look", ".wx-h", ".wp-rail", ".wp-frame", ".w-pin",
                 ".wp-nav", ".wp-crop", ".wp-panel", ".w-bridge"):
        assert rule in css, rule
    # changing poster slides it in, unless the reader asked for less motion; no tilted card behind the poster
    assert "@keyframes wp-in-r" in css and re.search(r"prefers-reduced-motion: reduce\) \{[^}]*\.wp-in-r", css)
    assert ".wp-frame-wrap::before" not in css
    # the picked person tab and garment must not fall back to the dark `button.on` look
    assert re.search(r"\.wp-tab\.on \{[^}]*background:", css) and re.search(r"\.wp-mini\.on \{[^}]*background:", css)
    # #/wardrobe is the catalog of films; every episode page links back to it
    assert "renderWardrobeCatalog(episodes, !!reqSlug)" in app and 'class="wh-all" href="#/wardrobe"' in app
    assert "这一期找不到了" in app   # a link to an episode that is gone says so on the catalog
    assert "#\\/wardrobe(?:\\/([^/?#]+))?/" in app   # a malformed one too (「Fjord」, 「fjord!」), not only a gone one
    for rule in (".wcat-grid", ".wcat-card", ".wcat-soon", ".wh-all"):
        assert rule in css, rule


def test_wardrobe_picture_area_reads_on():
    """The 2026-12-07 design review: what follows a pin on a phone, where the arrows are, who the pins belong to."""
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    # one column: who (tabs, not in the live region) and the garment under the picture; the picture's note and
    # source after the panel, so the garment, the rest of the look and how to wear it read on
    assert 'id="wp-tabs"' in app and "tabsAt.innerHTML = tabsHere ? tabs" in app
    assert "function wardrobeCapPlace()" in app and "if (wardrobeNarrow()) { if (cap.parentElement !== wp) wp.append(cap); }" in app
    assert 'querySelector(":scope > .wp-cap")?.remove()' in app   # a moved caption goes with its picture
    assert "wardrobeCapPlace(); renderWardrobePanel(WD.current);" in app   # and moves back on a wider window
    assert ".wp > .wp-cap { width: auto; margin-inline: 0; }" in css
    # the tabs show first names (three Gheorghius wrapped onto two lines); the others' pins are quieter
    assert "${esc(short(name))}</button>" in app
    assert "function wardrobePinsMark()" in app and app.count("wardrobePinsMark();") == 2
    assert ".wp-frame.ready .w-pin.other { opacity: .5; }" in css
    hov = css.index("@media (hover: hover) and (pointer: fine) {\n  .wp-frame .w-pin:hover")   # a mouse only: a tap sticks
    assert css.index(".wp-frame.ready .w-pin.other:hover { opacity: 1; }", hov) < css.index("\n}", hov)
    # :focus-visible only in a rule of its own (a browser without it drops the whole rule), outranking the two above
    assert ".wp-frame .w-pin.w-pin.w-pin:focus-visible { opacity: 1; pointer-events: auto; }" in css
    assert not re.search(r"[^}]*:not\(:focus-visible\)[^{]*\{", css)
    # pins wait for the picture (not on an empty frame on a slow line), and still come when it fails
    assert 'img.addEventListener("error", ready, { once: true })' in app
    assert ".wp-frame:not(.ready) .w-pin { opacity: 0; pointer-events: none; }" in css
    # beside the panel the picture and its pager keep to the column's left edge: the arrows stay put
    mq = css.index(".wp-frame-wrap, .wp-bar, .wp-cap, .wp-more, .wp-stage > .wp-hint { margin-inline: 0; }")
    mq = css.rindex("@media", 0, mq)
    assert css[mq:].startswith("@media not all and (max-width: 960px) {")
    assert css.index(".wp-frame-wrap, .wp-bar, .wp-cap, .wp-more, .wp-stage > .wp-hint { margin-inline: 0; }", mq) < css.index("}", mq)
    # a look picked on a person's card: to the picture when the rail runs across the top above it
    assert '$(WD_ROW.matches ? "#wp-stage" : "#wx")?.scrollIntoView(' in app and "scroll-margin-top: 12px" in css
    # a finger's arrows are 40px: the touch rule outranks the plain one written after it
    touch = css.index("@media not all and (hover: hover) and (pointer: fine)")
    assert css.index(".wp-bar .wp-nav button { position: relative; width: 40px; height: 40px; }", touch) > touch
    assert css.index(".wp-nav button {\n  width: 36px") > touch
    # 「推测」 is said once: a whole issue guessed has no badge on every card; a few have a key to the badge
    # (a whole issue guessed: in the header's facts at the top, which a jump from a person's card does not skip)
    assert "WD.allGuessed = guessed > 0 && guessed === tiers.length" in app
    assert 'WD.allGuessed && "单品 · 都是看图推测的' in app
    assert '!(WD.allGuessed && a.tier === "inferred")' in app and 'class="wx-note"' in app and ".wx-note {" in css
    # two people with the same first word keep their full names (the others stay short), on the tabs and the cards
    assert "return name => firsts.filter(f => f === wdShort(name)).length > 1 ? name : wdShort(name);" in app
    assert "const shortName = WD.shortName = wdShortIn(ep.characters.map(c => c.name));" in app   # once per issue
    assert "const short = WD.shortName || wdShort;" in app
    assert "wdShort(c.name)" not in app


def test_wardrobe_catalog_fills_its_row():
    """Three films fill a desktop row (one or two keep a third each, side by side); a card that big gets the poster
    in full where the small picture is soft, picked by the card's real width."""
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert "grid-template-columns: repeat(auto-fill, minmax(max(160px, calc((100% - 45px) / 3)), 1fr));" in css
    assert 'data-full="${wardrobeImgUrl(e.slug, e.poster_full)}"' in app and "data-thumb-w=" in app
    # a wide poster fills the 3:4 box's height; the choice is made again when the window changes
    assert "const need = Math.max(r.width, r.height * +img.dataset.ratio) * (window.devicePixelRatio || 1);" in app
    assert "if (need <= +img.dataset.thumbW * 1.25) continue;" in app and "img.src = img.dataset.full;" in app
    assert 'img.addEventListener("error", () => { img.src = small; }, { once: true });' in app   # back to the small one
    assert 'addEventListener("resize", () => { wardrobeRailEnds(); wardrobeStick(); wardrobeCatalogPics(); });' in app
    assert ".wcat-art img.poster { object-fit: cover;" in css   # (what the sum above counts on)
    assert "const WD_THUMB = 640;" in app
    import maglens.wardrobe as wardrobe   # the small picture's size the srcset counts on
    assert wardrobe.THUMB_EDGE == 640


def test_wardrobe_lightbox_pages_the_issue():
    """The zoom button (or a garment's crop) opens every picture of the issue; a sticker opens alone. Closing it on
    another picture leaves the page on that one, the focus on its zoom button."""
    app = (WEB / "app.js").read_text(encoding="utf-8")
    assert "WD.lbAll || WD.gallery" in app and "if (ep && idx < WD.stageLen)" in app
    assert "WD.lbAll = WD.boards.flatMap(" in app and "WD.lbAll = null;" in app
    assert "if (seen !== undefined && seen !== WD.pi && WD.current" in app and "wardrobeShowPoster(seen);" in app
    # only when the reader closed it: a route change (back to the catalog, another issue) leaves the old page alone
    assert "const seen = follow === true && lb" in app
    for call in ('$("#nlb-close").addEventListener("click", () => closeNewsLightbox(true));',
                 'if (e.target === $("#news-lb")) closeNewsLightbox(true); });', 'if (e.key === "Escape") closeNewsLightbox(true);'):
        assert call in app, call
    assert 'title: `${film} · ${b.label}${name === b.drawing ? " · 手绘" : ""}`' in app   # as on the stage


def test_wardrobe_archive_posters_upright():
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert '<section class="narch w-narch">' in app and ".w-narch .narch-card img.poster { aspect-ratio: 2 / 3;" in css
    # an old issue's wide scene picture keeps its shape
    arch = app[app.index('<section class="narch w-narch">'):]
    arch = arch[:arch.index("</section>")]
    assert '<img loading="lazy" alt=""${e.poster_thumb ? ` class="poster"` : ""} src="${wardrobeImgUrl(e.slug, art)}">' in arch


def test_wardrobe_tablet_person_cards():
    """A tablet held upright: person cards one a row, picture left and words right, as on a phone."""
    css = (WEB / "style.css").read_text(encoding="utf-8")
    mq = css.index("@media (max-width: 960px) {")
    tablet = css[mq:css.index("@media (max-width: 720px) {", mq)]
    assert ".wi-cards { grid-template-columns: minmax(0, 1fr);" in tablet and "width: 168px; height: 210px;" in tablet
    assert ".wi-face { width: 104px; height: 132px; }" in css   # a phone's


def test_wardrobe_person_cards_follow_count():
    """An issue has only its main people, however many: one, two or four are wide cards (the picture beside the
    words) in two columns; three, or five and more, three columns."""
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert '<div class="wi-cards${[1, 2, 4].includes(people.length) ? " row" : ""}" data-n="${people.length}">' in app
    desk = css[css.index("@media not all and (max-width: 960px) {\n  .wi-cards.row"):]
    desk = desk[:desk.index("\n}\n")]
    for rule in (".wi-cards.row { grid-template-columns: repeat(2, minmax(0, 1fr)); }",
                 '.wi-cards[data-n="1"] { grid-template-columns: minmax(0, 760px); }',
                 ".wi-cards.row .wi-card { flex-direction: row;"):
        assert rule in desk, rule
    assert ".wi-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));" in css


def test_wardrobe_rail_thumbs_level():
    """In the row of thumbs (a phone, a tablet, a narrow desktop), a group's name (正式海报, 剧照…) no longer pushes
    the thumb that opens the group below the others: every thumb keeps its line."""
    css = (WEB / "style.css").read_text(encoding="utf-8")
    mq = css.index("@media (max-width: 1199px) {\n  .wp { --wp-side")
    row = css[mq:css.index("\n}\n", mq)]
    assert ".wp-thumb { flex: none; width: 72px; position: relative; padding-top: 19px; }" in row
    assert "display: block; position: absolute; top: 0; left: 0; margin: 0;" in row
    assert "line-height: 14px;" in row


def test_shelf_and_news_details():
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    # a news date no issue has shows the latest, and says so (as the wardrobe does)
    assert "const missing = !!reqDate && target !== reqDate;" in app and "这一期找不到了，先看最新一期。" in app
    assert 'history.replaceState(null, "", `#/news/${target}`)' in app and "#\\/news(?:\\/([^/?#]+))?" in app
    # a late answer for an earlier visit is dropped, as the wardrobe does
    assert "const req = ++NEWS.req, stale = () => req !== NEWS.req" in app
    news = app[app.index("async function openNews("):app.index("function renderNewsIssue(")]
    assert news.count("if (stale()) return;") >= 4
    # small grey labels on the shelf and in the news are readable (ink3 was under 3:1)
    for sel in (".side-k {", "#side .n {", ".topic-chip .n {", ".nsec-head .nsec-en {"):
        rule = css[css.index(sel):css.index("}", css.index(sel))]
        assert "var(--ink2)" in rule and "var(--ink3)" not in rule, sel
    # the news lead card's two layouts meet with no gap at a fractional width (browser zoom)
    assert "@media (min-width: 921px)" not in css and "@media not all and (max-width: 920px)" in css
    # the news banner's edges show in dark mode, like the wardrobe banner's
    ndisp = css[css.index(".ndisp {"):css.index("}", css.index(".ndisp {"))]
    assert "var(--w-edge)" in ndisp and "var(--hard)" not in ndisp
    # a bold heading in the news and the wardrobe on Chinese Windows is YaHei, not SimSun's faked bold; the reader's
    # titles and quotes keep the plain serif stack
    assert re.search(r'--serif-head: [^;]*"Microsoft YaHei", serif;', css) and "YaHei" not in re.search(r"--serif: [^;]*;", css).group(0)
    assert ".t-title .zh { font-family: var(--serif);" in css and ".t-quote .zh { font-family: var(--serif);" in css
    wh = css.index(".wh h1 {")
    assert "font-family: var(--serif-head)" in css[wh:css.index("}", wh)]
    # the news banner's button is as heavy as the wardrobe's (its text is all fallback now, 期 included)
    assert re.search(r"\.ndisp \.go \{[^}]*font-weight: 800; font-synthesis: none", css)
    assert re.search(r"\.ndisp \.go \{[^}]*color: var\(--on-color\)", css)
    assert re.search(r"\.ndisp \.sticker \{[^}]*color: var\(--on-color\)", css)


DIALOG_FB = r"""
const fs = require("fs");
const app = fs.readFileSync(process.argv[1], "utf8");
const start = app.indexOf("const mqOn = ");
const end = app.indexOf("\nconst SHEET = ");
const code = app.slice(start, end);
let bd = null, focused = null, openList = [];
const trigger = { isConnected: true, focus() { focused = "trigger"; } };
var document = {
  activeElement: trigger,
  querySelector(s) { return s === "#dlg-backdrop" ? bd : s === "dialog.dlg-fb[open]" ? openList[0] || null : null; },
  querySelectorAll(s) { return s === "dialog.dlg-fb[open]" ? openList.slice() : []; },
  createElement(tag) { return { tag, id: "", hidden: false, onclick: null }; },
  body: { appendChild(el) { bd = el; } },
};
const $ = s => document.querySelector(s);
eval(code.replace(/^const /gm, "var "));
// 1) mqOn supports both addEventListener and legacy addListener (Safari 13.4)
const got = [];
mqOn({ addEventListener(e, fn) { got.push(["new", e]); fn(); } }, () => got.push("ran1"));
mqOn({ addListener(fn) { got.push(["old"]); fn(); } }, () => got.push("ran2"));
// 2) native <dialog> path
let nativeCalls = [];
const nat = { open: false, showModal() { this.open = true; nativeCalls.push("show"); }, close() { this.open = false; nativeCalls.push("close"); } };
openDlg(nat); openDlg(nat); const natOpen = isDlgOpen(nat); closeDlg(nat);
// 3) fallback path (Safari < 15.4: no showModal / close)
function makeFb(name) {
  const listeners = {}, fmListeners = {};
  let bindCount = 0;
  const d = {
    name, attrs: new Set(), classes: new Set(), tabIndex: -1,
    hasAttribute(k) { return this.attrs.has(k); },
    setAttribute(k) { this.attrs.add(k); if (k === "open" && !openList.includes(this)) openList.push(this); },
    removeAttribute(k) { this.attrs.delete(k); if (k === "open") openList = openList.filter(x => x !== this); },
    classList: { add(c) { d.classes.add(c); }, remove(c) { d.classes.delete(c); } },
    querySelectorAll() { return [{ addEventListener(ev, fn) { fmListeners[ev] = fn; } }]; },
    addEventListener(ev, fn) { bindCount++; listeners[ev] = fn; },
    focus() { focused = name; document.activeElement = d; },
    _listeners: listeners, _fm: fmListeners, _binds: () => bindCount,
  };
  return d;
}
const fb = makeFb("fb1"), fb2 = makeFb("fb2");
openDlg(fb);
const fbOpen = isDlgOpen(fb), bdShown = bd && !bd.hidden, fbCls = fb.classes.has("dlg-fb"), dlgFocused = focused;
// non-cancel click inside dialog must not preventDefault or close
let nonCancelPrev = false;
fb._listeners.click({ target: { closest: () => null }, preventDefault() { nonCancelPrev = true; } });
const stillOpen = isDlgOpen(fb);
// form[method="dialog"] submit closes without reloading
let prevented = false;
fb._fm.submit({ preventDefault() { prevented = true; } });
const afterSubmit = isDlgOpen(fb), bdHidden = bd && bd.hidden, refocused = focused;
// cancel button click closes and second open does not duplicate listeners
openDlg(fb);
let cancelPrev = false;
fb._listeners.click({ target: { closest: s => s.includes("cancel") }, preventDefault() { cancelPrev = true; } });
const afterCancel = isDlgOpen(fb), bindsAfterReopen = fb._binds();
// opening dialog B while dialog A is open replaces A and preserves the original trigger focus
document.activeElement = trigger; focused = null;
openDlg(fb);
openDlg(fb2);
const replacedA = !isDlgOpen(fb) && isDlgOpen(fb2);
bd.onclick();
const afterBackdrop = isDlgOpen(fb2), restoredTrigger = focused;
console.log(JSON.stringify({ got, nativeCalls, natOpen, natClosed: !isDlgOpen(nat),
  fbOpen, bdShown, fbCls, dlgFocused, nonCancelPrev, stillOpen, prevented, afterSubmit, bdHidden, refocused,
  cancelPrev, afterCancel, bindsAfterReopen, replacedA, afterBackdrop, restoredTrigger }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_dialog_and_matchmedia_fallback_for_older_safari():
    """Safari / iPadOS < 15.4 has no <dialog>.showModal() (and 13.4 has no MediaQueryList.addEventListener):
    every dialog goes through openDlg/closeDlg/isDlgOpen and falls back cleanly without reloading the page."""
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    login = (WEB / "login.html").read_text(encoding="utf-8")
    # Every dialog open/close in app.js goes through the helpers (only openDlg/closeDlg touch native methods)
    assert app.count(".showModal(") == 1 and app.count(".close(") == 1
    for mq in ("LANDPHONE", "WIDE", "SHEET.mq", "WD_NARROW"):
        assert f"{mq}.addEventListener" not in app
    assert "dialog:not([open]) { display: none; }" in css
    assert "#dlg-backdrop {" in css and "dialog.dlg-fb[open] {" in css and "max-height: calc(100% - 24px)" in css
    assert "height: auto; min-height: 100%;" in login
    out = json.loads(subprocess.run(["node", "-e", DIALOG_FB, str(APP)], capture_output=True, text=True, check=True).stdout)
    assert out["got"] == [["new", "change"], "ran1", ["old"], "ran2"]
    assert out["nativeCalls"] == ["show", "close"] and out["natOpen"] and out["natClosed"]
    assert out["fbOpen"] and out["bdShown"] and out["fbCls"] and out["dlgFocused"] == "fb1"
    assert not out["nonCancelPrev"] and out["stillOpen"]
    assert out["prevented"] and not out["afterSubmit"] and out["bdHidden"] and out["refocused"] == "trigger"
    assert out["cancelPrev"] and not out["afterCancel"] and out["bindsAfterReopen"] == 1
    assert out["replacedA"] and not out["afterBackdrop"] and out["restoredTrigger"] == "trigger"


TAP_BOX = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
var S = { selecting: false, tap: "sheet" };
var SHEET = { lvl: 0 };
var _sheet = false, _spread = false, _touch = false, _tapUi = false;
var sheetOn = () => _sheet, spreadOn = () => _spread, isTouchTap = () => _touch, tapUiOn = () => _tapUi;
var $ = () => null;
var log = [];
var sheetActTimer = 0;
function showBubble(n, id) { log.push(["bubble", n, id]); }
function closeBubble() { log.push(["close"]); }
function setSheet(l) { SHEET.lvl = l; log.push(["sheet", l]); }
function activate(n, id, sc) { log.push(["act", n, id, sc]); }
function toText(n, id) { log.push(["toText", n, id]); }
var _timers = new Map(), _tid = 1;
var setTimeout = fn => { const id = _tid++; _timers.set(id, fn); return id; };
var clearTimeout = id => _timers.delete(id);
const flushTimers = () => { for (const [id, fn] of [..._timers]) { _timers.delete(id); fn(); } };
eval(src.match(/function tapBox\([\s\S]*?\n\}\n/)[0]);
eval(src.match(/function nearestBox\([\s\S]*?\n\}\n/)[0]);
eval(src.match(/function scrollToY\([\s\S]*?\n\}\n/)[0]);
eval(src.match(/function scrollChildIntoView\([\s\S]*?\n\}\n/)[0]);
const run = (sheet, spread, touch, tap, lvl = 0, tapUi = touch || sheet) => {
  log = []; _timers.clear(); _sheet = sheet; _spread = spread; _touch = touch; _tapUi = tapUi; S.tap = tap; SHEET.lvl = lvl;
  tapBox(3, "b1", {});
  flushTimers();
  return log;
};
// Test rapid double tap in sheet mode cancels first 300ms timer
const rapidSheet = (() => {
  log = []; _timers.clear(); _sheet = true; _spread = false; _touch = true; _tapUi = true; S.tap = "sheet"; SHEET.lvl = 0;
  tapBox(3, "b0", {});
  tapBox(3, "b1", {});
  flushTimers();
  return log;
})();
// Test nearestBox hit-slop (including clipping out off-screen/trimmed boxes)
const mkBx = (id, l, t, r, b) => ({ dataset: { id }, getBoundingClientRect: () => ({ left: l, top: t, right: r, bottom: b, width: r - l, height: b - t }) });
const pg = { querySelectorAll: () => [mkBx("tiny", 100, 100, 160, 106), mkBx("far", 100, 150, 200, 180), mkBx("zero", 120, 108, 120, 108), mkBx("clipped", 100, 586, 200, 598)] };
const clip = { left: 0, top: 48, right: 400, bottom: 582 };
const nearHit = nearestBox(pg, 130, 115, 18, clip)?.dataset.id || null;
const nearMiss = nearestBox(pg, 130, 130, 18, clip)?.dataset.id || null;
const nearClipped = nearestBox(pg, 150, 578, 18, clip)?.dataset.id || null;
// Test scrollChildIntoView keeps the TOP of tall blocks (> container height) in view
const tallScroll = (() => {
  let scrolledTo = null;
  const box = { scrollTop: 0, getBoundingClientRect: () => ({ top: 48, bottom: 768, height: 720 }), scrollTo({ top }) { scrolledTo = top; } };
  const tallChild = { getBoundingClientRect: () => ({ top: 290, bottom: 2008, height: 1718 }) };
  scrollChildIntoView(box, tallChild, 10, true);
  return scrolledTo;
})();
// Test visiblePages enforces single page under sheetOn() even when S.spread === "all"
var WIDE = { matches: false };
var S2 = { page: 2, spread: "all", mag: { pages: 8, skip: [], spreads: null } };
const pick = re => src.match(re)[0];
const vpOut = (() => {
  let S = S2;
  let autoSpread = () => false;
  let posOf = p => S.order.indexOf(p);
  S.order = [0, 1, 2, 3, 4, 5, 6, 7];
  eval(pick(/function visiblePages\(\) \{[\s\S]*?\n\}/));
  _sheet = true;
  const portrait = visiblePages();
  _sheet = false;
  const landscape = visiblePages();
  return { portrait, landscape };
})();
// Test positionBubble across 1x layouts, scrolled spread, and 2x-3.5x pinch-zoom visualViewport clamping
const posCases = (() => {
  let _vv = null, _L = null, _rd = null, _sh = false, _pagerH = 38, _thumbsH = 74, _rightH = 64;
  var window = { get visualViewport() { return _vv; } };
  var sheetOn = () => _sh, sheetLevels = () => [64, 488, 896];
  var SHEET = { lvl: 0 };
  var $ = s => s === "#left" ? { getBoundingClientRect: () => _L }
    : s === "#reader" ? { getBoundingClientRect: () => _rd, style: { getPropertyValue: () => "64px" } }
    : s === "#right" ? { offsetHeight: _rightH }
    : s === "#pager" ? { offsetHeight: _pagerH }
    : s === "#thumbs" ? { offsetHeight: _thumbsH } : null;
  eval(src.match(/function positionBubble\([\s\S]*?\n\}\n/)[0]);
  const check = (L, rd, elR, vv, sh = false, bubH = 140) => {
    _L = L; _rd = rd; _vv = vv; _sh = sh;
    const bub = { style: {}, classes: new Set(), classList: { add(c) { this.s.add(c); }, remove(c) { this.s.delete(c); } },
      get offsetHeight() { return Math.min(bubH, parseFloat(this.style.maxHeight) || bubH); } };
    bub.classList.s = bub.classes;
    positionBubble(bub, { isConnected: true, getBoundingClientRect: () => elR });
    const l = bub.classes.has("wide") ? parseFloat(bub.style.left) : 10;
    const w = bub.classes.has("wide") ? parseFloat(bub.style.width) : L.width - 20;
    const t = parseFloat(bub.style.top), h = bub.offsetHeight;
    return { absL: Math.round((L.left + l) * 10) / 10, absR: Math.round((L.left + l + w) * 10) / 10,
      absT: Math.round((L.top + t) * 10) / 10, absB: Math.round((L.top + t + h) * 10) / 10, maxH: parseFloat(bub.style.maxHeight) };
  };
  return {
    iphone2x: check({ left: 0, right: 375, top: 48, bottom: 812, width: 375, height: 764 }, { top: 48, bottom: 812 },
      { left: 190, right: 230, top: 220, bottom: 240 }, { scale: 2, offsetLeft: 180, offsetTop: 150, width: 187.5, height: 406 }, true),
    ipadPort2x: check({ left: 0, right: 768, top: 48, bottom: 1024, width: 768, height: 976 }, { top: 48, bottom: 1024 },
      { left: 400, right: 440, top: 300, bottom: 320 }, { scale: 2, offsetLeft: 380, offsetTop: 200, width: 384, height: 512 }, true),
    ipadSpread25x: check({ left: 0, right: 1024, top: 48, bottom: 712, width: 1024, height: 664 }, { top: 48, bottom: 768 },
      { left: 600, right: 650, top: 260, bottom: 280 }, { scale: 2.5, offsetLeft: 580, offsetTop: 120, width: 409.6, height: 307.2 }, false),
    ipadSpread25xTall: check({ left: 0, right: 1024, top: 48, bottom: 712, width: 1024, height: 664 }, { top: 48, bottom: 768 },
      { left: 320, right: 420, top: 150, bottom: 400 }, { scale: 2.5, offsetLeft: 40, offsetTop: 120, width: 409.6, height: 307.2 }, false),
    android3x: check({ left: 0, right: 360, top: 48, bottom: 640, width: 360, height: 592 }, { top: 48, bottom: 640 },
      { left: 250, right: 270, top: 200, bottom: 220 }, { scale: 3, offsetLeft: 240, offsetTop: 150, width: 120, height: 213 }, true),
    android35x: check({ left: 0, right: 360, top: 48, bottom: 640, width: 360, height: 592 }, { top: 48, bottom: 640 },
      { left: 260, right: 280, top: 200, bottom: 220 }, { scale: 3.5, offsetLeft: 250, offsetTop: 150, width: 103, height: 183 }, true),
    scrolledSpread: check({ left: 0, right: 1024, top: -272, bottom: 392, width: 1024, height: 664 }, { top: 48, bottom: 768 },
      { left: 550, right: 750, top: 180, bottom: 210 }, null, false, 360),
  };
})();
// Test real noteTouch / notePtr / isMouseHover / isTouchTap (WebKit #214609 phantom mouse, hybrid trackpad, Apple Pencil)
const ptrCases = (() => {
  let now = 10000, coarse = false;
  const RealDate = Date, wl = {}, dl = {}, classes = new Set();
  const DateMock = { now: () => now };
  var window = { addEventListener(e, fn) { wl[e] = fn; } };
  var document = { addEventListener(e, fn) { dl[e] = fn; }, documentElement: { classList: { add: c => classes.add(c), contains: c => classes.has(c) } } };
  var matchMedia = () => ({ matches: coarse });
  var sheetOn = () => false;
  const block = src.slice(src.indexOf("let lastTouch = 0"), src.indexOf("// ---------------------------------------------------------------- routing"));
  eval(block.replace(/\bDate\.now\(\)/g, "DateMock.now()").replace(/^(let|const) /gm, "var "));
  // 1) Pure desktop mouse
  dl.pointerdown({ pointerType: "mouse" }); dl.pointerup({ pointerType: "mouse" });
  const deskTap = isTouchTap(), deskHov = isMouseHover({ pointerType: "mouse" }), deskUi = tapUiOn();
  // 2) WebKit #214609: touch tap followed 10ms later by phantom mouse pointerenter/pointerdown/pointerup
  now += 2000; wl.touchstart(); wl.touchend();
  now += 10; dl.pointerdown({ pointerType: "mouse" }); dl.pointerup({ pointerType: "mouse" });
  const wkTap = isTouchTap(), wkHov = isMouseHover({ pointerType: "mouse" }), wkUi = tapUiOn();
  // 3) Hybrid iPad: >800ms after touch, real trackpad click
  now += 900; dl.pointerdown({ pointerType: "mouse" }); dl.pointerup({ pointerType: "mouse" });
  const hybTap = isTouchTap(), hybHov = isMouseHover({ pointerType: "mouse" }), hybUi = tapUiOn();
  // 4) Apple Pencil
  now += 2000; dl.pointerdown({ pointerType: "pen" }); dl.pointerup({ pointerType: "pen" });
  const penTap = isTouchTap();
  return { deskTap, deskHov, deskUi, wkTap, wkHov, wkUi, hybTap, hybHov, hybUi, penTap };
})();
console.log(JSON.stringify({
  phoneBubble: run(true, false, true, "bubble"),
  phoneSheet: run(true, false, true, "sheet", 0),
  ipadSpreadTouchSheet: run(false, true, true, "sheet"),
  ipadSpreadTouchBubble: run(false, true, true, "bubble"),
  ipadSingleTouchBubble: run(false, false, true, "bubble"),
  ipadSingleTouchSheet: run(false, false, true, "sheet"),
  ipadHybridTrackpadBubble: run(false, false, false, "bubble", 0, true),
  ipadHybridSpreadTrackpadBubble: run(false, true, false, "bubble", 0, true),
  desktopSpreadMouse: run(false, true, false, "bubble", 0, false),
  desktopSingleMouse: run(false, false, false, "bubble", 0, false),
  nearHit, nearMiss, nearClipped, rapidSheet, tallScroll, vpOut, posCases, ptrCases,
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_ipad_tap_to_read_and_safari14_inset_compat():
    """Safari <= 14.0.x (iPadOS <= 14.4) drops CSS `inset:` and flex `gap`; iPad touch taps must avoid
    hover traps, support nearest-box touch slop, handle hybrid trackpad + explicit 点读, stay single-page
    in sheet-ui, clamp #bubble inside visualViewport on pinch-zoom, and never call scrollIntoView(options)
    inside reader activate/render."""
    app = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    # No CSS `inset:` property anywhere (box-shadow: inset and env(safe-area-inset-*) are fine)
    assert re.findall(r"(?:^|[;{\s])inset\s*:", css) == []
    assert ".ov { position: absolute; top: 0; right: 0; bottom: 0; left: 0; }" in css
    assert "#left {" in css and "position: relative;" in css.split("#left {")[1].split("}")[0]
    assert "@media (hover: none), (pointer: coarse) { #btn-tap.phone-only { display: inline-block; } }" in css
    assert "html.sheet-ui #divider, html.sheet-ui #pager, html.sheet-ui #thumbs, html.sheet-ui #btn-spread { display: none; }" in css
    assert "html.sheet-ui #stage, html.sheet-ui #stage .bx, html.sheet-ui #panel { touch-action: manipulation; touch-action: pan-y pinch-zoom;" in css
    assert "#pager .seg { border-color: #555; flex: none; }" in css
    assert "@media (max-width: 1120px) and (min-height: 501px)" in css
    assert "border: 2px solid var(--w-edge);" in css.split("#bubble {")[1].split("}")[0]
    assert "border: 2px solid var(--w-edge);" in css.split("#pop {")[1].split("}")[0]
    assert ".mode-zh .blk .ja, .mode-ja .blk.has-ja .zh { display: none; }" in css
    assert "el.onmouseenter" not in app and "el.onmouseleave" not in app
    assert "isMouseHover(e)" in app and "Date.now() - lastTouch > 800" in app
    assert "blk.scrollIntoView(" not in app and "cur.scrollIntoView(" not in app
    assert "overscroll-behavior: contain;" in css.split("#bubble {")[1].split("}")[0]
    # Reader single-row flex toolbars avoid flex `gap` (unsupported in Safari 14.0.x / iPadOS 14.4)
    for sel in ("#bar {", "#home {", "#tools {", "#pager {", "#pager .zoom {", "#thumbs {", "#totop {", ".phead {", "#user {", "#grab .peek {", "#topnav {"):
        rule = css[css.index(sel):css.index("}", css.index(sel))]
        assert "gap:" not in rule, sel
    out = json.loads(subprocess.run(["node", "-e", TAP_BOX, str(APP)], capture_output=True, text=True, check=True).stdout)
    assert out["phoneBubble"] == [["bubble", 3, "b1"]]
    assert out["phoneSheet"] == [["sheet", 1], ["act", 3, "b1", False], ["act", 3, "b1", True]]
    assert out["ipadSpreadTouchSheet"] == [["bubble", 3, "b1"]]
    assert out["ipadSpreadTouchBubble"] == [["bubble", 3, "b1"]]
    assert out["ipadSingleTouchBubble"] == [["bubble", 3, "b1"]]
    assert out["ipadSingleTouchSheet"] == [["close"], ["act", 3, "b1", True]]
    assert out["ipadHybridTrackpadBubble"] == [["bubble", 3, "b1"]]
    assert out["ipadHybridSpreadTrackpadBubble"] == [["bubble", 3, "b1"]]
    assert out["desktopSpreadMouse"] == [["close"], ["act", 3, "b1", True], ["toText", 3, "b1"]]
    assert out["desktopSingleMouse"] == [["close"], ["act", 3, "b1", True]]
    assert out["nearHit"] == "tiny" and out["nearMiss"] is None and out["nearClipped"] is None
    assert out["rapidSheet"] == [["sheet", 1], ["act", 3, "b0", False], ["act", 3, "b1", False], ["act", 3, "b1", True]]
    assert out["tallScroll"] == 232  # aligns top (290 - 48 - 10), never bottom (1250)
    assert out["vpOut"] == {"portrait": [2], "landscape": [1, 2]}
    pc = out["posCases"]
    assert 180 <= pc["iphone2x"]["absL"] and pc["iphone2x"]["absR"] <= 367.5
    assert 380 <= pc["ipadPort2x"]["absL"] and pc["ipadPort2x"]["absR"] <= 764
    assert 580 <= pc["ipadSpread25x"]["absL"] and pc["ipadSpread25x"]["absR"] <= 989.6
    assert 40 <= pc["ipadSpread25xTall"]["absL"] and pc["ipadSpread25xTall"]["absR"] <= 449.6
    assert 240 <= pc["android3x"]["absL"] and pc["android3x"]["absR"] <= 360
    assert 250 <= pc["android35x"]["absL"] and pc["android35x"]["absR"] <= 353
    assert 48 <= pc["scrolledSpread"]["absT"] and pc["scrolledSpread"]["absB"] <= 280
    ptr = out["ptrCases"]
    assert ptr["deskTap"] is False and ptr["deskHov"] is True and ptr["deskUi"] is False
    assert ptr["wkTap"] is True and ptr["wkHov"] is False and ptr["wkUi"] is True
    assert ptr["hybTap"] is False and ptr["hybHov"] is True and ptr["hybUi"] is True
    assert ptr["penTap"] is True


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_frontend_audit_fixes_safari14_reader_and_admin():
    """Regression checks for the 2026-12-12 frontend audit: default-deny reader class, zero JS lookbehinds
    (Safari < 16.4), Safari 14 aspect-ratio fallbacks, landscape phone side-by-side reader, lazy #thumbs,
    single Retina page-image download, shared-account localPos isolation, wardrobe sticker lightbox, and
    admin signupBars rolling-window total."""
    index = (WEB / "index.html").read_text(encoding="utf-8")
    app = APP.read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")
    admin_js = (WEB / "admin.js").read_text(encoding="utf-8")
    admin_css = (WEB / "admin.css").read_text(encoding="utf-8")
    login_js = (WEB / "login.js").read_text(encoding="utf-8")

    # 1. Default-deny admin chrome before /api/me resolves
    assert '<html lang="zh-CN" class="role-reader">' in index

    # 2. Safari < 16.4 rejects JS regex lookbehinds at parse time; Safari < 14.1 drops CSS `inset:`
    for name, src in (("app.js", app), ("admin.js", admin_js), ("login.js", login_js)):
        assert "(?<" not in src, f"JS lookbehind in {name}"
    assert re.findall(r"(?:^|[;{\s])inset\s*:", css + "\n" + admin_css) == []

    # 3. Safari 14 aspect-ratio fallback, landscape phone side-by-side reader, 360px bar hiding empty #crumb
    assert "@supports not (aspect-ratio: 1) {" in css and ".wp-frame { height: 0; padding-top:" in css
    land = css[css.index("@media (max-height: 500px) and (orientation: landscape) {"):]
    land = land[:land.index("\n}\n")]
    assert "#reader { flex-direction: row; }" in land and "#left { flex: 1 1 58% !important; height: auto; }" in land
    assert "#bar:not(.reading) #crumb { display: none; }" in css
    assert "color-scheme: light dark;" in css
    assert "#adm { height: calc(100% - var(--top));" in admin_css

    # 4. Lazy #thumbs (data-src + IntersectionObserver), single-download render(), glossary cap, no window.retry
    assert 'data-src="/api/mag/' in app and "IntersectionObserver" in app
    assert '<img draggable="false">' in app
    assert "const GLOSS_LIMIT = 200;" in app
    assert "window.retry" not in app
    assert "clearPolls()" in app and "clearNewsRetry()" in app and "closeAllDlgs()" in app
    assert "const startedSetup = !!setupToken;" in login_js

    # 5. Wardrobe sticker (idx >= WD.stageLen) opens alone in lightbox
    assert "else if (WD.gallery[idx]) {\n    WD.lbAll = [WD.gallery[idx]];\n    at = 0;\n  }" in app

    # 6. Shared account localPos isolation + admin signupBars rolling window covers oldest partial Beijing day
    check_js = r"""
const fs = require("fs");
const app = fs.readFileSync(process.argv[1], "utf8");
const adm = fs.readFileSync(process.argv[2], "utf8");
// Evaluate localPos + rememberPos with mocked store/ME
const mem = {};
var store = { get: (k, d) => (k in mem ? mem[k] : d), set: (k, v) => { mem[k] = v; } };
var ME = { auth: true, user: { name: "alice", role: "reader" } };
var RS = { skew: 0, pending: null, timer: 0, SAVE_AFTER: 1500 };
function flushPos() {}
eval(app.match(/const syncOn = .*\n/)[0].replace("const", "var"));
eval(app.match(/function localPos\([\s\S]*?\n\}\n/)[0]);
eval(app.match(/function rememberPos\([\s\S]*?\n\}\n/)[0]);
rememberPos("m1", 12);
const alicePos = localPos("m1")?.page;
ME.user = { name: "pub", role: "reader", shared: true };
const sharedSeesAlice = localPos("m1");
rememberPos("m2", 5);
ME.user = { name: "bob", role: "reader" };
const bobSeesShared = localPos("m2")?.page;
const bobSeesAlice = localPos("m1");
// Evaluate signupBars in admin.js when rolling 7-day window overlaps 8 Beijing calendar days
var D = { hours: 168 };
var esc = s => String(s);
eval(adm.match(/function signupBars\([\s\S]*?\n\}\n/)[0]);
const BJ = 8 * 3600e3, nowBj = Date.now() + BJ;
const d0 = new Date(nowBj - 7 * 86400e3).toISOString().slice(0, 10);
const d7 = new Date(nowBj).toISOString().slice(0, 10);
const html = signupBars({ [d0]: 2, [d7]: 3 });
const bars = (html.match(/class="d-bar"/g) || []).length;
console.log(JSON.stringify({ alicePos, sharedSeesAlice, bobSeesShared, bobSeesAlice, bars, hasOldest: html.includes(d0), hasNewest: html.includes(d7) }));
"""
    out = json.loads(subprocess.run(["node", "-e", check_js, str(APP), str(WEB / "admin.js")],
                                    capture_output=True, text=True, check=True).stdout)
    assert out["alicePos"] == 12
    assert out["sharedSeesAlice"] is None   # shared account never reads a private account's local progress
    assert out["bobSeesShared"] == 5        # shared account writes anonymous local progress (who="")
    assert out["bobSeesAlice"] is None
    assert out["bars"] == 8 and out["hasOldest"] and out["hasNewest"]

    # 7. login.html keeps viewport vertical centering; app.js & admin.js issueKey/issueNo match library.py;
    #    openReader() triggers pollProgress() when P.last is not seeded yet
    login_html = (WEB / "login.html").read_text(encoding="utf-8")
    assert "min-height: 100vh;" in login_html and "min-height: 100dvh;" in login_html
    assert "if (!P.last && !P.failed) pollProgress();" in app
    issue_js = r"""
const fs = require("fs");
const app = fs.readFileSync(process.argv[1], "utf8");
eval(app.match(/const issueKey = .*\n/)[0].replace("const", "var"));
eval(app.match(/const issueNo = .*\n/)[0].replace("const", "var"));
const titles = ["POPEYE 2026.12", "BRUTUS 2026No.99", "POPEYE 2026 (2)", "BRUTUS_No.1061", "POPEYE 2026 Vol.15"];
console.log(JSON.stringify(titles.map(t => [issueKey(t), issueNo(t)])));
"""
    got_issues = json.loads(subprocess.run(["node", "-e", issue_js, str(APP)], capture_output=True, text=True, check=True).stdout)
    assert got_issues == [[202612, 0], [0, 99], [0, 0], [0, 1061], [0, 0]]

    # 8. Safari < 15 fallback keeps .wcat-card as block (avoiding flex-column % padding-top collapse),
    #    news <=720px uses CSS Grid gap (supported since Safari 10.1), and setUser() recovers admin polling.
    assert ".wcat-card { display: block; }" in css
    assert ".ncols, .nbrief-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }" in css
    assert "if (isAdmin() && typeof P !== \"undefined\" && !P.started && !P.timer) scheduleProgress(0);" in app



