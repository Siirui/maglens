"""FastAPI app: JSON API + static frontend.

Two roles: `admin` sees everything (translation controls, glossary, export, costs, progress);
`reader` can only browse finished translations. Without <data_dir>/auth.json there is no login
and every request is the local admin.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import sys
import threading
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictBool, StrictInt

from . import analytics, guard, library, news, render, tags, wardrobe
from .reading import GuestReading, ReadingState
from .auth import (BAD_NAME, COOKIE, INVITE_MAX, KNOWN_COOKIE, KNOWN_DAYS, ROLES, SESSION_DAYS, SETUP_DAYS, Auth,
                   AuthFileError, InviteError, hash_password, name_ok, verify_password, weak_password)
from .config import ROOT, Config
from .extract import ExtractError, make_engine
from .jobs import Jobs
from .prompts import PROMPT_VERSION
from .store import Store, available

LOCAL_ADMIN = {"name": "本机", "role": "admin"}
# Older Pythons / minimal Linux mime.types may not know these; nosniff requires exact MIME types.
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("image/webp", ".webp")
# Sent on every response by the app itself (not only by Caddy), so local runs and tests see exactly what
# readers get. Scripts only from this site: no inline <script> or on...= handlers anywhere in web/.
SECURITY_HEADERS = {
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; "
                               "base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}
HSTS = "max-age=31536000"  # HTTPS only for a year; only sent over HTTPS (Caddy passes the scheme through)
PUBLIC = {"/login.html", "/login.html/", "/login.js", "/style.css", "/robots.txt", "/api/login", "/api/me", "/favicon.ico", "/favicon.svg",
          "/api/guest",  # GET: is guest mode on; POST: come in as a guest (only while it is on)
          "/api/register",  # sign up with an invite code
          "/api/setup", "/api/setup/check"}  # set a password with a one-time link (new account, or a reset)
# the one page search engines may index (an introduction to the tool, no magazine content) and its files
PUBLIC |= {"/about.html", "/about.html/", "/sitemap.xml"}
INDEXABLE = {"/about.html", "/sitemap.xml", "/robots.txt"}  # plus /about/*: everything else stays noindex


def is_intro(path: str) -> bool:
    """The introduction page and its images: public and indexable (call only on a path with no dot segments)."""
    return path in INDEXABLE or path.startswith("/about/")
# search engines and link-preview fetchers opening "/" get the introduction instead (no guest session, no
# shelf): their User-Agent names them ("Googlebot/2.1", "Baiduspider") and, unlike browsers, they send no
# Sec-Fetch-Dest. Both must hold, so a phone called "CUBOT ..." still gets the app.
CRAWLER = re.compile(r"bot\b|bot[/-]|spider|crawl|slurp|preview|inspectiontool|facebookexternalhit|"
                     r"whatsapp|telegram|slack|discord|ia_archiver", re.I)
# home-screen install: browsers fetch the manifest and its icons (iOS: apple-touch-icon) without cookies
PUBLIC |= {"/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png", "/apple-touch-icon.png"}
ADMIN_ONLY = [  # (method, path regex)
    ("POST", r"/api/library/rescan"),
    ("POST", r"/api/mag/[^/]+/page/[^/]+/retranslate"),
    ("POST", r"/api/mag/[^/]+/page/[^/]+/region"),
    ("GET", r"/api/glossary/.*"),
    ("PUT", r"/api/glossary/.*"),
    ("GET", r"/api/mag/[^/]+/export\.md"),
    ("GET", r"/api/users(/.*)?"),
    ("POST", r"/api/users(/.*)?"),
    ("DELETE", r"/api/users/.*"),
    ("GET", r"/api/feedback"),
    ("GET", r"/api/access/summary"),
    ("POST", r"/api/guest/settings"),
    ("GET", r"/api/analytics"),
    ("POST", r"/api/invites(/.*)?"),
    # the admin's 用户 / 数据 pages: readers don't even get the page or its script (any letter case: a
    # case-insensitive disk would serve /Admin.html too)
    ("GET", r"(?i)/admin\.(html|js|css)"),
    ("HEAD", r"(?i)/admin\.(html|js|css)"),
]
ACCOUNT_CHANGES = re.compile(r"/api/(users|invites)(/.*)?|/api/guest/settings")  # POST / DELETE: from admin.js only
WIDTHS = (360, 1600, 2400)
FEEDBACK_MAX_CHARS = 1000
FEEDBACK_MAX_POSTS, FEEDBACK_WINDOW = 20, 60 * 60  # per user
FEEDBACK_LIST_DEFAULT, FEEDBACK_LIST_MAX = 200, 1000
SETUP_GONE = "这个链接用不了了：已经用过、过期了，或者被换掉了。请找管理员要一个新的"
SETUP_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,64}")  # what secrets.token_urlsafe makes; anything else is refused before hashing


# Pages a PDF distributor slipped in (Chinese promo / QR-code pages): skipped when reading, and left
# out when pairing spreads so left/right pages line up again.
_KANA = re.compile(r"[\u3040-\u30ff]")
_PROMO = re.compile(r"我读网|wodu|阿静杂志|资源站|资源库|站长|推广页|非杂志内容|(?:不是|并非) ?(?:POPEYE|BRUTUS)|"
                    r"二维码名片|扫一扫|代找|微信.{0,12}二维码")


class NewInvite(BaseModel):
    """Body of POST /api/invites."""
    max: StrictInt = 10      # how many may sign up with it
    days: StrictInt | None = 14  # valid for; null: no end date (until the places are used, or it is stopped)
    note: str = ""     # e.g. 「小红书第一篇」
    trial: StrictBool = True   # who signs up is a trial reader; false: may open every issue
    code: str = ""     # a code of the admin's own (4-16 letters and digits) instead of a random one


class NewUser(BaseModel):
    """Body of POST /api/users: no password (its owner sets one with the link that comes back)."""
    name: Any = None
    role: Any = "reader"
    mags: list[str] | None = None   # null: every issue
    trial: StrictBool = False
    shared: StrictBool = False      # the password will be posted publicly (Auth.is_shared)


class InviteSwitch(BaseModel):
    disabled: StrictBool


class InviteScope(BaseModel):
    trial: StrictBool


class InviteExpiry(BaseModel):
    days: StrictInt | None   # more days from now; null: no end date


class SharedSwitch(BaseModel):
    shared: StrictBool


class GuestSwitch(BaseModel):
    """Body of POST /api/guest/settings: true / false only, no "on" or 1."""
    enabled: StrictBool


class Scope(BaseModel):
    """Body of POST /api/users/{name}/mags: named issues (null = every issue), or "trial": true."""
    mags: list[str] | None = None
    trial: StrictBool = False


# 目录 keeps the titles the reader shows: like `trivial` in web/app.js, any kana / kanji, or more than 3
# characters (so not "02", "#3", "TOP"); a page whose headline starts like this continues the article before
TOC_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
TOC_CONTINUED = re.compile(r"^(?:[（(]\s*(?:标题|题|題|续|續|接上|上接|下接)|…|\.\.\.)")


def toc_title(text: str) -> bool:
    z = re.sub(r"\s+", "", text)
    return bool(z) and (len(z) > 3 or bool(TOC_CJK.search(z)))


def inserted_pages(store: Store, mag_id: str, rows: list[dict] | None = None) -> list[int]:
    """`rows`: store.all_pages(mag_id) if the caller already has them (they are parsed JSON: costly)."""
    out = []
    for row in store.all_pages(mag_id) if rows is None else rows:
        d = row["data"] or {}
        blocks = d.get("blocks", [])
        text = (d.get("page_summary") or "") + " ".join(b.get("zh", "") for b in blocks)
        kana = len(_KANA.findall("".join(b.get("ja", "") for b in blocks)))
        if kana <= 20 and _PROMO.search(text):
            out.append(row["page"])
    return out


def shown(data, admin: bool = True):
    """A page's data as the browser gets it.
    Admins get everything except `meta.blocks_cut` (kept only to undo maglens.reflow).
    Readers and guests only get what they need to read (`page_summary` and `blocks`), never
    `page_kind`, `meta` (engine, model usage, costs, coverage, passes), or `new_terms`."""
    if not isinstance(data, dict):
        return data
    if not admin:
        return {"page_summary": data.get("page_summary", ""), "blocks": data.get("blocks", [])}
    if isinstance(data.get("meta"), dict) and "blocks_cut" in data["meta"]:
        return {**data, "meta": {k: v for k, v in data["meta"].items() if k != "blocks_cut"}}
    return data


def _check_utf8(s: str, msg: str = "内容里包含无法保存的字符"):
    """Reject lone UTF-16 surrogates (valid in JSON, invalid in UTF-8) before writing files."""
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise HTTPException(400, msg)


def published_image(cfg: Config, mag_id: str, n: int, w: int) -> Path:
    return cfg.data_dir / "pages" / mag_id / f"{n:04d}_{w}.webp"


def create_app(cfg: Config, engine=None) -> FastAPI:
    # Read-only / manual servers never own running translations: keep recover=False so starting a
    # local preview beside cli_runner never flips in-flight pages to error.
    store = Store(cfg.db_path, pages_dir=cfg.data_dir / "pages", recover=not cfg.manual)
    engine = engine or make_engine(cfg)
    jobs = Jobs(cfg, store, engine)
    auth = Auth(cfg.data_dir / "auth.json")
    library.scan_all(cfg, store)
    @asynccontextmanager
    async def lifespan(_app):  # on start: count the shelf's readers in the background, so the first shelves
        start_heat()           # after a deploy already get the order everyone gets afterwards
        yield

    app = FastAPI(title="MagLens", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.jobs, app.state.auth = store, jobs, auth

    @app.exception_handler(AuthFileError)
    def auth_file_error(request: Request, e: AuthFileError):  # any account change while auth.json is unreadable
        return JSONResponse({"detail": str(e)}, status_code=503)
    # Reader rate limits + access log (maglens/guard.py). Both on app.state so tests can swap the
    # clock and shrink the rules.
    app.state.limiter = guard.RateLimiter()  # read per request, so a test can replace it
    access_log = app.state.access_log = guard.JsonlFile(cfg.data_dir / "access.jsonl", guard.ACCESS_MAX_BYTES)
    reading = app.state.reading = ReadingState(cfg.data_dir / "reading.json")  # see maglens/reading.py
    # guests: one browser each, so their place can be kept too, in a file of their own (many, short-lived)
    guest_reading = app.state.guest_reading = GuestReading(cfg.data_dir / "reading.json.guests")

    # ------------------------------------------------------------------ auth
    @app.middleware("http")
    async def session(request: Request, call_next):
        path = request.url.path

        def finish(resp: Response, *, allow_intro: bool = True) -> Response:
            resp.headers.update(SECURITY_HEADERS)
            if allow_intro and is_intro(path) and "x-robots-tag" in resp.headers:
                del resp.headers["x-robots-tag"]
            # Front-end files (html/js/css/icons) must revalidate on every load: without a Cache-Control header
            # browsers (Safari, WeChat, home-screen apps) guess a lifetime and keep serving an old app.js after a
            # deploy. Revalidation is a cheap 304. Page images set their own max-age; fonts never change.
            if not path.startswith(("/api/", "/fonts/")) and "cache-control" not in resp.headers:
                resp.headers["Cache-Control"] = "no-cache"
            if request.url.scheme == "https":
                resp.headers["Strict-Transport-Security"] = HSTS
            return resp

        if any(seg in (".", "..") for seg in path.split("/")):
            # "/about/../app.js" would pass a prefix check below and then be served as /app.js: refuse
            return finish(PlainTextResponse("not found", status_code=404), allow_intro=False)
        auth.refresh()  # accounts edited from the CLI apply at once, including the very first one
        # matched with empty segments dropped: the static files would serve "//admin.html" and "/admin.html/" as
        # /admin.html (dot segments were refused above)
        bare = "/" + "/".join(seg for seg in path.split("/") if seg)
        new_guest = None  # a guest session handed out on this request (guest mode, first visit)
        if not auth.enabled:
            # No accounts yet: only direct local access is trusted. Anything coming through a reverse
            # proxy (Caddy adds X-Forwarded-For) or from another machine is refused, so a server
            # started before `maglens.users add` never hands out admin access.
            client = request.client.host if request.client else ""
            if request.headers.get("x-forwarded-for") or client not in ("127.0.0.1", "::1", "localhost", "testclient"):
                return finish(PlainTextResponse("MagLens：还没有创建账号。请先在服务器上运行 "
                                                "python -m maglens.users add <名字> --role admin", status_code=403))
            request.state.user = LOCAL_ADMIN
        else:
            cookie = request.cookies.get(COOKIE)
            request.state.user = auth.read_token(cookie)
            if request.state.user is None and path in ("/", "/index.html") and request.method in ("GET", "HEAD") \
                    and "sec-fetch-dest" not in request.headers and CRAWLER.search(request.headers.get("user-agent", "")):
                return finish(RedirectResponse("/about.html", status_code=302))  # temporary: people still get the app
            if request.state.user is None and path in ("/", "/index.html") and request.method == "GET" \
                    and (not cookie or Auth.is_guest_token(cookie)) and top_level_page(request):
                # guest mode: opening the site is enough, straight to the shelf as a guest (no login page).
                # Never over an account's session (an expired one goes to the login page), and only for the
                # browser's own top-level page load, not an iframe / image another site points here.
                new_guest = mint_guest(request)
                if new_guest:
                    request.state.user = auth.read_token(new_guest)
            if request.state.user is None and path not in PUBLIC and not path.startswith("/fonts/") \
                    and not is_intro(path):
                if bare.startswith("/api/"):
                    return finish(JSONResponse({"detail": "login required"}, status_code=401))
                back = "#next=admin" if re.fullmatch(r"(?i)/admin\.html", bare) else ""  # login.js goes back there
                return finish(RedirectResponse("/login.html" + back, status_code=303))
        user = request.state.user
        if user and user["role"] != "admin" and any(
                request.method == m and re.fullmatch(p, bare) for m, p in ADMIN_ONLY):
            if not bare.startswith("/api/"):  # a reader who followed a link to an admin page: the shelf
                return finish(RedirectResponse("/", status_code=303))
            return finish(JSONResponse({"detail": "admin only"}, status_code=403))
        # account changes (some take no body, so a plain form could send them): only from the admin page itself,
        # which sends a header no other site can (a form can't, a cross-site fetch with one needs a CORS preflight)
        if request.method not in ("GET", "HEAD") and ACCOUNT_CHANGES.fullmatch(bare) and auth.enabled and (
                request.headers.get("x-maglens") != "admin" or request.headers.get("sec-fetch-site") == "cross-site"
                or not same_origin(request)):
            return finish(JSONResponse({"detail": "请在管理页里操作"}, status_code=403))
        resp = await call_next(request)
        if new_guest:
            with_session(resp, request, new_guest)
        return finish(resp)

    def is_admin(request: Request) -> bool:
        return (request.state.user or {}).get("role") == "admin"

    def require_admin(request: Request):
        """Defense-in-depth admin check inside admin handlers (in addition to ADMIN_ONLY middleware)."""
        if not is_admin(request):
            raise HTTPException(403, "admin only")

    def session_token(user: dict) -> str:
        try:
            return auth.make_token(user)
        except KeyError:
            raise HTTPException(401, "账号已失效，请重新登录")

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def log_access(request: Request, mag_id: str, n: int, event: str, user: str | None = None):
        try:  # best effort: a full disk must not stop people reading
            access_log.append({"time": guard.utc_now(), "user": user or request.state.user["name"],
                               "ip": client_ip(request), "mag_id": mag_id, "page": n, "event": event})
        except OSError as e:
            print(f"access log write failed: {e}", file=sys.stderr)

    def throttle(request: Request, mag_id: str, n: int, bucket: str):
        """Count a reader request against its bucket (per account + IP; large images and page data also per
        account). Runs before the issue lookup, so probing hidden issues counts too."""
        if is_admin(request):
            return
        user, ip = request.state.user, guard.client_key(client_ip(request))
        name = user["name"]
        checks = [(bucket, (name, ip))]
        if user.get("guest"):  # also all guests on this IP together (guard.RULES: every bucket has one)
            checks.append((bucket + "_guests_ip", (ip,)))
        if bucket in ("img", "data"):  # one account (or one guest cookie) across all its IPs
            checks.append((bucket + "_account", (name,)))
        over = app.state.limiter.hit(checks)
        if over:
            if over[2]:
                log_access(request, mag_id, n, "limited:" + over[0])
            raise HTTPException(429, guard.TOO_FAST, headers={"Retry-After": str(over[1])})

    def trial_ids(mags: list[dict]) -> set[str]:
        """The newest finished issues of each series, as many as config [trial] says (per series in
        [trial.series], 0 = none): all a trial account or a guest may open. Follows new issues by itself."""
        seen: dict[str, int] = {}
        out = set()
        for m in library.newest_first([m for m in mags if available(m)]):
            n = seen.get(m["series"], 0)
            if n < cfg.trial_series.get(str(m["series"]).lower(), cfg.trial_issues):
                out.add(m["id"])
                seen[m["series"]] = n + 1
        return out

    def can_see(request: Request, mag_id: str, mags: list[dict] | None = None) -> bool:
        """Readers can be limited to some issues (auth.json `mags`) or be a trial account (`trial`: the newest
        few issues of each magazine, config [trial]); admins see everything. `mags`: store.magazines() if the
        caller has it."""
        user = request.state.user or {}
        if user.get("role") == "admin":
            return True
        if user.get("trial"):
            ids = getattr(request.state, "trial_ids", None)  # once per request
            if ids is None:
                ids = request.state.trial_ids = trial_ids(store.magazines() if mags is None else mags)
            return mag_id in ids
        return user.get("mags") is None or mag_id in user["mags"]

    @app.get("/api/me")
    def me(request: Request):
        # model: can this server translate? (--manual / published deployments can't)
        # signup: is there a way to sign up right now? (the login page shows it then.) signup_all: and one
        # that opens every issue? (only then do the guests' 解锁全部 say that signing up does)
        return {"user": request.state.user, "auth": auth.enabled, "model": not getattr(engine, "manual", False),
                "signup": signup_open(), "signup_all": signup_open(every_issue=True)}

    def signup_open(every_issue: bool = False) -> bool:
        """Sign-up is switched on (config [signup]) and some invite code can still be used (`every_issue`:
        one whose accounts may open everything). Says nothing about which code, or how many places are left."""
        now = time.time()
        return bool(cfg.signup and auth.enabled and auth.ok
                    and any(Auth.invite_open(i, now) and not (every_issue and i.get("trial", True))
                            for i in list(auth.invites.values())))

    # Wrong passwords (guard.RULES): per client IP ("login_fail_ip"), and per account from every IP together
    # ("login_fail_account"), so many addresses can't take turns guessing one account's password. Each IP adds at
    # most a few failures to an account's count ("login_fail_pair"), so one address, or a handful, can't keep an
    # account locked. A full account count stops only new devices: sessions keep working, and a browser the
    # account logged in on with its current password (KNOWN_COOKIE) still gets in. An account that is handed
    # around (its password is posted publicly) is never locked. A typed-right password doesn't wipe an IP's
    # failures (anyone can log in to the public trial account). Every well-formed name gets a count, existing or
    # not (so a failure says nothing about which names exist); other names get only the IP's.
    # A burst sent at the same moment mustn't slip past counts that grow only once the slow scrypt is done, and a
    # burst of *right* passwords (many people behind one carrier address, after a 小红书 post) mustn't be refused
    # either: the counts hold failures only, and tries still being checked are capped on their own (per IP, and
    # per account unless it is handed around), so a burst gets at most that many extra tries.
    tries_lock = threading.Lock()
    in_flight: Counter = Counter()  # ("ip", key) / ("account", name) -> tries being checked right now
    app.state.login_in_flight = 10  # at most this many at once (read per request, so a test can shrink it)

    def take_try(request: Request, name: str, known: bool) -> list[tuple[str, Any]]:
        """Check the counts and hold a place while the password is checked; 429 if over. Pass the result to
        end_try() whatever happens."""
        lim, ip = app.state.limiter, guard.client_key(client_ip(request))
        u = auth.users.get(name)
        shared = bool(u and Auth.is_shared(u))
        # an account whose password is posted (the public trial): guessing it gains nothing, and many people
        # behind one carrier address mustn't lock each other out with typos, so its failures have a looser count
        # of their own (it only keeps one address from keeping the scrypt slots busy) and no account lock
        checks = [("login_fail_shared_ip" if shared else "login_fail_ip", (ip,))]
        locks = name_ok(name) and not shared
        if locks and not known:
            checks.append(("login_fail_account", (name,)))
        # a browser the account knows isn't held back by others' tries on it either (only by its own IP's)
        held = [("ip", ip)] + ([("account", name)] if locks and not known else [])
        with tries_lock:
            if over := lim.hit(checks, record=False):
                msg = ("这个账号试错太多次了，请过一会儿再试" if over[0] == "login_fail_account"
                       else "尝试次数太多，请 15 分钟后再试")
                raise HTTPException(429, msg, headers={"Retry-After": str(over[1])})
            if any(in_flight[h] >= app.state.login_in_flight for h in held):
                raise HTTPException(429, "太频繁了，请过几秒再试", headers={"Retry-After": "3"})
            for h in held:
                in_flight[h] += 1
        return held

    def end_try(request: Request, name: str, held: list, failed: bool):
        u = auth.users.get(name)
        shared = bool(u and Auth.is_shared(u))
        lim, ip = app.state.limiter, guard.client_key(client_ip(request))
        with tries_lock:
            for h in held:
                in_flight[h] -= 1
                if in_flight[h] <= 0:
                    del in_flight[h]
            if not failed:
                return
            if shared:  # see take_try: a looser count of its own, and none for the account
                lim.hit([("login_fail_shared_ip", (ip,))])
                return
            lim.hit([("login_fail_ip", (ip,))])  # each bucket on its own: a full account count never stops this one
            if name_ok(name) and not lim.hit([("login_fail_pair", (name, ip))]):
                lim.hit([("login_fail_account", (name,))])

    @app.post("/api/login")
    def login(request: Request, name: str = Body(...), password: str = Body(...)):
        name = name.strip()
        held = take_try(request, name, known=name_ok(name) and auth.known_here(request.cookies.get(KNOWN_COOKIE), name))
        user = None
        try:
            user = auth.check_login(name, password)
        finally:
            end_try(request, name, held, failed=user is None)
        if not user:
            raise HTTPException(401, "用户名或密码不对")
        return remember_device(with_session(JSONResponse({"user": user}), request, session_token(user)), request, name)

    def remember_device(resp: Response, request: Request, name: str) -> Response:
        """This browser now knows `name` (KNOWN_COOKIE): kept across logouts, so a locked account's owner still
        gets in from here. Set wherever an account's own password logs it in (log in, sign up, setup link, a
        change), after the password is saved: the tag follows the password."""
        resp.set_cookie(KNOWN_COOKIE, auth.make_known(request.cookies.get(KNOWN_COOKIE), name),
                        max_age=KNOWN_DAYS * 86400, httponly=True, samesite="lax", secure=request.url.scheme == "https")
        return resp

    # ------------------------------------------------------------------ passwords
    # Nobody but the owner ever sees a password: the admin hands out a one-time link (new account, reset),
    # whoever opens it sets the password (login.html#setup=<token>: after "#", so the token never goes to the
    # server in a page request or into a log), and a logged-in owner can change it. auth.py has the details.
    @app.post("/api/setup/check")
    def setup_check(request: Request, token: Any = Body(None, embed=True)):
        """Which account a link is for (the page shows the name: it is what they log in with)."""
        from_login_page(request, "setup")
        u = setup_target(request, token)
        return {"name": u["name"]}

    @app.post("/api/setup")
    def setup_password(request: Request, token: Any = Body(None), password: Any = Body(None)):
        from_login_page(request, "setup")
        setup_target(request, token)  # a link that works (or 400 / 429)
        check_password(password)
        pw_hash = hash_password(password)  # slow: outside the lock
        try:
            user = auth.use_setup(token, pw_hash)
        except KeyError:  # used up meanwhile (a double click, another tab)
            raise HTTPException(400, SETUP_GONE)
        if user["role"] != "admin":  # admins are never in the access log (数据 says so)
            log_access(request, "", -1, "setup", user["name"])
        me_user = request.state.user
        if me_user and me_user.get("guest") and not handed_around(user) and not has_reading(user["name"]):
            carry_reading(me_user["name"], user["name"])  # a new account: the guest's places come along, as when
                                                          # signing up (a reset one keeps its own)
        # logs this browser in as the account, over any session it had (also a guest's)
        return remember_device(with_session(JSONResponse({"user": user}), request, session_token(user)), request,
                               user["name"])

    def setup_target(request: Request, token) -> dict:
        """The account a link is for. Only links that don't work count against the IP (against guessing): opening
        the page and trying a password the strength check refuses don't use anything up."""
        tries = [("setup_try_ip", (guard.client_key(client_ip(request)),))]
        if over := app.state.limiter.hit(tries, record=False):
            raise HTTPException(429, "试得太多了，请过一会儿再试", headers={"Retry-After": str(over[1])})
        auth.refresh()
        u = (auth.setup_account(token) if auth.enabled and isinstance(token, str) and SETUP_TOKEN.fullmatch(token)
             else None)
        if not u:
            app.state.limiter.hit(tries)
            raise HTTPException(400, SETUP_GONE)
        return u

    @app.post("/api/me/password")
    def change_password(request: Request, old: Any = Body(None), new: Any = Body(None)):
        """The owner changes their own password (knowing the old one). Other devices are logged out, this one
        stays in. Not for guests, nor on an account that is handed around (anyone on it could lock the others
        out). A wrong old password counts like a failed login."""
        user = request.state.user or {}
        if request.headers.get("x-maglens") != "password" or request.headers.get("sec-fetch-site") == "cross-site" \
                or not same_origin(request):
            raise HTTPException(403, "请在网站里修改")
        if not auth.enabled or user.get("guest") or handed_around(user):
            raise HTTPException(403, "这个账号不能改密码")
        if not isinstance(old, str) or not isinstance(new, str):
            raise HTTPException(400, "请填写当前密码和新密码")
        name = user["name"]
        check_password(new)
        if new == old:
            raise HTTPException(400, "新密码和当前密码一样")
        held = take_try(request, name, known=True)  # logged in on this browser: its IP's count still applies
        ok = False
        try:
            auth.refresh()
            old_hash = auth.password_hash(name)
            ok = bool(old_hash) and verify_password(old, old_hash)
        finally:
            end_try(request, name, held, failed=not ok)
        if not ok:
            raise HTTPException(401, "当前密码不对")
        try:
            auth.set_password(name, hash_password(new), old_hash)
        except KeyError:  # reset or changed elsewhere meanwhile
            raise HTTPException(409, "密码刚刚在别处改过了，请重新登录")
        return remember_device(with_session(JSONResponse({"ok": True}), request, session_token(user)), request, name)

    def with_session(resp: Response, request: Request, token: str) -> Response:
        resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")
        return resp

    # ------------------------------------------------------------------ guests
    # With guest mode on (auth.json "guest": true, switched on the 用户 page), the login page offers 「先随便看看」:
    # a signed per-browser session with trial rights, no account. Each guest is rate-limited like a reader,
    # plus all guests per IP together (guard.RULES; deliberately no cap over all guests), and new guest
    # sessions per IP are capped, so minting cookies doesn't buy more. (The middleware already re-read auth.json.)
    @app.get("/api/guest")
    def guest_status():
        return {"enabled": auth.guest_open}

    @app.post("/api/guest")
    def guest_enter(request: Request):
        if not auth.guest_open:
            raise HTTPException(404, "现在不开放游客访问")
        # only from our own login page: a cross-site form can't swap someone's session for a guest one
        # (on such a POST the browser doesn't send the Lax session cookie, so we couldn't tell otherwise)
        from_login_page(request, "guest")
        user = request.state.user
        if user:  # already in (an account, or a guest: keep its id, so its limits don't start over)
            return {"user": user}
        token = mint_guest(request)
        if token is None:
            raise HTTPException(429, "太频繁了，请过一会儿再试")
        user = auth.read_token(token)
        log_access(request, "", -1, "guest", user["name"])  # a visit (the button: a person, not a crawler)
        return with_session(JSONResponse({"user": user}), request, token)

    def mint_guest(request: Request) -> str | None:
        """A new guest session, or None (guest mode off, or this IP made too many new guests this hour)."""
        if not auth.guest_open or app.state.limiter.hit([("guest_new", (guard.client_key(client_ip(request)),))]):
            return None
        return auth.make_guest_token()

    def top_level_page(request: Request) -> bool:
        """The browser opening the page itself (typed, a link, from 小红书), not a frame or image on another
        site: those would set a guest cookie over a session whose Lax cookie wasn't sent. Old browsers that
        send no Sec-Fetch headers are let through."""
        dest, mode = request.headers.get("sec-fetch-dest"), request.headers.get("sec-fetch-mode")
        return (dest is None or dest == "document") and (mode is None or mode == "navigate")

    def from_login_page(request: Request, what: str):
        """A custom header is the sure part: a cross-site form can't send one, and a cross-site fetch with
        one needs a CORS preflight we never allow. Origin / Sec-Fetch-Site are a second check."""
        if (request.headers.get("x-maglens") != what or request.headers.get("sec-fetch-site") == "cross-site"
                or not same_origin(request)):
            raise HTTPException(403, "请从登录页进入")

    # ------------------------------------------------------------------ sign up with an invite code
    register_lock = threading.Lock()
    @app.post("/api/register")
    def register(request: Request, code: str = Body(...), name: str = Body(...), password: str = Body(...)):
        if not (cfg.signup and auth.enabled):  # config [signup]
            raise HTTPException(404, "这里不开放注册")
        if not auth.ok:  # never save over an auth.json we couldn't read (same as the account handlers)
            raise HTTPException(503, "暂时不能注册，请稍后再试")
        from_login_page(request, "register")  # also: nobody can sign someone up from another site
        me_user = request.state.user
        # logged in already: don't use up a slot or swap the session. Not so for a guest, nor for someone on
        # an account that is handed around (the public trial): signing up is how they get one of their own.
        if me_user and not (me_user.get("guest") or handed_around(me_user)):
            raise HTTPException(409, "已经登录了，先退出再注册新账号")
        ip = guard.client_key(client_ip(request))
        name = name.strip()
        check_password(password)  # typos in the form don't count as attempts below
        if not name_ok(name):
            raise HTTPException(400, BAD_NAME)
        if over := app.state.limiter.hit([("register_try_ip", (ip,))]):  # every real try: codes can't be guessed
            raise HTTPException(429, "试得太多了，请过一会儿再试", headers={"Retry-After": str(over[1])})
        def daily_cap():  # accounts made from this network today
            if over := app.state.limiter.hit([("register_ip", (ip,))], record=False):
                raise HTTPException(429, "这个网络今天注册的账号已经够多了，明天再来", headers={"Retry-After": str(over[1])})
        daily_cap()  # full today: no password hash spent
        try:
            auth.check_signup(code, name)  # wrong code / taken name: no password hash spent
            pw_hash = hash_password(password)  # slow: outside both locks
            with register_lock:  # daily cap check, sign-up and count as one step: parallel requests can't slip past
                daily_cap()
                user = auth.redeem(code, name, pw_hash=pw_hash)
                app.state.limiter.hit([("register_ip", (ip,))])  # counted once the account exists
        except InviteError as e:
            raise HTTPException(400, str(e))
        log_access(request, "", -1, "register", name)
        if me_user and me_user.get("guest"):
            carry_reading(me_user["name"], name)
        return remember_device(with_session(JSONResponse({"user": user}), request, session_token(user)), request, name)

    def handed_around(user: dict) -> bool:
        """An account whose password is posted publicly and used by many people (Auth.is_shared, which
        Auth.public passes on as "shared"; web/login.js and web/app.js read the same field)."""
        return bool(user.get("shared"))

    def has_reading(name: str) -> bool:
        try:
            return bool(reading.get(name))
        except OSError:
            return True  # can't tell: don't risk writing over it

    def carry_reading(guest: str, name: str):
        """A guest who signs up keeps their place in each issue. The browser's own copy is marked as the
        guest's (web/app.js maglens.who) and is not used under another name, so without this the new
        account would open every issue at the cover. Best effort: signing up never fails over it."""
        try:
            reading.put_all(name, guest_reading.get(guest))
        except OSError as e:
            print(f"reading.json: could not carry {guest}'s place over to {name}: {e}", file=sys.stderr)

    @app.post("/api/invites")
    def invites_add(request: Request, body: NewInvite):
        accounts(request)
        _check_utf8(body.note, "备注里有不能用的字符")
        if not (1 <= body.max <= INVITE_MAX and (body.days is None or 1 <= body.days <= 365)):
            raise HTTPException(400, f"名额 1–{INVITE_MAX} 个，有效期 1–365 天（或者不限期）")
        try:
            new = auth.create_invite(body.max, body.days, body.note, body.trial, body.code)
        except InviteError as e:  # a code of the admin's own that can't be one
            raise HTTPException(400, str(e))
        except KeyError:
            raise HTTPException(409, "这个邀请码已经有了，换一个")
        return {**account_list(), "new": new["code"]}

    @app.post("/api/invites/{code}")
    def invites_switch(code: str, request: Request, body: InviteSwitch):
        accounts(request)
        if not auth.set_invite_disabled(code, body.disabled):
            raise HTTPException(404, "没有这个邀请码")
        return account_list()

    @app.post("/api/invites/{code}/expiry")
    def invites_expiry(code: str, request: Request, body: InviteExpiry):
        """Valid N more days from now, or with no end date (days: null). Its places and who signed up stay."""
        accounts(request)
        if body.days is not None and not 1 <= body.days <= 365:
            raise HTTPException(400, "有效期 1–365 天（或者不限期）")
        if not auth.set_invite_expiry(code, body.days):
            raise HTTPException(404, "没有这个邀请码")
        return account_list()

    @app.post("/api/invites/{code}/scope")
    def invites_scope(code: str, request: Request, body: InviteScope):
        """Everyone who signed up with this code, and whoever still will, may open every issue / is a trial
        reader from now on (a batch whose 「先暂时给全部」 is over, in one go)."""
        accounts(request)
        out = auth.set_invite_scope(code, body.trial, with_same=True)
        if out is None:
            raise HTTPException(404, "没有这个邀请码")
        changed, kept, same = out
        return {**account_list(), "changed": changed, "kept": kept, "same": same}

    def same_origin(request: Request) -> bool:
        """No Origin, or "null" (privacy modes, some in-app browsers): can't tell, rely on Sec-Fetch-Site.
        Otherwise its scheme and host must match ours (case and a default port don't matter)."""
        origin = request.headers.get("origin")
        if not origin or origin == "null":
            return True
        scheme, sep, host = origin.partition("://")
        if sep and scheme.strip().lower() != request.url.scheme.lower():
            return False
        norm = lambda h: re.sub(r":(80|443)$", "", h.strip().lower())
        return norm(host if sep else origin) == norm(request.headers.get("host", ""))

    @app.post("/api/guest/settings")
    def guest_settings(request: Request, body: GuestSwitch):
        accounts(request)
        auth.set_guest(body.enabled)
        return account_list()

    @app.post("/api/logout")
    def logout(request: Request):
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, httponly=True, samesite="lax", secure=request.url.scheme == "https")
        return resp

    # ------------------------------------------------------------------ accounts (admin only)
    # Every handler re-reads auth.json first, so accounts added with `python -m maglens.users` while the
    # server is running are neither invisible here nor overwritten by the next save.
    def accounts(request: Request) -> str:
        require_admin(request)
        if not auth.refresh():  # never save over an auth.json we couldn't read
            raise HTTPException(503, "账号文件 auth.json 读取失败，请先在服务器上检查")
        if not auth.enabled:
            raise HTTPException(409, "本机没有启用账号，账号管理只在服务器上使用")
        return request.state.user["name"]

    def account_list():
        now = time.time()
        invites = [{**i, "used": list(i["used"]), "open": Auth.invite_open(i, now), "state": Auth.invite_state(i, now),
                    "expires": None if Auth.invite_no_end(i) else i["expires"]}  # the page shows null as 不限期
                   for i in reversed(sorted(auth.invites.values(), key=lambda i: i["created"]))]  # newest first, also in one second
        if not cfg.signup:
            invites = []  # no sign-up page: nothing to manage
        return {"users": [Auth.admin_view(u) for u in auth.users.values()], "guest": auth.guest_open, "invites": invites,
                "signup": cfg.signup,
                "magazines": [{"id": m["id"], "title": m["title"], "series": m["series"]}
                              for m in store.magazines() if available(m)]}

    def check_scope(mags: list[str] | None, trial: bool, role: str) -> tuple[list[str] | None, bool]:
        if role == "admin":
            return None, False
        if trial:
            if mags is not None:
                raise HTTPException(400, "试读和指定杂志只能二选一")
            return None, True
        return check_mags(mags, role), False

    def check_mags(mags: list[str] | None, role: str) -> list[str] | None:
        if mags is None or role == "admin":
            return None
        known = {m["id"] for m in store.magazines() if available(m)}  # readers can't open the rest
        if not mags or not all(isinstance(x, str) and x in known for x in mags):
            raise HTTPException(400, "请选择要开放的杂志")
        return sorted(set(mags))

    def check_password(pw):
        if not isinstance(pw, str):
            raise HTTPException(400, "请填写密码")
        try:
            pw.encode()
        except UnicodeEncodeError:  # a lone surrogate (JSON allows "\ud800"): can't be hashed
            raise HTTPException(400, "密码里有不能用的字符")
        if why := weak_password(pw):
            raise HTTPException(400, why)

    def existing(name: str) -> dict:
        if name not in auth.users:
            raise HTTPException(404, f"没有这个账号：{name}")
        return auth.users[name]

    @app.get("/api/users")
    def users_list(request: Request):
        accounts(request)
        return account_list()

    activity_cache: list = [None, None, None]  # (when, accounts, result): the whole log is up to ~40 MB
    activity_lock = threading.Lock()

    @app.get("/api/users/activity")
    def users_activity(request: Request):
        """When each account was last seen, how much it read this week, when it signed up (for accounts from
        before auth.json kept that): from the access log, so a separate, slower call than the list."""
        accounts(request)
        since = {n: u.get("created", 0) for n, u in auth.users.items()}  # a reused name: not the old account's lines
        with activity_lock:
            now = time.monotonic()
            if activity_cache[0] is None or now - activity_cache[0] > 60 or activity_cache[1] != since:
                activity_cache[:] = [now, since, guard.activity(access_log.newest_first(include_old=True), since)]
            return {"users": activity_cache[2]}

    # The admin never types or sees a password: a new account, or a reset, comes with a one-time link for its
    # owner to set one (see /api/setup). The token is in this one answer only; auth.json keeps just its hash.
    def with_link(name: str, token: str) -> dict:
        return {**account_list(), "link": {"name": name, "token": token, "days": SETUP_DAYS}}

    @app.post("/api/users")
    def users_add(request: Request, body: NewUser):
        accounts(request)
        name, role, mags, trial, shared = body.name, body.role, body.mags, body.trial, body.shared
        name = name.strip() if isinstance(name, str) else ""
        if not name_ok(name):
            raise HTTPException(400, BAD_NAME)
        if role not in ROLES:
            raise HTTPException(400, "角色只能是 reader 或 admin")
        scope = check_scope(mags, trial, role)
        try:
            token = auth.add_pending(name, role, *scope, shared=shared)
        except ValueError as e:  # taken (also by a look-alike, or someone who signed up just now)
            raise HTTPException(409, str(e))
        return with_link(name, token)

    @app.post("/api/users/{name}/password")
    def users_password(name: str, request: Request):
        """Reset: the old password stops working and every session of the account ends now; the owner sets a
        new one with the link. Not your own (you'd be logged out with no password): change that in 我的账号."""
        me_name = accounts(request)
        existing(name)
        if name == me_name:
            raise HTTPException(400, "自己的密码请点右上角自己的名字修改")
        try:
            token = auth.reset_link(name)
        except KeyError:
            raise HTTPException(404, f"没有这个账号：{name}")
        return with_link(name, token)

    @app.post("/api/users/{name}/role")
    def users_role(name: str, request: Request, role: str = Body(..., embed=True)):
        me_name = accounts(request)
        existing(name)
        if role not in ROLES:
            raise HTTPException(400, "角色只能是 reader 或 admin")
        if name == me_name and role != "admin":
            raise HTTPException(400, "不能取消自己的管理员身份")
        try:
            auth.set_role(name, role)
        except KeyError:
            raise HTTPException(404, f"没有这个账号：{name}")
        return account_list()

    @app.post("/api/users/{name}/shared")
    def users_shared(name: str, request: Request, body: SharedSwitch):
        """Handed around (password posted publicly: no reading place on the server, can't change its password,
        not locked by wrong guesses) or one person's own."""
        accounts(request)
        existing(name)
        try:
            auth.set_shared(name, body.shared)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except KeyError:
            raise HTTPException(404, f"没有这个账号：{name}")
        return account_list()

    @app.post("/api/users/{name}/mags")
    def users_mags(name: str, request: Request, body: Scope):
        accounts(request)
        if "mags" not in body.model_fields_set and not body.trial:  # deny by default: no scope never opens everything
            raise HTTPException(400, "请选择这个账号能看的杂志")
        mags, trial = body.mags, body.trial
        u = existing(name)
        if u["role"] == "admin":
            raise HTTPException(400, "管理员可以看所有杂志")
        try:
            auth.set_mags(name, *check_scope(mags, trial, u["role"]))
        except KeyError:
            raise HTTPException(404, f"没有这个账号：{name}")
        return account_list()

    @app.delete("/api/users/{name}")
    def users_remove(name: str, request: Request):
        me_name = accounts(request)
        existing(name)
        if name == me_name:
            raise HTTPException(400, "不能删除自己正在使用的账号")
        auth.remove_user(name)
        try:  # a new account with the same name must not inherit this one's position
            reading.forget(name)
        except OSError as e:
            print(f"reading.json: could not forget {name}: {e}", file=sys.stderr)
        return account_list()

    # ------------------------------------------------------------------ library
    def mag_or_404(mag_id: str, request: Request | None = None) -> dict:
        m = store.magazine(mag_id)
        if not m:
            raise HTTPException(404, "magazine not found")
        if request is not None and not is_admin(request):
            mags = store.magazines()
            info = next((x for x in mags if x["id"] == mag_id), None)
            if not info or not available(info) or not can_see(request, mag_id, mags):
                raise HTTPException(404, "magazine not available yet")
            return info
        return m

    def reader_mag(m: dict) -> dict:
        return {"id": m["id"], "title": m["title"], "series": m["series"], "pages": m["pages"],
                "aspect": m["aspect"], "done": m["done"], "available": available(m), "cover": m.get("cover", 0)}

    def visible_mags(request: Request, mags: list[dict] | None = None) -> list[dict]:
        """Issues this account can open (admins: every issue on this machine, finished or not)."""
        mags = store.magazines() if mags is None else mags
        covers = store.covers()
        if is_admin(request):
            return [{**m, "cover": covers.get(m["id"], 0), "available": available(m)} for m in mags]
        return [reader_mag({**m, "cover": covers.get(m["id"], 0)}) for m in mags
                if available(m) and can_see(request, m["id"], mags)]

    def shelf(request: Request) -> tuple[list[dict], dict[str, dict[str, int]], list[str]]:
        """Cards for the shelf, plus per series how many more issues exist that this account can't open (not
        translated yet, or outside a trial / limited account): shown as one "还有 N 期" card, so every
        magazine is listed without a wall of locked covers. `more` is {series: {"closed": n, "todo": n}}:
        translated but not for this account / not online yet: untranslated, or (published deployments) not
        exported yet (hidden by [reader] show_incomplete=false).
        A series with nothing to open (nothing of it translated yet) gets one placeholder card: its newest
        issue, "即将上线". (Trial accounts get the newest issues of every translated magazine, friends get all.)"""
        mags = store.magazines()
        cards = visible_mags(request, mags)
        user = request.state.user or {}
        ready = Counter(m["series"] for m in mags if available(m))
        if not is_admin(request) and user.get("mags") is not None:  # limited to named issues: just those
            names = {m["series"] for m in cards}
            return cards, {}, series_order(names, ready, Counter(m["series"] for m in cards))
        shown = {m["id"] for m in cards}
        rest = [(m, available(m)) for m in mags if m["id"] not in shown]
        rest += [(m, False) for m in store.catalog({m["id"] for m in mags})]
        if not is_admin(request) and not cfg.reader_show_incomplete:
            rest = [(m, fin) for m, fin in rest if fin]
        by_series: dict[str, list] = {}
        for m in library.newest_first([m for m, _ in rest]):
            by_series.setdefault(m["series"], []).append(m)
        finished = {m["id"] for m, fin in rest if fin}
        have, more = {m["series"] for m in cards}, {}
        for series, items in by_series.items():
            if series not in have:
                pick, items = items[0], items[1:]
                card = {"id": pick["id"], "title": pick["title"], "series": series, "pages": pick["pages"],
                        "done": 0, "available": False, "cover": 0, "placeholder": True}
                if pick["id"] in finished:
                    card["closed"] = True  # finished but outside this account's trial scope (e.g. trial=0)
                cards.append(card)
            for m in items:
                k = more.setdefault(series, {})
                key = "closed" if m["id"] in finished else "todo"
                k[key] = k.get(key, 0) + 1
        size = Counter(m["series"] for m in cards)
        size.update({s: sum(k.values()) for s, k in more.items()})
        return cards, more, series_order(set(size), ready, size)

    # The shelf's order, the same for every account: config [shelf] first (POPEYE, FUDGE), then the rest by how
    # many people read them lately (access log, refreshed in the background at most once an hour, so no shelf
    # load waits for the log), then the most translated. Only the order goes out: no counts, no progress.
    heat = {"at": None, "series": {}, "busy": False}
    heat_lock = threading.Lock()
    app.state.heat_inline = False  # tests: count right away instead of in the background
    HEAT_EVERY = 3600

    def series_order(names: set[str], ready: Counter, size: Counter) -> list[str]:
        first = [s for s in cfg.shelf_first if s in names]
        readers = series_heat()
        return first + sorted(names - set(first), key=lambda s: (-readers.get(s, 0), -ready[s], -size[s], s))

    def series_heat() -> dict[str, int]:
        with heat_lock:
            stale = heat["at"] is None or time.monotonic() - heat["at"] > HEAT_EVERY
            start = stale and not heat["busy"]
            if start:
                heat["busy"] = True
        if start:
            if app.state.heat_inline:
                count_heat()
            else:
                try:
                    threading.Thread(target=count_heat, daemon=True).start()
                except RuntimeError as e:  # can't start a thread right now: try again on a later shelf load
                    print(f"shelf order: {e}", file=sys.stderr)
                    with heat_lock:
                        heat["busy"] = False
        return heat["series"]

    def start_heat():
        series_heat()

    def count_heat():
        try:
            of = {m["id"]: m["series"] for m in store.magazines()}
            counted = guard.series_readers(access_log.newest_first(include_old=True), of, cfg.shelf_days)
        except Exception as e:  # noqa: BLE001 - best effort: the shelf keeps its last order
            print(f"shelf order: could not count readers: {e}", file=sys.stderr)
            counted = None
        with heat_lock:
            if counted is not None:
                heat["series"] = counted
            heat["at"], heat["busy"] = time.monotonic(), False

    @app.get("/api/library")
    def get_library(request: Request):
        cards, more, order = shelf(request)
        # what each issue is about (maglens.tags): a theme line on its card, tags for the shelf's topic list
        tagged = store.issue_tags()
        for c in cards:
            t = tagged.get(c["id"])
            if t and not c.get("placeholder"):
                c["theme"], c["tags"] = t["theme"], list(t["tags"])
        base = {"magazines": cards, "more": more, "order": order, "user": request.state.user, "auth": auth.enabled,
                "topics": tags.GROUPS, "about": {s: cfg.shelf_about[s] for s in order if s in cfg.shelf_about}}
        if not is_admin(request):
            return base
        return {**base, "dir": str(cfg.library_dir), "mock": type(engine).__name__ == "MockEngine",
                "manual": bool(getattr(engine, "manual", False)), "model": cfg.model,
                "total_cost": round(store.total_cost(), 4)}

    @app.post("/api/library/rescan")
    def rescan(request: Request):
        require_admin(request)
        return {"magazines": library.scan_all(cfg, store)}

    @app.get("/api/progress")
    def progress(request: Request):
        """Overall progress + the background runner's status. Readers only get availability."""
        mags = visible_mags(request)
        if not is_admin(request):
            return {"magazines": mags}
        runner = None
        f = cfg.data_dir / "runner.json"
        if f.exists():
            try:
                runner = json.loads(f.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                runner = None
        return {"done": sum(m["done"] for m in mags), "pages": sum(m["pages"] for m in mags),
                "cost": round(store.total_cost(), 4),
                "magazines": [{"id": m["id"], "title": m["title"], "series": m["series"], "done": m["done"],
                               "pages": m["pages"], "available": m["available"], "cover": m["cover"],
                               "cost": round(m["cost"] or 0, 4)} for m in mags],
                "runner": runner}

    # Per-issue derived caches (skip list + TOC), invalidated automatically whenever the DB version changes.
    issue_cache_lock = threading.Lock()
    issue_cache_ver: list = [None]
    skip_cache: dict[str, list[int]] = {}
    toc_cache: dict[str, list[dict]] = {}

    def _issue_cache_sync():
        ver = store.version()
        if issue_cache_ver[0] != ver:
            skip_cache.clear()
            toc_cache.clear()
            issue_cache_ver[0] = ver
        return ver

    def cached_skip(mag_id: str) -> list[int]:
        with issue_cache_lock:
            ver = _issue_cache_sync()
            if mag_id in skip_cache:
                return list(skip_cache[mag_id])
        skip = inserted_pages(store, mag_id)
        with issue_cache_lock:
            if _issue_cache_sync() == ver:
                skip_cache[mag_id] = skip
        return list(skip)

    @app.get("/api/mag/{mag_id}/toc")
    def get_toc(mag_id: str, request: Request):
        """Table of contents for the reader: each page's headline (first `title` block), in page order. Ads,
        covers, inserted promo pages, continuations and repeats are left out; page kinds aren't sent."""
        throttle(request, mag_id, -1, "data")
        mag_or_404(mag_id, request)
        with issue_cache_lock:
            ver = _issue_cache_sync()
            if mag_id in toc_cache:
                return {"toc": toc_cache[mag_id]}
        rows = store.all_pages(mag_id)
        skip_list = inserted_pages(store, mag_id, rows)
        skip, out, last = set(skip_list), [], None
        for row in rows:
            d = row["data"] or {}
            if row["page"] in skip or d.get("page_kind") in ("ad", "cover", "toc"):  # toc: the magazine's own
                continue
            t = next((" ".join(b["zh"].split()) for b in d.get("blocks", []) if b.get("type") == "title"
                      and isinstance(b.get("zh"), str) and toc_title(b["zh"])), "")
            if not t or t == last or TOC_CONTINUED.match(t):
                continue
            out.append({"page": row["page"], "title": t if len(t) <= 60 else t[:59] + "…"})
            last = t
        with issue_cache_lock:
            if _issue_cache_sync() == ver:
                skip_cache[mag_id] = skip_list
                toc_cache[mag_id] = out
        return {"toc": out}

    @app.get("/api/mag/{mag_id}")
    def get_mag(mag_id: str, request: Request):
        m = mag_or_404(mag_id, request)
        st, skip = store.page_statuses(mag_id), cached_skip(mag_id)
        # pages that are one picture across both, which side the issue is bound on, the grey band above and
        # below its page images (maglens.spreads; None for an issue not looked at)
        sp = store.spreads(mag_id)
        sp = sp and {k: sp.get(k) for k in ("binding", "pairs", "trim")}
        if not is_admin(request):
            return {**reader_mag(m), "statuses": st, "skip": skip, "spreads": sp}
        return {**m, "statuses": st, "skip": skip, "spreads": sp}

    @app.get("/api/mag/{mag_id}/page/{n}.png")
    def page_png(mag_id: str, n: int, request: Request, w: int = 1600):
        throttle(request, mag_id, n, "thumb" if w <= 360 else "img")
        m = mag_or_404(mag_id, request)
        if not (0 <= n < m["pages"]):
            raise HTTPException(404, "page not found")
        w = 360 if w <= 360 else 1600 if w <= 1600 else 2400
        pub = published_image(cfg, mag_id, n, w)
        if pub.exists():
            return FileResponse(pub, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"})
        if not m["path"] or not Path(m["path"]).exists():
            raise HTTPException(404, "page image not found")
        p = render.cached_png(cfg.cache_dir, mag_id, Path(m["path"]), n, w)
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/mag/{mag_id}/page/{n}")
    def page_data(mag_id: str, n: int, request: Request, ensure: bool = True):
        throttle(request, mag_id, n, "data")
        m = mag_or_404(mag_id, request)
        if not (0 <= n < m["pages"]):
            raise HTTPException(404, "page not found")
        admin = is_admin(request)
        if not admin:
            log_access(request, mag_id, n, "view")
        if ensure and admin:  # readers never trigger (paid) model calls
            jobs.ensure(mag_id, n)
            jobs.prefetch(mag_id, n)
        row = store.page(mag_id, n) or {"status": "none"}
        out = {"status": row.get("status"), "data": shown(row.get("data"), admin=admin)}
        if admin:
            out.update(error=row.get("error"), cost=row.get("cost"))
        elif out["status"] == "error":
            out["error"] = "这一页暂时没有译文"
        return out

    @app.post("/api/mag/{mag_id}/page/{n}/retranslate")
    def retranslate(mag_id: str, n: int, request: Request):
        require_admin(request)
        m = mag_or_404(mag_id)
        if not (0 <= n < m["pages"]):
            raise HTTPException(404, "page not found")
        return {"status": jobs.ensure(mag_id, n, force=True)}

    @app.post("/api/mag/{mag_id}/page/{n}/region")
    def region(mag_id: str, n: int, request: Request, bbox: list[float] = Body(..., embed=True)):
        require_admin(request)
        m = mag_or_404(mag_id)
        if not (0 <= n < m["pages"]):
            raise HTTPException(404, "page not found")
        row = store.page(mag_id, n)
        if not row or row["status"] != "done":
            raise HTTPException(409, "page not processed yet")
        data = row["data"]
        try:
            blocks, terms, usage = engine.process_region(
                m, n, bbox, store.glossary(m["series"]), data.get("page_summary"))
        except ExtractError as e:
            raise HTTPException(409, str(e))
        # past every number a drawn block has (the list gets shorter when maglens.reflow joins paragraphs)
        start = max([len(data["blocks"])] + [int(str(b.get("id"))[1:]) + 1 for b in data["blocks"]
                                             if re.fullmatch(r"r\d+", str(b.get("id")))])
        for i, b in enumerate(blocks):
            data["blocks"].append({"id": f"r{start + i}", "type": b.get("type", "other"),
                                   "bbox": b["bbox"], "ja": b.get("ja", ""), "zh": b.get("zh", ""),
                                   "note": b.get("note", ""), "supplement": True})
        store.add_terms(m["series"], terms)
        store.save_page(mag_id, n, data, usage.cost, cfg.model, PROMPT_VERSION, add_cost=True)
        return {"added": len(blocks), "data": shown(data, admin=True)}

    @app.get("/api/glossary/{series}")
    def get_glossary(series: str, request: Request):
        require_admin(request)
        return {"series": series, "terms": store.glossary(series)}

    @app.put("/api/glossary/{series}")
    def put_glossary(series: str, request: Request, terms: list[dict] = Body(..., embed=True)):
        require_admin(request)
        cleaned = []
        for t in terms:
            ja, zh, kind = t.get("ja", ""), t.get("zh", ""), t.get("kind", "")
            locked = t.get("locked", 1)
            if any(v is not None and not isinstance(v, str) for v in (ja, zh, kind)):
                raise HTTPException(400, "术语格式不对")
            if isinstance(locked, bool):
                locked = int(locked)
            elif isinstance(locked, int):
                locked = 1 if locked else 0
            else:
                raise HTTPException(400, "术语格式不对")
            cleaned.append({"ja": ja or "", "zh": zh or "", "kind": kind or "", "locked": locked})
        store.replace_glossary(series, cleaned)
        return {"ok": True}

    @app.get("/api/mag/{mag_id}/export.md", response_class=PlainTextResponse)
    def export_md(mag_id: str, request: Request):
        require_admin(request)
        m = mag_or_404(mag_id)
        out = [f"# {m['title']}\n"]
        for row in store.all_pages(mag_id):
            out.append(f"\n## 第 {row['page'] + 1} 页\n")
            for b in (row["data"] or {}).get("blocks", []):
                if b["type"] == "meta":
                    continue
                prefix = "### " if b["type"] in ("title", "heading") else ""
                out.append(f"{prefix}{b['zh']}\n")
                if b.get("note"):
                    out.append(f"> 译注：{b['note']}\n")
        return Response("\n".join(out), media_type="text/markdown; charset=utf-8")

    # ------------------------------------------------------------------ feedback
    # One JSON object per line in <data_dir>/feedback.jsonl. It only exists on the server (sync.sh
    # never uploads or overwrites it), like auth.json.
    feedback_file = guard.JsonlFile(cfg.data_dir / "feedback.jsonl")
    feedback_lock = threading.Lock()  # guards feedback_posts; sync handlers run in a thread pool
    # (user name, client IP) -> recent post times (monotonic). Keyed by IP too because the public
    # trial account is shared: one visitor hitting the limit must not silence everyone else on it.
    feedback_posts: dict[tuple[str, str], list[float]] = {}
    feedback_pruned = [time.monotonic()]  # every guest is a new name: sweep idle keys now and then

    @app.post("/api/feedback")
    def feedback_add(request: Request, mag_id: Any = Body(None), page: Any = Body(None),
                     text: Any = Body(None)):
        if not isinstance(mag_id, str) or not mag_id:
            raise HTTPException(400, "缺少杂志")
        m = mag_or_404(mag_id, request)  # a scoped reader gets 404 for issues hidden from them
        if not isinstance(page, int) or isinstance(page, bool) or not 0 <= page < m["pages"]:
            raise HTTPException(400, "页码不对")
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            raise HTTPException(400, "请写下你的意见")
        if len(text) > FEEDBACK_MAX_CHARS:
            raise HTTPException(400, f"最多 {FEEDBACK_MAX_CHARS} 字")
        _check_utf8(text, "反馈内容里有不能用的字符")
        name, now, ip = request.state.user["name"], time.monotonic(), guard.client_key(client_ip(request))
        key = (name, ip)
        guest = bool(request.state.user.get("guest"))
        entry = {"time": guard.utc_now(), "user": name,
                 "mag_id": mag_id, "title": m["title"], "page": page, "text": text}
        with feedback_lock:
            recent = [t for t in feedback_posts.get(key, []) if now - t < FEEDBACK_WINDOW]
            if len(recent) >= FEEDBACK_MAX_POSTS:
                feedback_posts[key] = recent
                raise HTTPException(429, "反馈太频繁了，请过一会儿再发")
            ip_check = [("feedback_guests_ip", (ip,))]  # all guests on this IP together
            if guest and app.state.limiter.hit(ip_check, record=False):
                raise HTTPException(429, "反馈太频繁了，请过一会儿再发")
            try:
                feedback_file.append(entry)
            except OSError as e:
                print(f"feedback.jsonl write failed: {e}", file=sys.stderr)
                raise HTTPException(503, "暂时保存不了反馈，请稍后再试")
            if guest:  # counted only once it is saved
                app.state.limiter.hit(ip_check)
            feedback_posts[key] = recent + [now]
            if now - feedback_pruned[0] >= 60:  # at most once a minute, not on every post
                feedback_pruned[0] = now
                for k in [k for k, ts in feedback_posts.items() if not ts or now - ts[-1] >= FEEDBACK_WINDOW]:
                    del feedback_posts[k]
        return {"ok": True}

    @app.get("/api/feedback")
    def feedback_list(request: Request, limit: int = FEEDBACK_LIST_DEFAULT):
        require_admin(request)
        limit = max(1, min(limit, FEEDBACK_LIST_MAX))
        return {"feedback": feedback_file.entries(newest=limit)}

    # ------------------------------------------------------------------ reading position
    # "继续阅读" per account, so it follows the account across devices (maglens/reading.py). Pages are
    # 0-based. The frontend only uses this when logged in; local single-user mode keeps localStorage.
    def shared_account(request: Request) -> bool:
        """Issue-limited readers the admin made are shared trial accounts (posted publicly, used by many
        people), so a server-side position would leak one stranger's place to the next: keep theirs per
        browser. A guest is one browser: its place is its own (kept in reading.json.guests)."""
        return handed_around(request.state.user or {})

    def reading_for(request: Request) -> ReadingState | GuestReading:  # same get / put
        return guest_reading if (request.state.user or {}).get("guest") else reading

    @app.get("/api/reading")
    def reading_get(request: Request):
        if shared_account(request):
            return {"last": None, "pages": {}}
        # only issues this account can open now (same rule as mag_or_404): a scope narrowed since, or an
        # issue taken down, is left out
        all_mags = store.magazines()
        mags = {m["id"]: m for m in all_mags
                if is_admin(request) or (available(m) and can_see(request, m["id"], all_mags))}
        try:  # best effort, like the access log: the frontend falls back to localStorage
            saved = reading_for(request).get(request.state.user["name"])  # newest first
        except OSError as e:
            print(f"reading.json read failed: {e}", file=sys.stderr)
            saved = {}
        pages = {k: e for k, e in saved.items() if k in mags and e["page"] < mags[k]["pages"]}
        last = next(({"mag_id": k, **v} for k, v in pages.items()), None)
        return {"last": last, "pages": pages}

    @app.put("/api/reading")
    def reading_put(request: Request, mag_id: Any = Body(None), page: Any = Body(None), at: Any = Body(None)):
        # `at` (the client's clock) is accepted but ignored: phones' clocks drift, and the frontend saves
        # within a couple of seconds of the page change, so the server's time orders devices well enough.
        throttle(request, mag_id if isinstance(mag_id, str) else "", page if isinstance(page, int) else -1,
                 "reading")
        if not isinstance(mag_id, str) or not mag_id:
            raise HTTPException(400, "缺少杂志")
        m = mag_or_404(mag_id, request)  # a scoped reader gets 404 for issues hidden from them
        if not isinstance(page, int) or isinstance(page, bool) or not 0 <= page < m["pages"]:
            raise HTTPException(400, "页码不对")
        now = guard.utc_now(ms=True)
        if shared_account(request):
            return {"ok": True, "at": now, "saved": False}
        try:
            reading_for(request).put(request.state.user["name"], mag_id, page, now)
        except OSError as e:
            print(f"reading.json write failed: {e}", file=sys.stderr)
            raise HTTPException(503, "暂时保存不了阅读进度")
        return {"ok": True, "at": now}

    # ------------------------------------------------------------------ reader behaviour (maglens/analytics.py)
    events_log = guard.JsonlFile(cfg.data_dir / "events.jsonl", analytics.EVENTS_MAX_BYTES)

    @app.post("/api/events")
    def events_add(request: Request, body: Any = Body(None)):
        """A batch of reader events. Readers and guests only: admins (and local single-user mode) aren't
        recorded. JSON only, so a cross-site form can't post here. Issue ids must be ones this account can
        open, so nobody can add made-up issues to the admin's summary. (Sync: the file write runs in the
        thread pool, not on the event loop.)"""
        user = request.state.user or {}
        if not auth.enabled or user.get("role") == "admin":
            return Response(status_code=204)
        if not request.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(415, "JSON only")
        # rate limit, but not via throttle(): a busy reader's telemetry mustn't show up as 「被限速」 in 访问
        ip = guard.client_key(client_ip(request))
        checks = [("events", (user["name"], ip))] + ([("events_guests_ip", (ip,))] if user.get("guest") else [])
        if over := app.state.limiter.hit(checks):
            raise HTTPException(429, guard.TOO_FAST, headers={"Retry-After": str(over[1])})
        sid, batch = (body.get("sid"), body.get("events")) if isinstance(body, dict) else (None, None)
        if not (isinstance(sid, str) and 0 < len(sid) <= 40 and isinstance(batch, list)):
            raise HTTPException(400, "bad batch")
        _check_utf8(sid, "bad batch")
        # who to count as one person: the account, or for a shared account (the public trial, a limited one:
        # many strangers) the account plus this browser's random id; guests are one browser each already.
        # Use '#' instead of '·' so a shared account named 「游客」 never collides with GUEST_PREFIX (「游客·」).
        raw_vid = body.get("vid")
        if isinstance(raw_vid, str) and 0 < len(raw_vid) <= 40:
            _check_utf8(raw_vid, "bad batch")
            vid = raw_vid
        else:
            vid = sid
        who = f"{user['name']}#{vid}" if handed_around(user) else user["name"]
        cleaned = [(raw, ev) for raw in batch[:analytics.BATCH_MAX] if (ev := analytics.clean(raw))]
        named = {ev[1]["mag"] for _, ev in cleaned if "mag" in ev[1]}
        allowed: dict[str, int] = {}  # issue -> its page count
        if named:  # only the issues this batch names, and only whether this account may open them
            mags = store.magazines()
            allowed = {m["id"]: m["pages"] for m in mags
                       if m["id"] in named and available(m) and can_see(request, m["id"], mags)}
        now, rows = datetime.now(timezone.utc), []
        for raw, ev in cleaned:
            if "mag" in ev[1] and (ev[1]["mag"] not in allowed or ev[1].get("page", 0) >= allowed[ev[1]["mag"]]):
                continue  # not an issue this account can open, or a page it doesn't have
            t = now - timedelta(milliseconds=analytics.ago(raw))  # when it happened, not when it arrived
            rows.append({"time": t.isoformat(timespec="seconds"), "user": who, "sid": sid,
                         "e": ev[0], "p": ev[1]})
        try:  # best effort, like the access log
            events_log.append_many(rows)
        except OSError as e:
            print(f"events log write failed: {e}", file=sys.stderr)
            return {"ok": False, "kept": 0}
        return {"ok": True, "kept": len(rows)}

    @app.get("/api/analytics")
    def analytics_summary(request: Request, hours: int = 24 * 7):
        require_admin(request)
        hours = max(1, min(hours, 24 * 90))
        s = analytics.summarize(events_log.newest_first(include_old=True), hours, ordered_desc=True)
        mags = {m["id"]: m for m in store.magazines()}
        for mag_id in [k for k in s["mags"] if k not in mags]:  # taken down since: nothing to show or open
            del s["mags"][mag_id]
        for mag_id, m in s["mags"].items():
            m["title"], m["series"], m["pages"] = mags[mag_id]["title"], mags[mag_id]["series"], mags[mag_id]["pages"]
            m["deepest"] = [d for d in m["deepest"] if d <= m["pages"]]  # a made-up page 999999: dropped
            m["median_deepest"] = analytics.median(m["deepest"])
        return s

    # ------------------------------------------------------------------ access log (admin only)
    # <data_dir>/access.jsonl: one line per reader page view and per 429. Server-only, like feedback.
    @app.get("/api/access/summary")
    def access_summary(request: Request, hours: int = guard.SUMMARY_DEFAULT_HOURS):
        require_admin(request)
        hours = max(1, min(hours, guard.SUMMARY_MAX_HOURS))
        s = guard.summarize(access_log.newest_first(include_old=True), hours,
                            ordered_desc=True, oldest_time=access_log.oldest_time(include_old=True))
        mags = store.magazines()
        titles = {m["id"]: (m["title"], m["series"]) for m in mags + store.catalog({m["id"] for m in mags})}
        openable = {m["id"] for m in mags}
        for mag_id, m in s["mags"].items():
            m["title"], m["series"] = titles.get(mag_id, (mag_id, ""))
            m["open"] = mag_id in openable  # still on this server: the admin can jump to it
        return s

    # ------------------------------------------------------------------ tokyo dispatch ("日潮速报")
    # Offline-generated daily/bi-daily fashion issues under <data_dir>/news/<YYYY-MM-DD>/.
    # Read-only on the server (never calls models); open to every logged-in reader, guest and admin.
    news_dir = cfg.data_dir / "news"

    @app.get("/api/news")
    def news_index(request: Request):
        return {"issues": news.list_issues(news_dir), "user": request.state.user, "auth": auth.enabled}

    @app.get("/api/news/{date}")
    def news_issue(date: str, request: Request):
        throttle(request, f"news:{date}", 0, "data")
        issue = news.load_issue(news_dir, date)
        if not issue:
            raise HTTPException(404, "没有这一期速报")
        return issue

    @app.get("/api/news/{date}/img/{name}")
    def news_image(date: str, name: str, request: Request):
        throttle(request, f"news:{date}", 0, "thumb")
        path = news.image_path(news_dir, date, name)
        if not path:
            raise HTTPException(404, "图片不存在")
        mtype = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(
            path.suffix.lower()
        )
        return FileResponse(path, media_type=mtype, headers={"Cache-Control": "private, max-age=86400"})

    # ------------------------------------------------------------------ film wardrobe ("电影衣橱")
    # Offline-generated illustrated film lookbooks under <data_dir>/wardrobe/<slug>/.
    # Read-only on the server (never calls models); open to every logged-in reader, guest and admin.
    wardrobe_dir = cfg.data_dir / "wardrobe"

    @app.get("/api/wardrobe")
    def wardrobe_index(request: Request):
        return {"episodes": wardrobe.list_episodes(wardrobe_dir), "user": request.state.user, "auth": auth.enabled}

    @app.get("/api/wardrobe/{slug}")
    def wardrobe_episode(slug: str, request: Request):
        throttle(request, f"wardrobe:{slug}", 0, "data")
        ep = wardrobe.load_episode(wardrobe_dir, slug)
        if not ep:
            raise HTTPException(404, "没有这一期电影衣橱")
        return ep

    @app.get("/api/wardrobe/{slug}/img/{name}")
    def wardrobe_image(slug: str, name: str, request: Request):
        throttle(request, f"wardrobe:{slug}", 0, "thumb")
        path = wardrobe.image_path(wardrobe_dir, slug, name)
        if not path:
            raise HTTPException(404, "图片不存在")
        mtype = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(
            path.suffix.lower()
        )
        return FileResponse(path, media_type=mtype, headers={"Cache-Control": "private, max-age=86400"})

    web = ROOT / "web"

    # Inject per-content ?v=<sha256[:8]> on HTML shells so returning Safari / PWA tabs never mix stale JS/CSS.
    def _v(name: str) -> str:
        return hashlib.sha256((web / name).read_bytes()).hexdigest()[:8]

    css_v, app_v, login_v = _v("style.css"), _v("app.js"), _v("login.js")
    admin_css_v, admin_js_v = _v("admin.css"), _v("admin.js")
    index_html = (web / "index.html").read_text(encoding="utf-8") \
        .replace('href="style.css"', f'href="style.css?v={css_v}"', 1) \
        .replace('src="app.js"', f'src="app.js?v={app_v}"', 1).encode("utf-8")
    login_html = (web / "login.html").read_text(encoding="utf-8") \
        .replace('href="style.css"', f'href="style.css?v={css_v}"', 1) \
        .replace('src="login.js"', f'src="login.js?v={login_v}"', 1).encode("utf-8")
    admin_html = (web / "admin.html").read_text(encoding="utf-8") \
        .replace('href="style.css"', f'href="style.css?v={css_v}"', 1) \
        .replace('href="admin.css"', f'href="admin.css?v={admin_css_v}"', 1) \
        .replace('src="admin.js"', f'src="admin.js?v={admin_js_v}"', 1).encode("utf-8")
    about_html = (web / "about.html").read_text(encoding="utf-8") \
        .replace('href="style.css"', f'href="style.css?v={css_v}"', 1).encode("utf-8")

    _etag = lambda b: f'"{hashlib.sha256(b).hexdigest()[:16]}"'
    index_etag, login_etag, admin_etag, about_etag = (
        _etag(index_html), _etag(login_html), _etag(admin_html), _etag(about_html))

    def _html(body: bytes, etag: str, request: Request) -> Response:
        inm = request.headers.get("if-none-match", "")
        if any(t.strip() == "*" or t.strip().removeprefix("W/") == etag for t in inm.split(",")):
            return Response(status_code=304, headers={"ETag": etag})
        return Response(content=b"" if request.method == "HEAD" else body,
                        media_type="text/html; charset=utf-8",
                        headers={"Content-Length": str(len(body)), "ETag": etag})

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/index.html", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_index(request: Request):
        return _html(index_html, index_etag, request)

    @app.api_route("/login.html", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_login(request: Request):
        return _html(login_html, login_etag, request)

    @app.api_route("/admin.html", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_admin(request: Request):
        require_admin(request)
        return _html(admin_html, admin_etag, request)

    @app.api_route("/about.html", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_about(request: Request):
        return _html(about_html, about_etag, request)

    # Trailing-slash HTML paths break relative asset URLs (style.css, app.js); redirect to canonical path.
    @app.api_route("/index.html/", methods=["GET", "HEAD"], include_in_schema=False)
    def redirect_index():
        return RedirectResponse("/", status_code=302)

    @app.api_route("/login.html/", methods=["GET", "HEAD"], include_in_schema=False)
    def redirect_login():
        return RedirectResponse("/login.html", status_code=302)

    @app.api_route("/admin.html/", methods=["GET", "HEAD"], include_in_schema=False)
    def redirect_admin(request: Request):
        require_admin(request)
        return RedirectResponse("/admin.html", status_code=302)

    @app.api_route("/about.html/", methods=["GET", "HEAD"], include_in_schema=False)
    def redirect_about():
        return RedirectResponse("/about.html", status_code=302)

    app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app
