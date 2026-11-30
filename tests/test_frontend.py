"""Cheap checks on web/app.js that need no browser (skipped when node is not installed)."""
import json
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
var $ = sel => els[sel] || (els[sel] = { hidden: true });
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
    handout, own, friend = ({"name": "t", "role": "reader", "trial": True}, {"name": "l", "role": "reader", "trial": True, "own": True},
                            {"name": "amy", "role": "reader"})
    assert [run("", "open", handout), run("#signup", "open", handout), run("#invite=X", "open", handout)] == ["/", "", ""]
    assert [run("#signup", "open", u) for u in (own, friend, {"name": "boss", "role": "admin"})] == ["/", "/", "/"]
    assert run("#signup", "open", {"name": "one", "role": "reader", "mags": ["abc"]}) == ""


def test_sign_up_entries_are_on_the_pages():
    login, index, app = (WEB / "login.html").read_text(), (WEB / "index.html").read_text(), APP.read_text()
    for part in ('id="code-row" hidden', 'id="pw-hint" hidden', 'id="mode" hidden', 'id="go"'):
        assert part in login
    for part in ('id="unlock-open" hidden', 'id="unlock-shut"', 'href="/login.html#signup"', 'id="unlock-join" hidden',
                 'id="inv-box" hidden', 'id="inv-scope"', 'id="inv-code"'):
        assert part in index
    assert "ME.signup = !!me.signup_all" in app and "unlockSignup(me.signup_all)" in app   # the dialog promises every issue
    assert '$("#inv-box").hidden = !j.signup' in app
