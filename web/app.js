"use strict";
const $ = (s, el = document) => el.querySelector(s);
const api = (p, opt) => fetch(p, opt).then(r => {
  if (r.status === 401) { location.href = "/"; throw new Error("login required"); }  // "/": a guest again, or the login page
  if (!r.ok) throw Object.assign(new Error(r.status), { status: r.status, retry: retryAfter(r) });
  return r.json();
});
// Reader rate limit (server: 429 + Retry-After). Seconds to wait, capped so a page never waits too long.
const retryAfter = r => { const v = parseInt(r.headers.get("Retry-After"), 10); return Math.min(60, Math.max(2, v > 0 ? v : 5)); };
function slowDown(sec) {
  let t = $("#slowdown");
  if (!t) { t = document.createElement("div"); t.id = "slowdown"; t.setAttribute("role", "status"); document.body.appendChild(t); }
  t.textContent = `看得太快了，休息 ${sec} 秒再继续`;
  t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => { t.hidden = true; }, Math.min(sec, 8) * 1000);
}
// ---------------------------------------------------------------- user / role
const ME = { user: null, auth: false, model: true, signup: false };   // signup: a code that opens every issue can be used
const isAdmin = () => ME.user?.role === "admin";
const canTranslate = () => isAdmin() && ME.model;  // read-only servers (--manual) have no model
function setUser(user, auth, model = ME.model) {
  ME.user = user; ME.auth = auth; ME.model = model !== false;
  document.documentElement.classList.toggle("role-reader", !isAdmin());
  document.documentElement.classList.toggle("no-model", !ME.model);
  // admins: 数据 and 用户 are pages of their own (admin.html, served to admins only); 反馈 jumps into the reader
  $("#user").innerHTML = auth && user
    ? (user.guest ? `<span class="uname">游客</span>` : "")
      + (isAdmin() ? `<a class="hbtn" href="/admin.html#data" title="谁来了、读了什么">数据</a><button id="btn-fb" title="读者提交的反馈">反馈</button><a class="hbtn" href="/admin.html#users" title="账号、邀请码、游客">用户</a>` : "")
      + (user.guest ? `<button id="unlock" class="unlock" title="试读之外的往期">解锁全部</button>`
        : `<button id="me" class="me" title="改密码、退出登录"><span class="uname">${esc(user.name)}</span><span class="me-short">我的</span></button>`) : "";
  if ($("#unlock")) $("#unlock").onclick = openUnlock;  // guests
  if ($("#me")) $("#me").onclick = openMe;               // accounts
  if ($("#btn-fb")) $("#btn-fb").onclick = openFeedback;
  // guests: just 「游客」, their session id never goes into screenshots
  setWatermark(auth && user ? `${user.guest ? "游客" : user.name} · ${location.host}` : "");
  // If startup /api/me transiently failed and a later call (e.g. showShelf) restores admin state, start progress polling.
  if (isAdmin() && typeof P !== "undefined" && !P.started && !P.timer) scheduleProgress(0);
}
// Faint diagonal "account · host" tiled over the page images: discourages reposting screenshots (not DRM).
// White glyphs with a dark outline at low opacity read on both light and dark pages, with no blend mode
// (mix-blend-mode would force extra compositing layers on iOS and interact with the box highlights).
function setWatermark(text) {
  const root = document.documentElement;
  text = text.replace(/[\u0000-\u001f\u007f\ufffe\uffff]/g, "");  // not allowed in XML: the SVG would fail to parse
  root.classList.toggle("has-wm", !!text);
  if (!text) return root.style.removeProperty("--wm");
  // squeeze long (e.g. CJK) names so they stay inside the 400x260 tile
  const wide = [...text].reduce((w, c) => w + (c.codePointAt(0) > 0x2e7f ? 1 : .6), 0) * 22 > 340;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="260" viewBox="0 0 400 260">` +
    `<g transform="rotate(-28 200 130)" font-family="sans-serif" font-weight="700" font-size="22" text-anchor="middle" ` +
    `fill="#fff" stroke="#000" stroke-width="1.4" paint-order="stroke">` +
    `<text x="200" y="138"${wide ? ` textLength="340" lengthAdjust="spacingAndGlyphs"` : ""}>${esc(text)}</text></g></svg>`;
  root.style.setProperty("--wm", `url("data:image/svg+xml,${encodeURIComponent(svg)}")`);
}
const esc = s => (s || "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
// passage text: escaped, and long slash lists ("UK5.0(23.5cm)/UK5.5(24.0cm)/…") may wrap after each slash
const txt = s => esc(s).replace(/[/／]/g, "$&<wbr>");
const store = {
  get(k, d) { try { const v = localStorage.getItem("maglens." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("maglens." + k, JSON.stringify(v)); } catch {} },
};

const TYPE_LABEL = { title: "标题", lead: "导语", heading: "小标题", body: "正文", caption: "图注", sidebar: "边栏",
  quote: "引语", credit: "署名", in_image: "图中文字", ad_copy: "广告", toc: "目录", meta: "页眉页码", other: "其他" };
const KIND_LABEL = { article: "文章", feature_opener: "专题开篇", toc: "目录", ad: "广告", photo: "图片页",
  listing: "信息列表", column: "专栏", cover: "封面", other: "其他" };

const S = {
  mag: null, page: 0, mode: store.get("mode", "bi"),
  // two pages at once: "auto" = only where one picture runs across both, "all" = always, "off" = never
  // (the setting this replaces was on or off: on meant always)
  spread: ["auto", "all", "off"].includes(store.get("spreads")) ? store.get("spreads") : store.get("spread", false) === true ? "all" : "auto",
  rtl: store.get("rtl", false),  // page-turn direction; default is how Chinese books turn (next = →)
  boxes: false, selecting: false, data: {}, resp: {}, polls: {},
  fit: store.get("fit", "page"), zoom: store.get("zoom", 1),
  tap: store.get("tap", "sheet"),  // phones: "sheet" (tap a passage -> the sheet scrolls to it) or "bubble"
  thumbsMag: null,
};
// Phones (portrait): the page fills the screen and the translation lives in a bottom sheet with three
// heights: 0 = just a strip with the page title, 1 = half the screen, 2 = almost all of it.
const mqOn = (mq, fn) => mq.addEventListener ? mq.addEventListener("change", fn) : mq.addListener?.(fn);
// Native <dialog> modal API arrived in Safari 15.4; older iPadOS / iOS (13.4–15.3) run the rest of
// app.js fine, so fall back to a centered overlay + backdrop rather than making 解锁全部 / 我的 / 目录 silent.
const nativeDlg = dlg => !!(dlg && typeof dlg.showModal === "function");
const isDlgOpen = dlg => !!(dlg && (nativeDlg(dlg) ? dlg.open : dlg.hasAttribute("open")));
function openDlg(dlg) {
  if (!dlg) return;
  if (nativeDlg(dlg)) { if (!dlg.open) dlg.showModal(); return; }
  if (dlg.hasAttribute("open")) return;
  let prev = document.activeElement;
  for (const other of document.querySelectorAll("dialog.dlg-fb[open]")) {
    if (other._prevFocus) prev = other._prevFocus;
    other.removeAttribute("open"); other.classList.remove("dlg-fb"); other._prevFocus = null;
  }
  if (!dlg._fb) {
    dlg._fb = true;
    for (const fm of dlg.querySelectorAll('form[method="dialog"]'))
      fm.addEventListener("submit", e => { e.preventDefault(); closeDlg(dlg); });
    dlg.addEventListener("click", e => {
      if (e.target.closest('button[value="cancel"]')) { e.preventDefault(); closeDlg(dlg); }
    });
  }
  let bd = $("#dlg-backdrop");
  if (!bd) {
    bd = document.createElement("div"); bd.id = "dlg-backdrop";
    bd.onclick = () => { const open = document.querySelector("dialog.dlg-fb[open]"); if (open) closeDlg(open); };
    document.body.appendChild(bd);
  }
  bd.hidden = false;
  dlg._prevFocus = prev;
  dlg.classList.add("dlg-fb");
  dlg.setAttribute("open", "");
  if (dlg.tabIndex < 0) dlg.tabIndex = -1;
  try { dlg.focus(); } catch {}
}
function closeDlg(dlg) {
  if (!dlg) return;
  if (nativeDlg(dlg)) { if (dlg.open) dlg.close(); return; }
  dlg.removeAttribute("open");
  dlg.classList.remove("dlg-fb");
  const bd = $("#dlg-backdrop");
  if (bd && !document.querySelector("dialog.dlg-fb[open]")) bd.hidden = true;
  const prev = dlg._prevFocus; dlg._prevFocus = null;
  if (prev && prev.isConnected) try { prev.focus(); } catch {}
}

const SHEET = { mq: matchMedia("(max-width: 600px), (max-width: 860px) and (orientation: portrait)"),
  lvl: store.get("sheet", 0) };
const sheetOn = () => SHEET.mq.matches;
const REDUCED_MOTION_MQ = matchMedia("(prefers-reduced-motion: reduce)");
// landscape phones hide the fit/zoom buttons, so they must not inherit a fit or zoom saved elsewhere
const LANDPHONE = matchMedia("(max-height: 500px) and (orientation: landscape)");
const fixedFit = () => sheetOn() || LANDPHONE.matches;
mqOn(LANDPHONE, () => {
  if (!fixedFit() && S.mag && !$("#reader").hidden && S.thumbsMag !== S.mag.id) { buildThumbs(); syncCurThumbs(visiblePages()); centerThumb(); }
  fitPages();
});
// A picture printed across two pages (the server tells which pages: maglens.spreads) is shown as one, across
// the window, with each page's translation under it. On a screen with the room for it only.
const WIDE = matchMedia("(min-width: 900px) and (min-height: 501px)");
const autoSpread = () => S.spread === "auto" && WIDE.matches;
const spreadLayout = vis => autoSpread() && vis.length === 2;
const spreadOn = () => $("#reader").classList.contains("spread");   // what render() last decided
mqOn(WIDE, () => { if (S.mag && !$("#reader").hidden && S.spread === "auto") render(); });

// Show 「点读」 on hybrid touch tablets (e.g. iPad with keyboard) once a touch is seen; CSS handles touch-only screens on load.
// Track recent touch timestamps to guard against WebKit #214609 (iOS/iPadOS 14.x firing phantom pointerType="mouse"
// pointerenter/pointerdown events immediately after touch taps).
let lastTouch = 0, lastPtr = { type: "", at: 0 };
const COARSE_MQ = matchMedia("(hover: none), (pointer: coarse)");
const noteTouch = () => { lastTouch = Date.now(); document.documentElement.classList.add("touch-ui"); };
window.addEventListener("touchstart", noteTouch, { passive: true, capture: true });
window.addEventListener("touchend", noteTouch, { passive: true, capture: true });
const notePtr = e => {
  if (!e.pointerType) return;
  const now = Date.now();
  // WebKit #214609: ignore phantom "mouse" pointer events synthesized right after a real touch
  if (e.pointerType === "mouse" && now - lastTouch < 800) return;
  lastPtr = { type: e.pointerType, at: now };
};
document.addEventListener("pointerdown", notePtr, true);
document.addEventListener("pointerup", notePtr, true);
const isMouseHover = e => e.pointerType === "mouse" && Date.now() - lastTouch > 800;
const tapUiOn = () => sheetOn() || document.documentElement.classList.contains("touch-ui") || COARSE_MQ.matches;
const isTouchTap = () => {
  const now = Date.now();
  const hasTouch = now - lastTouch < 1000;
  const hasPtr = now - lastPtr.at < 1000 && !!lastPtr.type;
  if (hasPtr && (!hasTouch || lastPtr.at > lastTouch)) return lastPtr.type !== "mouse";
  if (hasTouch) return true;
  return COARSE_MQ.matches;
};

// ---------------------------------------------------------------- routing
function setTopNav(tab) {
  for (const a of document.querySelectorAll("#topnav a"))
    a.classList.toggle("on", a.dataset.tab === tab);
}
function closeAllDlgs() {
  for (const d of document.querySelectorAll("dialog[open]")) closeDlg(d);
}
function clearPolls() {
  for (const k of Object.keys(S.polls)) { clearTimeout(S.polls[k]); delete S.polls[k]; }
  clearTimeout(prefetchTimer); prefetchTimer = 0;
}
let routeSeq = 0;
window.addEventListener("hashchange", route);
async function route() {
  const seq = ++routeSeq;
  hidePop();    // (it hangs on <body>: leaving the reader with the pointer on a passage would leave it up)
  closeAllDlgs();
  const h = location.hash;
  const m = h.match(/^#\/m\/([\w]+)(?:\/(\d+))?(?:$|[/?#])/);
  if (m) return openReader(m[1], m[2] ? +m[2] - 1 : null, seq);
  if (h === "#/news" || h.startsWith("#/news/")) {
    const n = h.match(/^#\/news(?:\/([^/?#]+))?/);   // (any date: one no issue has gets a notice)
    if (n) return openNews(n[1] || null);
  }
  if (h === "#/wardrobe" || h.startsWith("#/wardrobe/")) {
    const w = h.match(/^#\/wardrobe(?:\/([^/?#]+))?/);   // (any slug: one no issue has gets a notice)
    if (w) return openWardrobe(w[1] || null);
  }
  showShelf(true, seq);   // #/ (every magazine) or #/t/<topic> (the issues with that tag)
}

// ---------------------------------------------------------------- reading sync
// Where each issue was left off. localStorage is the fast/offline copy (maglens.lastMag,
// maglens.last.<id> = 0-based page, maglens.at.<id> = when, ISO); when logged in the same is saved to
// the server (/api/reading) so "继续阅读" follows the account to other devices. Whichever is newer wins;
// local entries from before timestamps existed count as older than anything on the server. Local
// times are on the server's clock (offset from the HTTP Date header; once saved, the server's own
// `at`), so a phone whose clock is off doesn't win or lose by mistake. maglens.who.<id> = the account
// that wrote the entry: on a shared browser, another account's local positions are ignored. Every
// server call fails soft (offline, 429, ...): we just keep using localStorage.
const RS = { server: null, serverAt: 0, timer: 0, pending: null, skew: 0, SAVE_AFTER: 1500 };
// local single-user mode and issue-limited accounts (the shared public trial account, used by many
// strangers) keep the position in this browser only
// same rule as the server: not for a shared account (the public trial: many strangers); a guest is one browser
const syncOn = () => ME.auth && !!ME.user && !ME.user.shared;   // a shared account keeps its place per browser
const atMs = e => (e && Date.parse(e.at)) || 0;
const newer = (a, b) => (!a ? b : !b ? a : atMs(b) > atMs(a) ? b : a);
function noteSkew(r) { const d = Date.parse(r.headers.get("date")); if (d) RS.skew = d - Date.now(); }
function localPos(id) {
  // who.<id>: the account that read it here, or "" for a guest/shared account (this browser's, whoever it is now).
  // A private account takes its own and anonymous local places; a guest or shared account never inherits a private account's.
  const page = store.get("last." + id, null), who = store.get("who." + id, null);
  const mine = who === null || who === "" || (!ME.user?.guest && !ME.user?.shared && who === ME.user?.name);
  if (!Number.isInteger(page) || (ME.auth && !mine)) return null;
  return { mag_id: id, page, at: store.get("at." + id, "") };
}
// newest known position in one issue (server or this browser), or null
function knownPos(id) {
  const s = RS.server?.pages?.[id];
  return newer(localPos(id), s && { mag_id: id, ...s });
}
async function loadServerPos(freshMs = 0) {
  if (!syncOn()) return null;
  if (freshMs > 0 && RS.server && Date.now() - RS.serverAt < freshMs) return RS.server;
  try {
    const r = await fetch("/api/reading", { cache: "no-store" });
    noteSkew(r);
    if (r.ok) { RS.server = await r.json(); RS.serverAt = Date.now(); }
  } catch {}
  return RS.server;
}
async function resumePage(id) {
  await loadServerPos(4000);
  return knownPos(id)?.page ?? 0;
}
function rememberPos(id, page) {
  store.set("lastMag", id); store.set("last." + id, page);
  store.set("at." + id, new Date(Date.now() + RS.skew).toISOString());
  if (ME.auth && ME.user) store.set("who." + id, (ME.user.guest || ME.user.shared) ? "" : ME.user.name);
  if (!syncOn()) return;
  if (RS.pending && RS.pending.mag_id !== id) flushPos();  // switched issues: keep where the last one stopped
  RS.pending = { mag_id: id, page };
  clearTimeout(RS.timer);
  RS.timer = setTimeout(flushPos, RS.SAVE_AFTER);  // only once the reader stays on a page
}
function flushPos(keepalive = false) {
  clearTimeout(RS.timer);
  const body = RS.pending;
  if (!body) return Promise.resolve();
  RS.pending = null;
  return fetch("/api/reading", { method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), keepalive })
    .then(r => { noteSkew(r); return r.ok ? r.json() : null; })
    .then(j => {
      if (!j) return;
      if (store.get("last." + body.mag_id) === body.page) store.set("at." + body.mag_id, j.at);  // one clock
      if (RS.server) {
        const at = atMs({ at: j.at });
        if (!RS.server.pages[body.mag_id] || at >= atMs(RS.server.pages[body.mag_id]))
          RS.server.pages[body.mag_id] = { page: body.page, at: j.at };
        if (!RS.server.last || at >= atMs(RS.server.last))
          RS.server.last = { mag_id: body.mag_id, page: body.page, at: j.at };
        RS.serverAt = Date.now();
      }
    })
    .catch(() => {});
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") flushPos(true); });
window.addEventListener("pagehide", () => flushPos(true));

// ---------------------------------------------------------------- shelf
async function showShelf(byLink = false, seq = routeSeq) {
  // from one topic to another (a link: #/ <-> #/t/...) the shelf is already up: same data, not a new visit.
  // Anything else that draws it again (rescan, ...) fetches afresh.
  const moving = byLink && !$("#shelf").hidden && SH.data;
  $("#reader").hidden = true; $("#tools").hidden = true; $("#news").hidden = true; $("#wardrobe").hidden = true; $("#shelf").hidden = false;
  $("#bar").classList.remove("reading");
  setTopNav("shelf");
  clearPolls();
  clearNewsRetry();
  const flushed = flushPos();  // coming back from the reader: save where it stopped right away
  dwellEnd();
  closeNewsLightbox();   // left open on the news or wardrobe page (the back button)
  let data;
  if (moving) {
    data = SH.data;
  } else {
    try {
      data = await Promise.all([
        api("/api/library"),
        flushed.then(() => loadServerPos()),
        api("/api/news").catch(() => ({ issues: [] })),
        api("/api/wardrobe").catch(() => ({ episodes: [] })),
      ]);
    } catch (e) {
      if (seq !== routeSeq || $("#shelf").hidden) return;
      if (e.status === 429) slowDown(e.retry);
      $("#grid").innerHTML = `<div class="empty">书架暂时加载不出来（${esc(String(e.status || e.message))}）<br><button type="button" id="shelf-retry">重试</button></div>`;
      if ($("#shelf-retry")) $("#shelf-retry").onclick = () => showShelf(false);
      return;
    }
    if (seq !== routeSeq || $("#shelf").hidden) return;
    SH.data = data;
  }
  const [lib, server, newsList, wardrobeList] = data;
  if (!moving) {
    setUser(lib.user, lib.auth);
    if (!isAdmin() && !P.last) P.last = { magazines: lib.magazines.filter(m => !m.placeholder) };
    renderShelfBanners(newsList?.issues || [], wardrobeList?.episodes || []);
    track("shelf");  // the top of the funnel (after setUser: on a fresh load we only now know who this is)
    inappHint();
    lib.magazines.sort(byIssue);
    const ready = lib.magazines.filter(m => m.available).length;
    $("#status").textContent = "";
    $("#shelf-head").innerHTML = isAdmin()
      ? `${lib.magazines.filter(m => !m.placeholder).length} 本` + (lib.mock ? ` · <span class="warn">模拟模式：未检测到 ANTHROPIC_API_KEY</span>` : "") +
        ` <button id="rescan" title="杂志目录：${esc(lib.dir)}">重新扫描</button>`
      : `${ready} 本可以阅读`;
    if ($("#rescan")) $("#rescan").onclick = async () => { await api("/api/library/rescan", { method: "POST" }); showShelf(); };

    // continue reading: the magazine read last (on this browser or, when logged in, on any device of
    // this account), at the newest page known for it
    const openable = id => lib.magazines.find(m => m.id === id && canOpen(m));
    const cand = [localPos(store.get("lastMag")), server?.last].filter(e => e && openable(e.mag_id))
      .reduce((a, b) => newer(a, b), null);
    const last = cand && openable(cand.mag_id);
    $("#continue").innerHTML = last ? (() => {
      const p = (knownPos(last.id)?.page ?? 0) + 1;
      // no page in the link: route() resolves the newest position when it is clicked, so a shelf left
      // open for hours doesn't send the reader back (and save that old page over a newer one)
      return `<a class="cont" href="#/m/${last.id}">
        <span class="sticker" aria-hidden="true">つづき！</span>
        <img alt="" src="/api/mag/${last.id}/page/${last.cover || 0}.png?w=360">
        <span class="info">
          <span class="k">上次读到这儿</span>
          <span class="ttl">${esc(`${seriesName(last)} ${issueName(last)}`)}</span>
          <span class="row"><span class="bar"><i style="width:${pct(p, last.pages).toFixed(1)}%"></i></span>第 ${p} / ${last.pages} 页</span>
        </span>
        <span class="go">接着读 →</span>
      </a>`;
    })() : "";
  }

  // one row per series, with a sticker index on top so every magazine is visible at a glance. Issues this
  // account can't open come as a count per series (lib.more) and close the row as one "还有 N 期" card.
  // series in the server's order (lib.order: config [shelf] first, then the most read; the same for every account)
  const groups = new Map();
  for (const m of lib.magazines) (groups.get(m.series) || groups.set(m.series, []).get(m.series)).push(m);
  // lib.more: {series: {closed, todo}}, issues translated but not for this account / not online yet
  const more = lib.more || {}, closed = closedWord(lib.user);
  const extra = s => (more[s]?.closed || 0) + (more[s]?.todo || 0);
  const total = mags => mags.length + extra(mags[0].series);  // a group is real cards or one placeholder
  const rank = seriesRank(lib);
  const series = [...groups.values()].sort((a, b) => rank(a[0].series) - rank(b[0].series));
  const count = mags => `${total(mags)}`;
  const moreCard = mags => {
    const s = mags[0].series, n = extra(s), c = more[s]?.closed || 0, t = more[s]?.todo || 0;
    if (!n) return "";
    const why = [c && (c === n ? closed : `${c} 期${closed}`), t && (t === n ? "即将上线" : `${t} 期即将上线`)]
      .filter(Boolean).join(" · ");
    const lock = c && lib.user?.guest;  // a guest: tap to see how to get the rest
    return `<div class="card more${lock ? " lock" : ""}"${lock ? ` role="button" tabindex="0"` : ""}>
      <div class="ph" aria-hidden="true"><span class="n">${n}</span><span>期</span></div>
      <div class="t">还有 ${n} 期</div>
      <div class="s">${why}</div>
    </div>`;
  };
  // topics (maglens.tags): each issue's tags. The shelf's left side (wide screens) lists the magazines and the
  // topics by group, like the signs on a bookshelf; narrow screens keep the magazine stickers and get a row of
  // topic chips under them. #/t/<topic> shows every issue with that tag, across magazines.
  const openNow = lib.magazines.filter(canOpen);
  const tagN = new Map();
  for (const m of openNow) for (const t of m.tags || []) tagN.set(t, (tagN.get(t) || 0) + 1);
  const topics = (lib.topics || []).map(([g, ts]) => [g, ts.filter(t => tagN.get(t))]).filter(([, ts]) => ts.length);
  const topic = shelfTopic();
  const topicLink = (t, cls) => `<a class="${cls}${t === topic ? " on" : ""}" href="#/t/${encodeURIComponent(t)}"
    ${t === topic ? `aria-current="page"` : ""}>${esc(t)}<span class="n">${tagN.get(t)}</span></a>`;
  $("#side").innerHTML = series.length ? `
    <a class="side-all${topic ? "" : " on"}" href="#/"${topic ? "" : ` aria-current="page"`}>全部<span class="n">${openNow.length}</span></a>
    <div class="side-k">杂志</div>
    ${series.map((mags, i) => `<a class="side-mag" href="#/" data-to="ser-${i}">${esc(seriesName(mags[0]))}<span class="n">${mags.filter(canOpen).length || "—"}</span></a>`).join("")}
    ${topics.length ? `<div class="side-k">主题</div>` + topics.map(([g, ts]) =>
      `<div class="side-g">${esc(g)}</div>${ts.map(t => topicLink(t, "side-t")).join("")}`).join("") : ""}` : "";
  const topicRow = topics.length ? `<div class="topic-nav" aria-label="按主题找">
      <div class="mags-k">按主题找</div>
      <div class="topics">${topic ? `<a class="topic-chip" href="#/">全部</a>` : ""}${topics.flatMap(([, ts]) => ts).map(t => topicLink(t, "topic-chip")).join("")}</div>
    </div>` : "";
  if (topic) {   // one topic: its issues, the magazines in the shelf's order, newest first within each
    const hits = openNow.filter(m => (m.tags || []).includes(topic)).sort((a, b) => rank(a.series) - rank(b.series) || byIssue(a, b));
    $("#grid").innerHTML = topicRow + `<section class="topic-view">
      <div class="series-head topic-head">
        <h2>${esc(topic)}</h2>
        ${hits.length ? `<span class="sub">${hits.length} 期 · ${new Set(hits.map(m => m.series)).size} 种杂志</span>` : ""}
        <a class="topic-back" href="#/">← 全部杂志</a>
      </div>
      ${hits.length ? `<div class="topic-grid">${hits.map(card).join("")}</div>`
        : `<div class="empty">没有这个主题的杂志。<a href="#/">看全部杂志</a></div>`}
    </section>`;
  } else $("#grid").innerHTML = series.length ? `
    <nav class="mags" aria-label="杂志目录">
      <div class="mags-k">${series.length} 种杂志</div>
      <div class="chips">${series.map((mags, i) => `<button type="button" class="chip${mags.some(canOpen) ? "" : " soon"}"
        data-to="ser-${i}">${esc(seriesName(mags[0]))}<span class="n">${count(mags)}</span></button>`).join("")}</div>
    </nav>` + topicRow + series.map((mags, i) => `
    <section class="series" id="ser-${i}">
      <div class="series-head">
        <h2>${esc(seriesName(mags[0]))}</h2>
        <span class="sub">${total(mags)} 期</span>
      </div>
      ${lib.about?.[mags[0].series] ? `<p class="series-about">${esc(lib.about[mags[0].series])}</p>` : ""}
      <div class="issues">${mags.map(card).join("")}${moreCard(mags)}</div>
    </section>`).join("") : `<div class="empty">${isAdmin() ? "目录里没有找到 PDF。" : "还没有可以阅读的杂志。"}</div>`;
  for (const c of document.querySelectorAll("#grid .card.more.lock, #grid .card.soon.lock")) {
    c.onclick = openUnlock;
    c.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openUnlock(); } };
  }
  // a magazine's sticker (or its name on the left): its row. From a topic, back to every magazine first.
  const toSeries = (id, how) => {
    track(how);
    if (shelfTopic()) { SH.scrollTo = id; location.hash = "#/"; return; }
    const target = document.getElementById(id), sh = $("#shelf");
    if (target && sh) scrollToY(sh, sh.scrollTop + target.getBoundingClientRect().top - sh.getBoundingClientRect().top - 16, !REDUCED_MOTION_MQ.matches);
  };
  for (const b of document.querySelectorAll("#grid .chip")) b.onclick = () => toSeries(b.dataset.to, "chip");
  for (const a of document.querySelectorAll("#side .side-mag")) a.onclick = e => { e.preventDefault(); toSeries(a.dataset.to, "chip"); };
  for (const a of document.querySelectorAll("#side .side-t, #grid .topic-chip")) a.onclick = () => { if (a.getAttribute("href") !== "#/") track("topic"); };
  if (SH.scrollTo && !topic) {
    const target = document.getElementById(SH.scrollTo), sh = $("#shelf");
    if (target && sh) scrollToY(sh, sh.scrollTop + target.getBoundingClientRect().top - sh.getBoundingClientRect().top - 16, false);
    SH.scrollTo = null;
  } else if (topic && SH.topic !== topic) {   // a new topic: its title in view (not when the shelf just refreshes)
    const top = $("#grid").getBoundingClientRect().top - $("#shelf").getBoundingClientRect().top + $("#shelf").scrollTop;
    if ($("#shelf").scrollTop > top - 16) scrollToY($("#shelf"), Math.max(0, top - 16), false);
  }
  SH.topic = topic;
  const sideOn = topic && $("#side .side-t.on");
  if (sideOn && $("#side").clientHeight) scrollChildIntoView($("#side"), sideOn, 8, false);
  const chipOn = $("#grid .topic-chip.on"), chipBar = chipOn?.parentElement;
  if (chipOn && chipBar && chipBar.clientWidth) {
    const left = Math.max(0, chipOn.offsetLeft - (chipBar.clientWidth - chipOn.offsetWidth) / 2);
    if (chipBar.scrollTo) chipBar.scrollTo({ left }); else chipBar.scrollLeft = left;
  }
}
// #/t/<topic>: the shelf shows only that topic's issues
const shelfTopic = () => { const t = location.hash.match(/^#\/t\/(.+)$/); try { return t ? decodeURIComponent(t[1]) : null; } catch { return null; } };
// scrollTo: a magazine's row to bring into view once the shelf is drawn; data: what the shelf was drawn from
const SH = { scrollTo: null, topic: null, data: null };

// placeholders are known by name only (no pages here): a magazine with nothing translated yet
const canOpen = m => m.available || (isAdmin() && !m.placeholder);
// what an account is told about issues that are translated but not open to it
// guests: the rest comes with an account; a trial account already has one
const closedWord = user => user?.guest ? "注册后解锁" : user?.trial ? "试读不开放" : "不开放";
function card(m) {
  const open = canOpen(m), closedPh = !open && m.placeholder && m.closed;
  const lock = closedPh && ME.user?.guest;
  const sub = m.placeholder
    ? `${esc(seriesName(m))} · ${closedPh ? closedWord(ME.user) : "即将上线"}`
    : cardLine(m);
  return `
    <${open ? "a" : "div"} class="card${open ? "" : " soon"}${lock ? " lock" : ""}" data-id="${m.id}" ${open ? `href="#/m/${m.id}"` : lock ? `role="button" tabindex="0"` : ""}>
      ${open ? `<img loading="lazy" decoding="async" width="288" height="360" alt="" src="/api/mag/${m.id}/page/${m.cover || 0}.png?w=360">`
        : `<div class="ph">${closedPh ? closedWord(ME.user) : "COMING SOON"}</div>`}
      <div class="t">${esc(issueName(m))}</div>
      ${m.theme ? `<div class="th">${esc(m.theme)}</div>` : ""}
      <div class="s">${sub}</div>
      ${isAdmin() && !m.available && !m.placeholder ? `<div class="prog"><i style="width:${(100 * m.done / m.pages).toFixed(1)}%"></i></div>` : ""}
    </${open ? "a" : "div"}>`;
}

// ---------------------------------------------------------------- reader
async function openReader(id, page, seq = routeSeq) {
  $("#shelf").hidden = true; $("#news").hidden = true; $("#wardrobe").hidden = true; $("#reader").hidden = false; $("#tools").hidden = false;
  $("#bar").classList.add("reading");
  setTopNav("");
  clearNewsRetry();
  closeNewsLightbox();
  if (sheetOn()) setSheet(SHEET.lvl, false);
  const switching = !S.mag || S.mag.id !== id;
  if (switching) {
    clearPolls();
    if (prefetched.size > 120) prefetched.clear();
    let mag;
    try {
      const [m] = await Promise.all([api(`/api/mag/${id}`), page === null ? loadServerPos(4000) : null]);
      mag = m;
    } catch (e) {
      if (seq !== routeSeq || $("#reader").hidden) return;
      if (e.status === 429) slowDown(e.retry);
      S.mag = null; S.data = {}; S.resp = {}; S.thumbsMag = null;
      $("#pages").innerHTML = ""; $("#thumbs").innerHTML = "";
      $("#panel").innerHTML = `<div class="empty">${e.status === 404 || e.status === 403
        ? "这本杂志打不开或没有权限查看。" : `加载失败（${esc(String(e.status || e.message))}）`}<br><a href="#/">返回书架</a></div>`;
      if (sheetOn()) setSheet(1, false);
      return;
    }
    if (seq !== routeSeq || $("#reader").hidden) return;
    S.mag = mag; S.data = {}; S.resp = {}; S.thumbsMag = null;
    track("open", { mag: id });
    FB.draft = "";  // a draft belongs to the magazine it was written in
    setOrder();
    fillMagSelect();
    if (!P.last && !P.failed) pollProgress();
    $("#pagetotal").textContent = "/ " + S.mag.pages;
    $("#btn-export").href = `/api/mag/${id}/export.md`;
    buildThumbs();
  } else if (page === null) {
    await loadServerPos(4000);
    if (seq !== routeSeq || $("#reader").hidden) return;
  }
  const target = page === null ? (knownPos(id)?.page ?? 0) : page;
  S.page = clampPage(target);
  rememberPos(id, S.page);
  render();
}

// Page size = base size for the chosen fit mode × zoom.
//   page: whole page/spread visible · width: fill the width · height: fill the height · fill: cover the stage
const ZOOM_MIN = 0.25, ZOOM_MAX = 5;
// The page images of most issues carry a grey band above and below the page itself. In the spread layout
// the band is left out (`k`: the share of the image's height that is page), so the two pages meet as one sheet.
const trimOf = () => { const t = spreadOn() && S.mag.spreads?.trim; return Array.isArray(t) && t[0] >= 0 && t[1] >= 0 && t[0] + t[1] < 0.4 ? t : [0, 0]; };
function basePageHeight(w, h, n, k = 1) {
  const ar = S.mag.aspect * n / k;                  // width / height of everything shown
  switch (fixedFit() || spreadOn() ? "page" : S.fit) {   // phones (no fit buttons there) and spreads: always whole
    case "width": return w / ar;
    case "height": return h;
    case "fill": return Math.max(h, w / ar);
    default: return Math.min(h, w / ar);
  }
}
function fitPages(anchor) {
  const st = $("#stage"), pgs = document.querySelectorAll(".pg");
  if (!S.mag || !pgs.length || $("#reader").hidden || !st.clientWidth || !st.clientHeight) return;
  // keep the point under `anchor` (or the centre) fixed while resizing
  const rect = st.getBoundingClientRect();
  const ax = anchor ? anchor.x - rect.left : st.clientWidth / 2, ay = anchor ? anchor.y - rect.top : st.clientHeight / 2;
  const oldW = st.scrollWidth, oldH = st.scrollHeight;
  const fx = (st.scrollLeft + ax) / (oldW || 1), fy = (st.scrollTop + ay) / (oldH || 1);

  const cs = getComputedStyle(st);
  const w = st.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  const h = st.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
  const [top, bottom] = trimOf(), k = 1 - top - bottom;
  const ph = Math.max(80, Math.floor(basePageHeight(w, h, pgs.length, k) * (fixedFit() ? 1 : zoomNow()) / k));  // of the whole image
  const pw = Math.floor(ph * S.mag.aspect);
  const want = pw * (window.devicePixelRatio || 1) > 1700 ? 2400 : 1600;
  S.imgW = want;  // next render() and the prefetch use the same width -> one download per page
  pgs.forEach(p => {
    p.style.height = ph + "px"; p.style.width = pw + "px";
    // the bands hang out of #pages (which clips them); the boxes on the page still go by the whole image
    p.style.marginTop = top ? -Math.round(top * ph) + "px" : ""; p.style.marginBottom = bottom ? -Math.round(bottom * ph) + "px" : "";
    const img = p.querySelector("img"), cur = img?.getAttribute("src") || "";
    if (img && !cur.endsWith("w=" + want) && !(want === 1600 && cur.endsWith("w=2400")))
      img.src = `/api/mag/${S.mag.id}/page/${p.dataset.page}.png?w=${want}`;
  });
  st.scrollLeft = fx * st.scrollWidth - ax; st.scrollTop = fy * st.scrollHeight - ay;
  const over = st.scrollWidth > st.clientWidth + 1 || st.scrollHeight > st.clientHeight + 1;
  st.classList.toggle("pannable", over && !S.selecting);
  $("#zoom-reset").textContent = Math.round(zoomNow() * 100) + "%";
  document.querySelectorAll("#fit button").forEach(b => b.classList.toggle("on", b.dataset.fit === S.fit));
}
// A spread opens whole, whatever zoom single pages were left at; zooming into it lasts until the page is turned.
const zoomNow = () => spreadOn() ? S.szoom || 1 : S.zoom;
function setZoom(z, anchor) {
  closeBubble();
  z = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round(z * 100) / 100));
  if (spreadOn()) S.szoom = z; else { S.zoom = z; store.set("zoom", z); }
  fitPages(anchor);
}
function setFit(f) { closeBubble(); S.fit = f; store.set("fit", f); S.zoom = 1; store.set("zoom", 1); fitPages(); $("#stage").scrollTo(0, 0); }
$("#fit").onclick = e => { if (e.target.dataset.fit) setFit(e.target.dataset.fit); };
$("#zoom-in").onclick = () => setZoom(zoomNow() * 1.25);
$("#zoom-out").onclick = () => setZoom(zoomNow() / 1.25);
$("#zoom-reset").onclick = () => setZoom(1);
// ⌘/Ctrl + wheel and trackpad pinch (reported as ctrl+wheel) zoom around the pointer
$("#stage").addEventListener("wheel", e => {
  if (!e.ctrlKey && !e.metaKey) return;
  e.preventDefault();
  // one mouse-wheel notch (~100px) ≈ ×1.28; trackpad pinch sends small deltas → smooth
  setZoom(zoomNow() * Math.exp(-e.deltaY * (e.deltaMode ? 0.08 : 0.0025)), { x: e.clientX, y: e.clientY });
}, { passive: false });
// swipe left/right to turn pages (touch), unless zoomed in far enough to pan
const pinched = () => (window.visualViewport?.scale || 1) > 1.01;  // panning a pinch-zoomed page
{
  // desktop / landscape: the original quick-swipe on the page area (excluding screen edges for Safari back/forward)
  let t0 = null;
  $("#stage").addEventListener("touchstart", e => {
    const x = e.touches[0]?.clientX ?? 0;
    t0 = !sheetOn() && e.touches.length === 1 && !pinched() && !$("#stage").classList.contains("pannable")
      && !S.selecting && x >= 16 && x <= innerWidth - 16
      ? { x, y: e.touches[0].clientY, t: Date.now() } : null;
  }, { passive: true });
  $("#stage").addEventListener("touchend", e => {
    if (!t0 || !e.changedTouches.length) return;
    const dx = e.changedTouches[0].clientX - t0.x, dy = e.changedTouches[0].clientY - t0.y;
    if (Math.abs(dx) > 50 && Math.abs(dx) > 1.5 * Math.abs(dy) && Date.now() - t0.t < 800)
      go(dx > 0 ? (S.rtl ? 1 : -1) : (S.rtl ? -1 : 1), "swipe");   // same as ←/→
    t0 = null;
  }, { passive: true });
  $("#stage").addEventListener("touchcancel", () => { t0 = null; }, { passive: true });
}
// Phones (sheet UI): drag the page like a sheet of paper, on the page area and on the translation sheet.
// CSS gives both areas `touch-action: pan-y pinch-zoom`, so vertical scrolling and pinch-zoom stay native
// and every listener here can be passive. Direction is locked in the first few pixels; a drag turns the
// page past 22% of the width, or on a quick flick, and otherwise springs back.
{
  const LOCK = 10, COMMIT = 0.22, FLICK = 0.35, LONGPRESS = 500, EDGE = 16;  // px, × stage width, px/ms, ms, px
  const panel = $("#panel"), stage = $("#stage");
  const still = () => REDUCED_MOTION_MQ.matches;
  const deltaOf = dx => dx > 0 ? (S.rtl ? 1 : -1) : (S.rtl ? -1 : 1);  // same as ←/→ and the ‹ › buttons
  const canGo = d => { const v = visiblePages(); return d > 0 ? posOf(v[v.length - 1]) < S.order.length - 1 : posOf(v[0]) > 0; };
  // flags kept on <html> so CSS can hand gestures back to the browser when the page is pinch-zoomed
  const syncZoom = () => document.documentElement.classList.toggle("vv-zoomed", pinched());
  window.visualViewport?.addEventListener("resize", syncZoom);
  let g = null, busy = false;
  const move = (x, ms) => {
    for (const el of [stage, panel]) {
      el.style.transition = ms ? `transform ${ms}ms cubic-bezier(.2, .8, .2, 1)` : "none";
      el.style.transform = x ? `translateX(${x}px)` : "";
    }
  };
  const settle = (x, ms) => new Promise(res => { move(x, ms); setTimeout(res, ms); });
  const reset = () => { for (const el of [stage, panel]) { el.style.transition = ""; el.style.transform = ""; el.style.opacity = ""; } };
  // a horizontally scrollable box (wide table, textarea) keeps its own swipes
  const scrollsX = (el, root) => {
    for (; el && el !== root; el = el.parentElement)
      if (el.scrollWidth > el.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(el).overflowX)) return true;
    return false;
  };
  function start(e) {
    if (g && e.touches.length > 1) return cancel();  // a second finger joined: a pinch, not a swipe
    g = null;
    if (busy || !S.mag || $("#reader").hidden || !sheetOn() || e.touches.length !== 1 || pinched() || S.selecting || stage.classList.contains("pannable")) return;
    if (e.target.closest("input, textarea, select, button, a, label, [contenteditable], #grab, #bubble")) return;
    if (!getSelection().isCollapsed || scrollsX(e.target, e.currentTarget)) return;  // adjusting a text selection
    const t = e.touches[0];
    if (t.clientX < EDGE || t.clientX > innerWidth - EDGE) return;  // the system back gesture lives at the screen edges
    g = { x: t.clientX, y: t.clientY, t: e.timeStamp, lock: null, dx: 0, w: stage.clientWidth, v: [[e.timeStamp, t.clientX]] };
  }
  function drag(e) {
    if (!g) return;
    if (e.touches.length !== 1) return cancel();  // a second finger: this is a pinch
    const t = e.touches[0], dx = t.clientX - g.x, dy = t.clientY - g.y;
    if (!g.lock) {
      if (Math.hypot(dx, dy) < LOCK) return;
      // a long press before moving starts text selection, not a page turn
      g.lock = Math.abs(dx) > Math.abs(dy) && e.timeStamp - g.t < LONGPRESS ? "x" : "y";
      if (g.lock === "x") { hideHint(); closeBubble(); }
    }
    if (g.lock !== "x") return;
    if (!getSelection().isCollapsed) return cancel();
    g.dx = t.clientX - g.x;
    g.v.push([e.timeStamp, t.clientX]);
    while (g.v.length > 2 && e.timeStamp - g.v[0][0] > 100) g.v.shift();
    // nothing to turn to: rubber-band resistance
    const x = canGo(deltaOf(g.dx)) ? g.dx : g.dx / (1 + Math.abs(g.dx) / (g.w * 0.25)) * 0.5;
    if (!still()) move(x, 0);
  }
  async function end(e) {
    if (!g || g.lock !== "x") { g = null; return; }
    const { dx, w, v } = g; g = null;
    const [t0, x0] = v[0], [t1, x1] = v[v.length - 1];
    // px/ms over the last ~100ms of movement; a finger that rested before lifting has no speed left
    const vel = t1 > t0 && e.timeStamp - t1 < 100 ? (x1 - x0) / (t1 - t0) : 0;
    const d = deltaOf(dx);
    const flick = Math.abs(vel) > FLICK && Math.abs(dx) > 24 && Math.sign(vel) === Math.sign(dx);
    const back = Math.sign(vel) === -Math.sign(dx) && Math.abs(vel) > 0.3;  // pulled back before letting go
    if (!canGo(d) || back || !(Math.abs(dx) > COMMIT * w || flick)) {
      // a real swipe past the last page (not a nudge): spring back, then the end card
      const pastEnd = d > 0 && !canGo(d) && !back && (Math.abs(dx) > COMMIT * w || flick);
      if (!still()) { busy = true; await settle(0, 220); busy = false; }
      reset();
      if (pastEnd) openEnd();
      return;
    }
    if (still()) { reset(); return go(d, "swipe"); }
    busy = true;
    const dir = Math.sign(dx);
    await settle(dir * w, 160);
    // Hidden until the next page is in. (The whole stage moves, not #pages inside it: a shifted child would
    // widen the stage's scrollable area, and a fitPages() during the drag would mark the stage .pannable.)
    reset();
    if (!S.mag || $("#reader").hidden || !sheetOn()) { busy = false; return; }
    for (const el of [stage, panel]) el.style.opacity = "0";
    const before = location.hash;
    go(d, "swipe");
    const want = location.hash;  // set synchronously; route() renders on the hashchange that follows
    if (want === before) { reset(); busy = false; return; }
    const timer = setTimeout(() => { removeEventListener("hashchange", onHash); reset(); busy = false; }, 1000);
    function onHash() {
      clearTimeout(timer);
      if (location.hash !== want) { reset(); busy = false; return; }  // some other navigation won the race
      // the next page slides in from the other side once route() has rendered it
      setTimeout(() => {
        move(-dir * w, 0);
        for (const el of [stage, panel]) el.style.opacity = "";
        requestAnimationFrame(() => requestAnimationFrame(async () => { await settle(0, 220); reset(); busy = false; }));
      }, 0);
    }
    addEventListener("hashchange", onHash, { once: true });
  }
  function cancel() {  // the browser took over (touchcancel) or a pinch started: spring back
    if (!g) return;
    const was = g.lock === "x"; g = null;
    if (was && !still()) { busy = true; settle(0, 220).then(() => { reset(); busy = false; }); } else if (was) reset();
  }
  for (const el of [stage, panel]) {
    el.addEventListener("touchstart", start, { passive: true });
    el.addEventListener("touchmove", drag, { passive: true });
    el.addEventListener("touchend", end, { passive: true });
    el.addEventListener("touchcancel", cancel, { passive: true });
  }
  // one-time hint for first-time phone readers
  let hint = null;
  function hideHint() {
    if (!hint) return;
    const h = hint; hint = null;
    h.classList.add("out"); setTimeout(() => h.remove(), 400);
  }
  let hintObs = null;
  function maybeHint() {
    if (store.get("swipeHint", false)) { hintObs?.disconnect(); hintObs = null; return; }
    if (hint || $("#reader").hidden || !sheetOn()) return;
    store.set("swipeHint", true);
    hintObs?.disconnect(); hintObs = null;
    hint = document.createElement("div");
    hint.id = "swipe-hint"; hint.setAttribute("aria-hidden", "true");
    hint.textContent = "← 左右滑动翻页 →";
    // just above the sheet at its saved height, but never off the top of a short screen
    hint.style.bottom = Math.min(sheetLevels()[SHEET.lvl] + 18, $("#reader").clientHeight - 48) + "px";
    $("#left").appendChild(hint);
    setTimeout(hideHint, 3000);
  }
  if (!store.get("swipeHint", false)) {
    hintObs = new MutationObserver(maybeHint);
    hintObs.observe($("#reader"), { attributes: true, attributeFilter: ["hidden"] });
  }
  mqOn(SHEET.mq, () => setTimeout(maybeHint));  // after applyLayout() has built the sheet
  maybeHint(); syncZoom();
}
// drag to pan when the page is larger than the stage (not while box-selecting)
$("#stage").addEventListener("mousedown", e => {
  const st = $("#stage");
  if (S.selecting || e.button !== 0 || !st.classList.contains("pannable") || e.target.closest(".bx")) return;
  const x0 = e.clientX, y0 = e.clientY, sl = st.scrollLeft, stp = st.scrollTop;
  let moved = false;
  const move = ev => {
    if (!moved && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 4) return;
    moved = true; st.classList.add("panning");
    st.scrollLeft = sl - (ev.clientX - x0); st.scrollTop = stp - (ev.clientY - y0);
  };
  const up = () => {
    st.classList.remove("panning");
    removeEventListener("mousemove", move); removeEventListener("mouseup", up); removeEventListener("blur", up);
  };
  addEventListener("mousemove", move); addEventListener("mouseup", up); addEventListener("blur", up);
});
// refit whenever the stage changes size (window resize, divider drag, rotation, progress strip appearing)
{
  let sw = 0, sh = 0;
  new ResizeObserver(entries => {
    const r = entries[0]?.contentRect;
    if (r && (Math.abs(r.width - sw) > 1 || Math.abs(r.height - sh) > 1)) {
      if (sw && sh) closeBubble();
      sw = r.width; sh = r.height;
    }
    fitPages();
  }).observe($("#stage"));
}
// Reading order = every page except promo pages a PDF distributor slipped in (server: `skip`).
// Spreads are paired along this order, so left/right pages still line up after an inserted page.
function setOrder() {
  S.skip = new Set(S.mag.skip || []);
  S.order = [...Array(S.mag.pages).keys()].filter(i => !S.skip.has(i));
  if (!S.order.length) { S.skip = new Set(); S.order = [...Array(S.mag.pages).keys()]; }
  S.pairOf = {};        // page -> the two pages that are one picture (only pages that follow each other here)
  for (const pr of S.mag.spreads?.pairs || []) {
    const i = S.order.indexOf(pr[0]);
    if (i >= 0 && S.order[i + 1] === pr[1]) S.pairOf[pr[0]] = S.pairOf[pr[1]] = [pr[0], pr[1]];
  }
}
const posOf = p => Math.max(0, S.order.indexOf(p));
const clampPage = p => {
  p = Math.max(0, Math.min(S.mag.pages - 1, p));
  return S.skip.has(p) ? (S.order.find(i => i > p) ?? S.order[S.order.length - 1]) : p;
};
function visiblePages() {
  const o = S.order, pos = posOf(S.page);
  if (autoSpread()) return S.pairOf[o[pos]] || [o[pos]];
  if ((typeof sheetOn === "function" && sheetOn()) || S.spread !== "all" || pos === 0) return [o[pos]];
  const a = pos % 2 ? pos : pos - 1; // every two pages: [1,2] [3,4] ... (cover alone)
  return a + 1 < o.length ? [o[a], o[a + 1]] : [o[a]];
}
function go(delta, how) {
  const vis = visiblePages();
  if (delta > 0 && posOf(vis[vis.length - 1]) >= S.order.length - 1) return openEnd();  // past the last page
  const pos = Math.max(0, Math.min(S.order.length - 1, delta > 0 ? posOf(vis[vis.length - 1]) + 1 : posOf(vis[0]) - 1));
  if (how && !vis.includes(S.order[pos])) track("turn", { how });  // only a real turn
  location.hash = `#/m/${S.mag.id}/${S.order[pos] + 1}`;
}

// Warm the browser cache with the next 2 pages (2 spreads in spread mode) in reading order, at the
// width render() will ask for, so turning the page doesn't wait on the network.
const prefetched = new Set();
let prefetchTimer = 0;
function prefetchAhead(vis) {
  clearTimeout(prefetchTimer);
  const magId = S.mag?.id;
  if (!magId) return;
  prefetchTimer = setTimeout(() => {
    if (!S.mag || S.mag.id !== magId || $("#reader").hidden) return;
    if (prefetched.size > 120) prefetched.clear();
    const pos = posOf(vis[vis.length - 1]);
    for (const n of S.order.slice(pos + 1, pos + 1 + (S.spread === "all" ? 4 : 2))) {
      const url = `/api/mag/${magId}/page/${n}.png?w=${S.imgW || 1600}`;
      if (prefetched.has(url)) continue;
      prefetched.add(url);
      const im = new Image();
      im.onerror = () => prefetched.delete(url);  // e.g. rate limited: try again on a later page turn
      im.src = url;
    }
  }, 260);
}

function centerThumb() {
  const cur = $("#thumbs img.cur"), th = $("#thumbs");
  if (cur && th && th.clientWidth) {
    const left = Math.max(0, cur.offsetLeft - (th.clientWidth - cur.offsetWidth) / 2);
    if (th.scrollTo) th.scrollTo({ left }); else th.scrollLeft = left;
  }
}
function syncCurThumbs(vis) {
  for (const t of document.querySelectorAll("#thumbs img.cur")) t.classList.remove("cur");
  for (const n of vis) {
    const t = $(`#thumbs img[data-page="${n}"]`);
    if (t) {
      t.classList.add("cur");
      if (t.dataset.src && !t.getAttribute("src")) { t.src = t.dataset.src; delete t.dataset.src; }
    }
  }
}
function render() {
  if (!S.mag) return;
  const vis = visiblePages(), wide = spreadLayout(vis);
  clearTimeout(sheetActTimer);
  closeBubble(); hidePop();
  $("#reader").classList.toggle("spread", wide);
  if (S.szoomOf !== vis.join()) { S.szoomOf = vis.join(); S.szoom = 1; }
  if (T.cur?.mag !== S.mag.id || T.cur?.key !== vis.join(",")) dwellStart(S.mag.id, vis);
  $("#pageinput").value = vis[0] + 1;
  $("#peek-page").textContent = `${vis.map(n => n + 1).join("–")} / ${S.mag.pages}`;
  $("#peek-text").textContent = "译文"; delete $("#peek-text").dataset.page;
  syncToolButtons();
  // left: page images. Two pages keep the magazine's own binding (bound on the right, as most are: the lower
  // page number on the right) whatever the turn direction, so two-page photos and layouts stay in one piece.
  // `src` is omitted here so fitPages() immediately sets the exact w=1600 / w=2400 URL once (no Retina double-fetch).
  const order = S.mag.spreads?.binding === "lb" ? vis : [...vis].reverse();
  $("#pages").innerHTML = order.map(n => `
    <div class="pg" data-page="${n}">
      <img draggable="false">
      <div class="ov"></div>
    </div>`).join("");
  $("#pages").classList.toggle("showboxes", S.boxes);
  $("#pages").classList.toggle("selecting", S.selecting);
  document.querySelectorAll(".pg").forEach(bindSelect);
  document.querySelectorAll(".pg img").forEach(img => img.addEventListener("error", () => retryImage(img)));
  fitPages();
  prefetchAhead(vis);
  // thumbs
  syncCurThumbs(vis);
  centerThumb();
  // right: the translation. Under a spread: each page's under that page.
  $("#panel").innerHTML = vis.map(n => `<div class="psec${wide ? (n === order[0] ? " at-l" : " at-r") : ""}" data-page="${n}"></div>`).join("") + feedbackForm();
  $("#panel").scrollTop = 0; $("#reader").scrollTop = 0; syncTop();
  bindFeedback();
  vis.forEach(loadPage);
}

// A page image that failed: if it was the rate limit, tell the reader and load it again once allowed.
async function retryImage(img) {
  const url = img.getAttribute("src");
  if (!url || img._retrying === url) return;
  img._retrying = url;  // set before awaiting, so one failure never sends two probes
  let r; try { r = await fetch(url, { cache: "no-store" }); } catch { img._retrying = null; img.classList.remove("waiting"); return; }
  if (!img.isConnected) { img._retrying = null; return; }
  if (r.status === 401) { location.href = "/"; return; }
  if (r.status === 200) {
    try { await r.blob(); } catch {}
    img._retrying = null;
    if (!img.isConnected || img.getAttribute("src") !== url) return;
    if (img._retriedOnce !== url) { img._retriedOnce = url; img.src = url; }
    else img.classList.remove("waiting");
    return;
  }
  if (r.status !== 429) { img._retrying = null; img.classList.remove("waiting"); return; }
  const sec = retryAfter(r);
  slowDown(sec);
  img.classList.add("waiting");  // hide the browser's broken-image icon meanwhile
  img.addEventListener("load", () => img.classList.remove("waiting"), { once: true });
  setTimeout(() => { if (img.isConnected && img.getAttribute("src") === url) { img._retrying = null; img.src = url; } }, sec * 1000);
}

async function loadPage(n) {
  clearTimeout(S.polls[n]);
  const sec = $(`.psec[data-page="${n}"]`), magId = S.mag?.id;
  if (!sec || !magId) return;
  // Reuse finished page payload on rotation/layout redraw for readers so .ov stays tappable without a network flash
  const cached = !isAdmin() && S.resp?.[n];
  if (cached && cached.status === "done") {
    S.data[n] = cached.data; drawPanel(n, cached); drawBoxes(n); markThumb(n);
    return;
  }
  let r;
  try { r = await api(`/api/mag/${magId}/page/${n}`); }
  catch (e) {
    if (S.mag?.id !== magId || $("#reader").hidden || !sec.isConnected || !visiblePages().includes(n)) return;
    if (e.status === 429) {  // reading too fast: say so, then load it by itself once allowed
      sec.innerHTML = `<div class="empty">看得太快了，稍等一下译文就出来…</div>`;
      slowDown(e.retry); S.polls[n] = setTimeout(() => loadPage(n), e.retry * 1000);
      return;
    }
    sec.innerHTML = `<div class="err">加载失败：${esc(String(e.message))}</div>`; return;
  }
  if (S.mag?.id !== magId || $("#reader").hidden || !sec.isConnected || !visiblePages().includes(n)) return;
  if (r.status === "done") {
    S.data[n] = r.data; if (!S.resp) S.resp = {}; S.resp[n] = r;
    drawPanel(n, r); drawBoxes(n); markThumb(n);
  } else if (r.status === "error") {
    sec.innerHTML = head(n) + (isAdmin()
      ? `<div class="empty err">这一页处理失败：${esc(r.error)}${canTranslate() ? `<br><button type="button" class="retry-page" data-page="${n}">重试</button>` : ""}</div>`
      : `<div class="empty">这一页暂时没有译文，可以先看左边的原文。</div>`);
  } else if (r.status === "waiting") {
    sec.innerHTML = head(n) + `<div class="empty"><div class="spinner"></div>第 ${n + 1} 页排队中…<br><small>后台批处理翻到这一页后，这里会自动刷新</small></div>`;
    S.polls[n] = setTimeout(() => loadPage(n), 1500);
  } else {
    sec.innerHTML = head(n) + `<div class="empty"><div class="spinner"></div>正在识别并翻译第 ${n + 1} 页…<br><small>首次处理一页大约需要 20–60 秒，结果会缓存，下次秒开</small></div>`;
    S.polls[n] = setTimeout(() => loadPage(n), 1500);
  }
}

// Translator notes worth showing a reader: real background, not the model talking about its own process
const NOTE_META = /保留|原样|录入|辨认|辨识|校对|核对|术语表|页眉|页脚|小标|标志|logo|印花|装饰|合并|直译|推断|字样|手写|手绘|版面|排版|页码|无需翻译|不翻译|略去|省略|识别|中文原文|非日文|对话框|按原|照片|栏目名|税|待确认|统一译/i;
const showNote = note => !!note && (isAdmin() || (note.length >= 12 && !NOTE_META.test(note)));

function head(n, d, r) {
  const meta = d ? [d.meta?.coverage != null ? `文字层覆盖 ${(d.meta.coverage * 100).toFixed(0)}%` : !isAdmin() ? "" : (d.meta?.passes?.includes("manual") ? "人工翻译" : d.meta?.passes?.includes("cli") ? "批处理" : d.meta?.text_layer === false ? "无文字层·已做分块复查" : ""),
    d.meta?.passes?.length > 1 ? `${d.meta.passes.length} 轮识别` : "", isAdmin() && r?.cost ? `$${r.cost.toFixed(3)}` : ""].filter(Boolean).join(" · ") : "";
  const v = visiblePages(), first = spreadLayout(v) ? `<span class="order">${n === v[0] ? "先读" : "后读"}</span>` : "";
  return `<div class="phead"><b>P.${n + 1}</b>${first}${d?.page_kind ? `<span class="kind">${esc(KIND_LABEL[d.page_kind] || d.page_kind)}</span>` : ""}<span class="meta">${meta}</span></div>`;
}

// "2", "#1", "A": photo numbers and markers. Nothing to read, so keep them out of the panel.
const squash = s => (s || "").replace(/\s+/g, "").toLowerCase();
const trivial = b => { const z = squash(b.zh); return z.length <= 3 && !/[\u3040-\u30ff\u4e00-\u9fff]/.test(z); };
const readable = b => b.type !== "meta" && b.zh && !trivial(b);   // real text a reader would want
const showJa = b => !!b.ja && squash(b.ja) !== squash(b.zh);       // Japanese worth showing under the Chinese

function drawPanel(n, r) {
  const d = r.data, sec = $(`.psec[data-page="${n}"]`);
  if (!sec || !sec.isConnected) return;
  const blocks = d.blocks.filter(b => !trivial(b)).map(b => {
    const ja = showJa(b), btype = String(b.type || "other").replace(/[^a-z0-9_-]/gi, "");
    return `
    <div class="blk t-${btype}${ja ? " has-ja" : ""}" data-id="${esc(String(b.id))}" data-page="${n}">
      <div class="tag">${esc(TYPE_LABEL[b.type] || b.type || "")}${b.supplement ? `<span class="sup">补漏</span>` : ""}</div>
      <div class="zh">${txt(b.zh)}</div>
      ${ja ? `<div class="ja" lang="ja">${txt(b.ja)}</div>` : ""}
      ${showNote(b.note) ? `<div class="note">${txt(b.note)}</div>` : ""}
    </div>`;
  }).join("");
  // readers only get the AI page summary when the page has no text of its own (e.g. a photo page)
  const hasText = d.blocks.some(readable);
  sec.innerHTML = head(n, d, r) + (d.page_summary && (isAdmin() || !hasText) ? `<div class="summary">${esc(d.page_summary)}</div>` : "") +
    (blocks || `<div class="empty">这一页没有识别到文字</div>`);
  const pk = $("#peek-text"), first = n === visiblePages()[0];
  if (first || !pk.dataset.page) { pk.textContent = peekTitle(d); pk.dataset.page = first ? n : ""; }
  sec.querySelectorAll(".blk").forEach(el => {
    el.addEventListener("pointerenter", e => { if (isMouseHover(e)) activate(n, el.dataset.id, false); });
    el.addEventListener("pointerleave", e => { if (isMouseHover(e)) activate(n, null); });
    el.onclick = () => { closeBubble(); activate(n, el.dataset.id, false); if (spreadOn() && getSelection().isCollapsed) toBox(n, el.dataset.id); };
  });
}

// Paragraphs that start in the same column (or tier) of the page share its box: one box is drawn for them,
// under the id of the first, and stands for them all. (They are "b6", "b6.1", "b6.2": made of block b6.
// Other blocks that happen to have the same box, e.g. the whole page for want of one, keep their own.)
const boxKey = b => String(b.id).split(".")[0] + "|" + b.bbox.join();
const boxMates = (blocks, id) => { const b = (blocks || []).find(x => x.id === id); return b ? blocks.filter(x => boxKey(x) === boxKey(b)) : []; };

function drawBoxes(n) {
  const ov = $(`.pg[data-page="${n}"] .ov`), d = S.data[n];
  if (!ov || !d) return;
  const drawn = new Set();
  const boxes = d.blocks.filter(b => (b.type !== "meta" && !trivial(b)) || S.boxes)
    .filter(b => !drawn.has(boxKey(b)) && drawn.add(boxKey(b)))
    // Larger boxes first so smaller nested captions/callouts paint on top and stay tappable
    .sort((a, b) => (b.bbox[2] - b.bbox[0]) * (b.bbox[3] - b.bbox[1]) - (a.bbox[2] - a.bbox[0]) * (a.bbox[3] - a.bbox[1]));
  ov.innerHTML = boxes.map(b => {
    const [x0, y0, x1, y1] = b.bbox;
    return `<div class="bx" data-id="${esc(String(b.id))}" style="left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%"></div>`;
  }).join("");
  ov.querySelectorAll(".bx").forEach(el => {
    // Only real mouse/trackpad hover previews in #pop: on iPadOS Safari, mutating DOM in hover on a
    // touch tap cancels the first click (double-tap trap) and leaves #pop stuck on screen.
    el.addEventListener("pointerenter", e => {
      if (!isMouseHover(e) || sheetOn() || $("#bubble")) return;
      activate(n, el.dataset.id, true, true);
      showPop(n, el.dataset.id, el);
    });
    el.addEventListener("pointerleave", e => {
      if (!isMouseHover(e) || sheetOn() || $("#bubble")) return;
      activate(n, null);
      hidePop();
    });
    el.onclick = e => { e.stopPropagation(); tapBox(n, el.dataset.id, el); };
  });
}

// Container-only scroll: avoids Safari < 15.4 ignoring scrollIntoView(options) and never pans
// a pinch-zoomed visualViewport away from #left / #bubble when syncing #right.
function scrollToY(el, top, smooth = true) {
  top = Math.max(0, top);
  if (el.scrollTo) el.scrollTo({ top, behavior: smooth ? "smooth" : "auto" });
  else el.scrollTop = top;
}
function scrollChildIntoView(box, child, pad = 10, smooth = true) {
  const r = child.getBoundingClientRect(), b = box.getBoundingClientRect();
  if (r.top >= b.top + pad && r.bottom <= b.bottom - pad) return;
  const dy = (r.top < b.top + pad || r.height > b.height - pad * 2) ? r.top - b.top - pad : r.bottom - b.bottom + pad;
  scrollToY(box, box.scrollTop + dy, smooth);
}

// `box`: it is the passage on the page that was pointed at, which stands for every paragraph behind its box
function activate(n, id, scrollPanel, box) {
  document.querySelectorAll(".active").forEach(e => e.classList.remove("active"));
  if (!id) return;
  const mates = boxMates(S.data[n]?.blocks, id).map(b => b.id);
  const blks = (box && mates.length ? mates : [id]).map(i => $(`.blk[data-page="${n}"][data-id="${i}"]`)).filter(Boolean), blk = blks[0];
  const bx = [id, ...mates].map(i => $(`.pg[data-page="${n}"] .bx[data-id="${i}"]`)).find(Boolean);
  blks.forEach(b => b.classList.add("active")); bx?.classList.add("active");
  if (!scrollPanel || !blk || spreadOn()) return;   // under a spread, pointing at a passage must not scroll the pages away
  if (!sheetOn()) return scrollChildIntoView($("#right"), blk, 10, true);
  const pn = $("#panel");  // scroll only the sheet; scrollIntoView could also shift the clipped #right
  scrollToY(pn, pn.scrollTop + blk.getBoundingClientRect().top - pn.getBoundingClientRect().top - 6, true);
}

// ---------------------------------------------------------------- spreads: the translation is under the pages
const blkOf = (n, id) => boxMates(S.data[n]?.blocks, id).map(b => $(`.blk[data-page="${n}"][data-id="${b.id}"]`)).find(Boolean);
const bxOf = (n, id) => boxMates(S.data[n]?.blocks, id).map(b => $(`.pg[data-page="${n}"] .bx[data-id="${b.id}"]`)).find(Boolean);
function flash(el) { el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); }
function inView(el) {
  const r = el.getBoundingClientRect(), v = $("#reader").getBoundingClientRect();
  return r.top < v.bottom - 30 && r.bottom > v.top + 30;
}
// a click on a passage of the page goes down to its translation, a click on a translation up to its passage
// (Only the window is moved. scrollIntoView would also shift the pages inside #pages, which is what hides the
// bands above and below them.)
function bring(el) {
  const rd = $("#reader"), r = el.getBoundingClientRect(), v = rd.getBoundingClientRect();
  rd.scrollTo({ top: rd.scrollTop + r.top - v.top - Math.max(24, (rd.clientHeight - r.height) / 2), behavior: "smooth" });
}
function toText(n, id) { hidePop(); const blk = blkOf(n, id); if (blk) { bring(blk); flash(blk); } }
function toBox(n, id) { const bx = bxOf(n, id); if (bx && !inView(bx)) bring(bx); if (bx) flash(bx); }
// pointing at a passage whose translation is further down: it comes up beside the passage
function showPop(n, id, el) {
  const bs = boxMates(S.data[n]?.blocks, id).filter(b => !trivial(b)), blk = blkOf(n, id);
  if (!spreadOn() || S.selecting || !bs.length || !blk || inView(blk)) return hidePop();
  let pop = $("#pop");
  if (!pop) { pop = document.createElement("div"); pop.id = "pop"; document.body.appendChild(pop); }
  // what the panel below shows: the translation, both, or the Japanese alone (falling back to Chinese when no Japanese)
  const only = S.mode === "ja";
  const body = bs.map(b => {
    if (only) return b.ja ? `<div class="ja" lang="ja">${txt(b.ja)}</div>` : b.zh ? `<div class="zh">${txt(b.zh)}</div>` : "";
    const ja = S.mode === "bi" && showJa(b) && b.ja.length < 160 ? b.ja : "";
    return (b.zh ? `<div class="zh">${txt(b.zh)}</div>` : "") + (ja ? `<div class="ja" lang="ja">${txt(ja)}</div>` : "");
  }).join("");
  if (!body) return hidePop();
  pop.innerHTML = `<div class="pt">P.${n + 1} · 点一下看下面的${only ? "原文" : "译文"}</div>` + body;
  pop.hidden = false;
  const r = el.getBoundingClientRect(), pw = pop.offsetWidth, ph = pop.offsetHeight, vw = innerWidth, vh = innerHeight;
  let x, y;   // beside the passage if there is room (so it is not covered), else under or over it
  if (r.right + 10 + pw <= vw) { x = r.right + 10; y = r.top; }
  else if (r.left - 10 - pw >= 0) { x = r.left - 10 - pw; y = r.top; }
  else { x = Math.min(vw - pw - 8, Math.max(8, r.left)); y = r.bottom + 8 + ph <= vh ? r.bottom + 8 : r.top - 8 - ph; }
  pop.style.left = `${x}px`; pop.style.top = `${Math.min(vh - ph - 8, Math.max(8, y))}px`;
}
function hidePop() { const p = $("#pop"); if (p) p.hidden = true; }
// reading the translation under a spread: a way back up to the pages, and on to the next ones
function syncTop() { $("#totop").hidden = !(spreadOn() && $("#reader").scrollTop > $("#left").offsetHeight * 0.5); }
$("#reader").addEventListener("scroll", () => {
  syncTop(); hidePop();
  const b = $("#bubble");
  // Ignore scroll-chaining jitter while scrolling inside #bubble (especially Safari 14-15 without overscroll-behavior)
  if (b && !b._touching && Date.now() - (b._scrolledAt || 0) > 650
      && Math.abs($("#reader").scrollTop - (b._rdTop || 0)) > 24) closeBubble();
}, { passive: true });
$("#stage").addEventListener("scroll", () => {
  const b = $("#bubble"), st = $("#stage");
  if (b && (Math.abs(st.scrollTop - (b._stTop || 0)) > 8 || Math.abs(st.scrollLeft - (b._stLeft || 0)) > 8)) closeBubble();
}, { passive: true });
$("#totop").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.go) $(b.dataset.go === "prev" ? "#prev" : "#next").click();
  else $("#reader").scrollTo({ top: 0, behavior: "smooth" });
};

// ---------------------------------------------------------------- phones: bottom sheet + tap mode
function sheetLevels() {
  const h = $("#reader").clientHeight, r = $("#right");
  const peek = $("#grab").offsetHeight + parseFloat(getComputedStyle(r).paddingBottom || 0);
  return [Math.round(peek), Math.round(h * 0.5), Math.round(h * 0.92)];
}
function setSheet(n, remember = true) {
  SHEET.lvl = n;
  if (remember) store.set("sheet", n);
  if (!sheetOn() || $("#reader").hidden) return;
  const L = sheetLevels();
  $("#reader").style.setProperty("--peek", L[0] + "px");
  $("#right").style.height = L[n] + "px";
}
let tapHintTimer = 0, sheetActTimer = 0;
function applyLayout() {
  const on = sheetOn();
  const prev = document.documentElement.classList.contains("sheet-ui");
  document.documentElement.classList.toggle("sheet-ui", on);
  closeBubble();
  if (on) { $("#left").style.flex = ""; $("#right").style.flex = ""; setSheet(SHEET.lvl, false); }
  else { $("#right").style.height = ""; $("#reader").style.removeProperty("--peek"); }
  if (on !== prev && S.mag && !$("#reader").hidden && S.spread === "all") render();
  else fitPages();
  if (!on && prev && S.mag && !$("#reader").hidden) {
    if (!fixedFit() && S.thumbsMag !== S.mag.id) { buildThumbs(); syncCurThumbs(visiblePages()); }
    centerThumb();
  }
  if (S.mag && document.activeElement?.id !== "magsel") fillMagSelect();  // short issue labels on phones
}
mqOn(SHEET.mq, applyLayout);
new ResizeObserver(() => { if (sheetOn()) setSheet(SHEET.lvl, false); }).observe($("#reader"));
applyLayout();
// drag the handle to resize (snaps to the nearest height); a tap cycles 0 -> 1 -> 2 -> 0
{
  const grab = $("#grab"), right = $("#right");
  let y0 = null, h0 = 0, moved = false, L = null, pid = null;
  grab.addEventListener("pointerdown", e => {
    if (e.target.closest("button") || !sheetOn() || e.button > 0 || pid !== null) return;
    closeBubble();
    pid = e.pointerId; y0 = e.clientY; h0 = right.offsetHeight; moved = false; L = sheetLevels();
    grab.setPointerCapture(e.pointerId); right.classList.add("dragging");
  });
  grab.addEventListener("pointermove", e => {
    if (y0 === null || e.pointerId !== pid) return;
    const dy = y0 - e.clientY; if (Math.abs(dy) > 5) moved = true;
    right.style.height = Math.max(L[0], Math.min(L[2], h0 + dy)) + "px";
  });
  const end = e => {
    if (y0 === null || e.pointerId !== pid) return;
    y0 = null; pid = null; right.classList.remove("dragging");
    if (!moved) return setSheet((SHEET.lvl + 1) % 3);
    const h = right.offsetHeight;
    setSheet(L.reduce((b, v, i) => Math.abs(v - h) < Math.abs(L[b] - h) ? i : b, 0));
  };
  grab.addEventListener("pointerup", end); grab.addEventListener("pointercancel", end);
  grab.addEventListener("keydown", e => { if (e.target === grab && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); setSheet((SHEET.lvl + 1) % 3); } });
  // ‹ › follow the binding direction like the arrow keys: right-bound magazines read right to left
  $("#sh-prev").onclick = () => go(S.rtl ? 1 : -1, "button");
  $("#sh-next").onclick = () => go(S.rtl ? -1 : 1, "button");
}
// the strip shows the page's headline (or the first real passage) so the page has a name at a glance
function peekTitle(d) {
  const ok = d.blocks.filter(readable);
  const b = ["title", "heading", "lead"].map(t => ok.find(x => x.type === t)).find(Boolean) || ok[0];
  return b ? b.zh.replace(/\s+/g, " ").trim() : "这一页没有文字";
}
function pulseBoxes() {
  const pgs = $("#pages");
  if (!pgs) return;
  pgs.classList.remove("tap-hint");
  void pgs.offsetWidth;
  pgs.classList.add("tap-hint");
  clearTimeout(tapHintTimer);
  tapHintTimer = setTimeout(() => pgs.classList.remove("tap-hint"), 950);
}
function tapBox(n, id, el) {
  if (S.selecting) return;
  clearTimeout(sheetActTimer);
  if (sheetOn()) {
    if (S.tap === "bubble") return showBubble(n, id, el);
    const raise = SHEET.lvl === 0;
    if (raise) setSheet(1);
    activate(n, id, false, true);
    sheetActTimer = setTimeout(() => {
      if (sheetOn() && S.tap !== "bubble" && !$("#bubble") && (typeof visiblePages !== "function" || visiblePages().includes(n)))
        activate(n, id, true, true);
    }, raise ? 300 : 0);  // after the sheet has grown
    return;
  }
  // Wide layout (desktop / iPad landscape / large iPad portrait): open #bubble when 「点读」 is on
  // (on touch/hybrid tablets where the button is available) or on a touch tap on a spread (where
  // translation sits below the fold with no hover preview).
  if ((S.tap === "bubble" && tapUiOn()) || (isTouchTap() && spreadOn())) return showBubble(n, id, el);
  closeBubble();
  activate(n, id, true, true);
  if (spreadOn()) toText(n, id);
}
function positionBubble(bub, el, keepX = false) {
  const left = $("#left");
  if (!bub || !el || !left || !el.isConnected) return;
  const r = el.getBoundingClientRect(), L = left.getBoundingClientRect(), rdR = $("#reader").getBoundingClientRect();
  const vv = window.visualViewport;
  const z = !!(vv && vv.scale > 1.01);
  // Visible viewport bounds in layout-viewport (getBoundingClientRect) coordinates
  const visL = Math.max(L.left, z ? vv.offsetLeft : L.left);
  const visR = Math.min(L.right, z ? vv.offsetLeft + vv.width : L.right);
  const visT = Math.max(rdR.top, z ? vv.offsetTop : rdR.top);
  const visB = Math.min(rdR.bottom, z ? vv.offsetTop + vv.height : rdR.bottom);

  const pad = z ? Math.max(4, Math.round(8 / vv.scale)) : 8;
  const minX = Math.max(pad, visL - L.left + pad);
  const maxX = Math.min(L.width - pad, visR - L.left - pad);
  const hasVisX = maxX - minX >= (z ? Math.max(40, Math.round(100 / vv.scale)) : 100);
  const availW = hasVisX ? maxX - minX : Math.max(120, L.width - pad * 2);
  const minTop = Math.max(pad, visT - L.top + pad);
  const bottomCover = sheetOn()
    ? Math.max(SHEET.lvl === 0 ? sheetLevels()[0] : ($("#right")?.offsetHeight || 0),
               parseFloat($("#reader").style.getPropertyValue("--peek")) || 64)
    : ($("#pager")?.offsetHeight || 0) + ($("#thumbs")?.offsetHeight || 0);
  const room = Math.max(minTop + 100, Math.min(L.height - bottomCover, visB - L.top));
  const availH = Math.max(100, room - minTop - pad);
  const wide = L.width > 540 || z;
  const fracCap = Math.round(((visB - visT) || L.height) * (wide ? 0.55 : 0.45));
  bub.style.maxHeight = Math.max(100, Math.min(fracCap, availH)) + "px";

  if (keepX) {
    const bh = bub.offsetHeight;
    bub.style.top = Math.max(minTop, Math.min(parseFloat(bub.style.top) || minTop, room - bh - pad)) + "px";
    return;
  }
  if (wide) {
    const bw = Math.min(440, availW);
    const xLo = hasVisX ? minX : pad;
    const xHi = hasVisX ? Math.max(minX, maxX - bw) : Math.max(pad, L.width - bw - pad);
    bub.classList.add("wide");
    bub.style.width = bw + "px";
    const bh = bub.offsetHeight;
    const below = r.bottom - L.top + 8, above = r.top - L.top - bh - 8;
    const cx = Math.min(xHi, Math.max(xLo, (r.left + r.right) / 2 - L.left - bw / 2));
    const clampY = y => Math.min(Math.max(minTop, room - bh - pad), Math.max(minTop, y));
    if (below + bh <= room - 6 && below >= minTop) {
      bub.style.left = cx + "px"; bub.style.top = below + "px";
    } else if (above >= minTop && above + bh <= room - 6) {
      bub.style.left = cx + "px"; bub.style.top = above + "px";
    } else if (r.right - L.left + 10 >= xLo && r.right - L.left + 10 + bw <= xHi + bw) {
      bub.style.left = (r.right - L.left + 10) + "px"; bub.style.top = clampY(r.top - L.top) + "px";
    } else if (r.left - L.left - 10 - bw >= xLo && r.left - L.left - 10 <= xHi + bw) {
      bub.style.left = (r.left - L.left - 10 - bw) + "px"; bub.style.top = clampY(r.top - L.top) + "px";
    } else {
      bub.style.left = cx + "px"; bub.style.top = clampY(below) + "px";
    }
  } else {
    bub.classList.remove("wide");
    bub.style.width = ""; bub.style.left = "";
    const bh = bub.offsetHeight;
    const below = r.bottom - L.top + 8, above = r.top - L.top - bh - 8;
    const clampY = y => Math.min(Math.max(minTop, room - bh - pad), Math.max(minTop, y));
    if (below + bh <= room - 6 && below >= minTop) bub.style.top = below + "px";
    else if (above >= minTop && above + bh <= room - 6) bub.style.top = above + "px";
    else bub.style.top = clampY(below) + "px";
  }
}
function showBubble(n, id, el) {
  closeBubble();
  hidePop();
  const bs = boxMates(S.data[n]?.blocks, id).filter(b => !trivial(b));    // every paragraph of the box tapped
  if (!bs.length) return;
  if (sheetOn() && SHEET.lvl > 0) setSheet(0);
  // On side-by-side layout (iPad landscape single page), keep the right translation column synced too
  activate(n, id, !sheetOn() && !spreadOn(), true);
  const left = $("#left"), bub = document.createElement("div");
  const hasZh = bs.some(b => b.zh), hasJa = bs.some(showJa), notes = bs.map(b => b.note).filter(showNote);
  const jaOnly = S.mode === "ja" && hasJa, bi = S.mode === "bi" && hasJa;
  const canToggle = jaOnly ? hasZh : hasJa;
  const toggleLabel = open => jaOnly ? (open ? "点一下收起译文" : "点一下看译文") : (open ? "点一下收起原文" : "点一下看原文");
  bub.id = "bubble";
  bub._anchor = el;
  bub._rdTop = $("#reader").scrollTop;
  bub._stTop = $("#stage").scrollTop;
  bub._stLeft = $("#stage").scrollLeft;
  bub._touching = false;
  bub._scrolledAt = 0;
  bub._touchTimer = 0;
  if (jaOnly) bub.classList.add("mode-ja");
  bub.innerHTML = `<div class="bt"><span>P.${n + 1}</span><span class="grow"></span>`
    + (spreadOn() ? `<button type="button" class="bt-go">↓ ${S.mode === "ja" ? "原文" : "译文"}</button>` : "")
    + `<button type="button" class="x" aria-label="关闭">✕</button></div>`
    + (jaOnly
      ? `<div class="ja" lang="ja"></div>${hasZh ? `<div class="zh" hidden></div><div class="more">${toggleLabel(false)}</div>` : ""}`
      : `<div class="zh"></div>${hasJa ? `<div class="ja" lang="ja"${bi ? "" : " hidden"}></div><div class="more">${toggleLabel(bi)}</div>` : ""}`)
    + `${notes.length ? `<div class="note"></div>` : ""}`;
  if (hasZh) bub.querySelector(".zh").innerHTML = bs.filter(b => b.zh).map(b => txt(b.zh)).join("<br><br>");
  if (hasJa) bub.querySelector(".ja").innerHTML = (jaOnly ? bs.map(b => b.ja || b.zh) : bs.filter(showJa).map(b => b.ja)).filter(Boolean).map(txt).join("<br><br>");
  if (notes.length) bub.querySelector(".note").innerHTML = notes.map(txt).join("<br>");
  left.appendChild(bub);
  positionBubble(bub, el);

  // Stop Safari 14-15 (no overscroll-behavior) scroll-chaining into #reader while keeping taps clickable
  let startY = 0, lastY = 0, dragged = false;
  const markBubScroll = () => { dragged = true; clearTimeout(bub._touchTimer); bub._touching = true; bub._scrolledAt = Date.now(); };
  const releaseBubTouch = () => {
    if (!dragged) return;
    dragged = false;
    clearTimeout(bub._touchTimer);
    bub._touchTimer = setTimeout(() => { bub._touching = false; bub._rdTop = $("#reader").scrollTop; }, 600);
  };
  bub.addEventListener("touchstart", e => {
    dragged = false;
    if (e.touches.length === 1) startY = lastY = e.touches[0].clientY;
  }, { passive: true });
  bub.addEventListener("touchmove", e => {
    if (e.touches.length !== 1) return;
    const y = e.touches[0].clientY, dy = y - lastY;
    lastY = y;
    // Wait until a real vertical drag (>6px) so plain taps stay clickable and never block #reader scroll-to-close
    if (Math.abs(y - startY) <= 6) return;
    markBubScroll();
    const canScroll = bub.scrollHeight > bub.clientHeight + 1;
    const atTop = bub.scrollTop <= 0 && dy > 0;
    const atBot = bub.scrollTop + bub.clientHeight >= bub.scrollHeight - 1 && dy < 0;
    if (!pinched() && (!canScroll || atTop || atBot) && e.cancelable) e.preventDefault();
  }, { passive: false });
  bub.addEventListener("scroll", () => { bub._scrolledAt = Date.now(); bub._rdTop = $("#reader").scrollTop; }, { passive: true });
  bub.addEventListener("touchend", releaseBubTouch, { passive: true });
  bub.addEventListener("touchcancel", releaseBubTouch, { passive: true });
  bub.querySelector(".x").onclick = e => { e.stopPropagation(); closeBubble(); };
  const goBtn = bub.querySelector(".bt-go");
  if (goBtn) goBtn.onclick = e => { e.stopPropagation(); closeBubble(); activate(n, id, false, true); toText(n, id); };
  bub.onclick = e => {
    e.stopPropagation();
    if (!canToggle || e.target.closest(".bt") || !getSelection().isCollapsed) return;
    const extra = bub.querySelector(jaOnly ? ".zh" : ".ja");
    extra.hidden = !extra.hidden;
    bub.querySelector(".more").textContent = toggleLabel(!extra.hidden);
    positionBubble(bub, el, true);
  };
}
function closeBubble() { clearTimeout(sheetActTimer); const b = $("#bubble"); if (b) { clearTimeout(b._touchTimer); b.remove(); activate(0, null); } }
function nearestBox(pg, x, y, maxDist, clip) {
  let best = null, bestD = maxDist;
  for (const bx of pg.querySelectorAll(".bx")) {
    const r = bx.getBoundingClientRect();
    const l = clip ? Math.max(r.left, clip.left) : r.left;
    const t = clip ? Math.max(r.top, clip.top) : r.top;
    const ri = clip ? Math.min(r.right, clip.right) : r.right;
    const bo = clip ? Math.min(r.bottom, clip.bottom) : r.bottom;
    if (ri <= l || bo <= t) continue;
    const dx = x < l ? l - x : x > ri ? x - ri : 0;
    const dy = y < t ? t - y : y > bo ? y - bo : 0;
    const d = Math.hypot(dx, dy);
    if (d < bestD) { bestD = d; best = bx; }
  }
  return best;
}
function tapNotice(text) {
  let t = $("#slowdown");
  if (!t) { t = document.createElement("div"); t.id = "slowdown"; t.setAttribute("role", "status"); document.body.appendChild(t); }
  t.textContent = text;
  t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => { t.hidden = true; }, 1800);
}
// Tapping the page outside any passage: on touch, fall back to a nearby small box within finger slop
// (unless a bubble is already open, where tapping blank space always closes it).
$("#stage").addEventListener("click", e => {
  if (e.target.closest(".bx")) return;
  const hadBub = !!$("#bubble");
  if (!hadBub && !S.selecting && isTouchTap()) {
    const pg = e.target.closest(".pg");
    if (pg) {
      const scale = window.visualViewport?.scale || 1;
      const stR = $("#stage").getBoundingClientRect(), pgsR = $("#pages").getBoundingClientRect();
      const clip = { left: Math.max(stR.left, pgsR.left), top: Math.max(stR.top, pgsR.top),
                     right: Math.min(stR.right, pgsR.right), bottom: Math.min(stR.bottom, pgsR.bottom) };
      const near = nearestBox(pg, e.clientX, e.clientY, 18 / scale, clip);
      if (near) { tapBox(+pg.dataset.page, near.dataset.id, near); return; }
      const sec = $(`.psec[data-page="${pg.dataset.page}"]`);
      if (((S.tap === "bubble" && tapUiOn()) || spreadOn()) && !S.data[+pg.dataset.page]
          && sec && (!sec.firstChild || sec.querySelector(".spinner"))) tapNotice("这一页译文还在加载中…");
    }
  }
  closeBubble(); hidePop();
});
$("#right").addEventListener("click", e => { if (!e.target.closest(".blk, .fs-btn")) closeBubble(); });
$("#bar").addEventListener("click", e => { if (!e.target.closest("#btn-tap, .fs-btn")) closeBubble(); });
$("#pager").addEventListener("click", e => { if (!e.target.closest(".fs-btn")) closeBubble(); });

// ---------------------------------------------------------------- feedback (readers -> admin)
// The draft survives page turns (the panel is rebuilt on every render), so a stray swipe loses nothing.
const FB = { draft: "" };
function feedbackForm() {
  if (!ME.auth) return "";  // local no-account mode: nobody to send it to
  return `<div class="fb"><button type="button" class="fb-open">${FB.draft ? "继续写没发出去的反馈" : "这一页的翻译有问题？告诉我"}</button></div>`;
}
function bindFeedback() {
  const box = $("#panel .fb"); if (!box) return;
  box.querySelector(".fb-open").onclick = () => {
    const vis = visiblePages();
    const which = vis.length > 1  // spread: ask which page
      ? `<select id="fb-page" aria-label="哪一页">${vis.map(n => `<option value="${n}">第 ${n + 1} 页</option>`).join("")}</select>`
      : `第 ${vis[0] + 1} 页`;
    box.innerHTML = `<label for="fb-text">${which}：哪里不对，或者有什么建议？</label>
      <textarea id="fb-text" maxlength="1000" placeholder="比如：第二段的店名翻错了"></textarea>
      <div class="fb-row"><span class="fb-msg" role="status"></span><span class="grow"></span>
        <button type="button" class="fb-cancel">取消</button><button type="button" class="fb-send primary">发送</button></div>`;
    const ta = box.querySelector("textarea"), msg = box.querySelector(".fb-msg"), send = box.querySelector(".fb-send");
    ta.value = FB.draft; ta.oninput = () => { FB.draft = ta.value; };
    ta.focus();
    box.querySelector(".fb-cancel").onclick = () => { FB.draft = ""; box.outerHTML = feedbackForm(); bindFeedback(); };
    send.onclick = async () => {
      const text = ta.value.trim();
      if (!text) { msg.textContent = "写点什么再发送"; msg.classList.add("err"); return ta.focus(); }
      const page = vis.length > 1 ? +$("#fb-page").value : vis[0];
      send.disabled = true; send.textContent = "发送中…";
      try {
        await uapi("/api/feedback", "POST", { mag_id: S.mag.id, page, text });
        FB.draft = ""; box.innerHTML = `<span>收到了，谢谢！</span>`;
      } catch (err) { msg.textContent = err.message; msg.classList.add("err"); send.disabled = false; send.textContent = "发送"; }
    };
  };
}
async function openFeedback() {
  const t = $("#fb-table");
  t.textContent = "加载中…"; openDlg($("#fbdlg"));
  let list;
  try { list = (await uapi("/api/feedback")).feedback; } catch (e) { t.textContent = e.message; return; }
  t.textContent = "";
  if (!list.length) { t.innerHTML = `<div class="empty">还没有反馈。</div>`; return; }
  for (const f of list) {  // reader text: textContent only, never innerHTML
    const row = document.createElement("div"); row.className = "fbr";
    const h = document.createElement("div"); h.className = "fbh";
    const a = document.createElement("a");
    a.href = `#/m/${encodeURIComponent(f.mag_id)}/${f.page + 1}`;
    a.textContent = `${String(f.title || "").trim()} · 第 ${f.page + 1} 页`;
    a.onclick = () => closeDlg($("#fbdlg"));
    const who = document.createElement("span"); who.textContent = f.user;
    const when = document.createElement("span"); when.textContent = new Date(f.time).toLocaleString();
    h.append(a, who, when);
    const txt = document.createElement("div"); txt.className = "fbt"; txt.textContent = f.text;
    row.append(h, txt); t.appendChild(row);
  }
}

// the server's series order (lib.order: config [shelf] first -- POPEYE, FUDGE -- then the most read; the same for everyone)
const seriesRank = lib => s => { const i = (lib.order || []).indexOf(s); return i < 0 ? 1e9 : i; };

// ---------------------------------------------------------------- reader behaviour (maglens/analytics.py)
// What readers do, so the reader can be improved: batched to our own server (/api/events) every ~15 s and
// when the tab is hidden. Readers and guests only (not admins, not local mode). No third-party scripts.
const T = { q: [], sid: "", at: 0, sentFor: "", cur: null };
const tracking = () => ME.auth && !!ME.user && !isAdmin();
// A session (one sitting): kept in this tab across reloads, a new one after 30 quiet minutes. Its device and
// settings are sent once per session, not on every reload.
const QUIET_MS = 30 * 60 * 1000;
function session() {
  const ss = k => { try { return sessionStorage.getItem("maglens." + k); } catch { return null; } };
  const put = (k, v) => { try { sessionStorage.setItem("maglens." + k, v); } catch {} };
  let sid = ss("sid") || T.sid, at = +(ss("sidAt") || T.at || 0);
  const who = ME.user?.name || "";
  if (!sid || Date.now() - at > QUIET_MS || (ss("sidWho") ?? who) !== who) {
    sid = Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, "0")).join("");
    put("sidSent", "");
  }
  T.at = Date.now(); put("sid", sid); put("sidAt", String(T.at)); put("sidWho", who);
  return { sid, sent: (ss("sidSent") || (T.sentFor === sid ? sid : "")) === sid, mark: () => { put("sidSent", sid); T.sentFor = sid; } };
}
// `stay`: belongs to the sitting already under way (a long page view ending), never starts a new one
function track(e, p = {}, stay = false) {
  if (!tracking()) return;
  const at = Date.now();
  if (stay && T.sid) {  // still the same sitting: just keep its quiet-timer fresh
    T.at = at;
    try { sessionStorage.setItem("maglens.sidAt", String(at)); } catch {}
  } else {
    const s = session();
    T.sid = s.sid;
    if (!s.sent && e !== "session") { s.mark(); T.q.push({ e: "session", p: sessionInfo(), at, sid: T.sid }); }
  }
  T.q.push({ e, p, at, sid: T.sid });  // each event keeps its own session, also when sent again later
  if (T.q.length >= 40) flushEvents();
}
// one browser, for telling apart the strangers who share a public trial account (never sent for others)
function visitorId() {
  try {
    let v = localStorage.getItem("maglens.vid");
    if (!v) { v = Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, "0")).join(""); localStorage.setItem("maglens.vid", v); }
    return v;
  } catch { return T.sid; }
}
function sessionInfo() {
  const ua = navigator.userAgent;
  const browser = /MicroMessenger/i.test(ua) ? "wechat" : /xhsdiscover|XiaoHongShu/i.test(ua) ? "xhs"
    : /Edg(A|iOS)?\//.test(ua) ? "edge" : /Firefox|FxiOS/.test(ua) ? "firefox"
    : /Chrome|CriOS/.test(ua) ? "chrome" : /Safari/.test(ua) ? "safari" : "other";
  return { device: sheetOn() ? "phone" : "desktop", browser,
    app: matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,
    orient: innerHeight >= innerWidth ? "portrait" : "landscape", mode: S.mode, tap: S.tap, fs: fsIdx };
}
function flushEvents(all = false) {
  if (!T.q.length || !tracking()) return;
  const maxBatches = all ? 5 : 1;
  for (let b = 0; b < maxBatches && T.q.length; b++) {
    // one session per batch (the oldest queued); each event says how long ago it happened, so the server
    // files it at the right time, not the flush's
    const sid = T.q[0].sid, n = Math.min(60, (T.q.findIndex(x => x.sid !== sid) + 1 || T.q.length + 1) - 1);
    const events = T.q.splice(0, n), now = Date.now();
    const body = JSON.stringify({ sid, vid: visitorId(), events: events.map(x => ({ e: x.e, p: x.p, ago: now - x.at })) });
    // rate limited, server trouble or no network: put them back for the next flush (bounded)
    const again = () => { T.q.unshift(...events); T.q.splice(300); };
    // keepalive also carries it through the tab being hidden or closed (sendBeacon can't send JSON on Chromium)
    try {
      fetch("/api/events", { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: true })
        .then(r => { if (r.status === 429 || r.status >= 500) again(); }).catch(again);
    } catch { again(); break; }
  }
}
// time on a page: from when it is shown until the next page, the shelf, or the tab being hidden
// (a two-page spread counts both pages)
function dwellStart(mag, pages) { dwellEnd(); T.cur = { mag, pages, key: pages.join(","), t: Date.now() }; }
function dwellEnd() {
  if (!T.cur) return;
  const ms = Math.round(Math.max(0, Date.now() - T.cur.t) / T.cur.pages.length);  // a spread: half each
  for (const page of T.cur.pages) track("page", { mag: T.cur.mag, page, ms }, true);
  T.cur = null;
}
setInterval(() => { if (!document.hidden && navigator.onLine !== false) flushEvents(); }, 15000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    const was = T.cur; dwellEnd(); flushEvents(true);
    T.resume = was && { mag: was.mag, pages: was.pages };
  } else if (T.resume && !$("#reader").hidden && S.mag?.id === T.resume.mag) {
    dwellStart(T.resume.mag, T.resume.pages); T.resume = null;
  }
});
window.addEventListener("pagehide", () => { dwellEnd(); flushEvents(true); });

// ---------------------------------------------------------------- table of contents & text size
// 目录: each article's headline and the page it starts on (server: /toc); the current one is marked
// one fetch per issue for readers (it can't change); admins fetch each time (translation may be running)
const TOC = { id: null, list: null, req: 0 };
async function openToc() {
  const dlg = $("#tocdlg"), list = $("#toc-list"), mag = S.mag, req = ++TOC.req;
  list.textContent = "加载中…";
  if (!isDlgOpen(dlg)) openDlg(dlg);
  let toc = TOC.id === mag.id && !isAdmin() ? TOC.list : null;
  if (!toc) {
    try { toc = (await api(`/api/mag/${mag.id}/toc`)).toc; }
    catch { if (req === TOC.req && S.mag === mag) list.textContent = "目录没加载出来，过一会儿再试"; return; }
    Object.assign(TOC, { id: mag.id, list: toc });
  }
  if (req !== TOC.req || S.mag !== mag || !isDlgOpen(dlg)) return;
  if (!toc.length) { list.innerHTML = `<div class="empty">这一期没有可用的目录。</div>`; return; }
  const here = visiblePages()[0], cur = toc.reduce((c, t, i) => t.page <= here ? i : c, -1);
  list.innerHTML = toc.map((t, i) => `<a href="#/m/${encodeURIComponent(mag.id)}/${t.page + 1}" class="toc-row${i === cur ? " cur" : ""}">
    <span class="toc-t">${esc(t.title)}</span><span class="toc-p">${t.page + 1}</span></a>`).join("");
  for (const a of list.querySelectorAll("a")) a.onclick = () => { track("toc", { act: "jump" }); closeDlg(dlg); };
  list.querySelector(".cur")?.scrollIntoView({ block: "center" });
}
for (const b of document.querySelectorAll(".toc-btn")) b.onclick = e => { e.stopPropagation(); closeBubble(); track("toc", { act: "open" }); openToc(); };
// text size of the translation panel and the tap bubble: 小 / 中 / 大 / 特大, remembered in this browser
const FS = [["小", 0.9], ["中", 1], ["大", 1.15], ["特大", 1.3]];
function setFs(i) {
  i = (i + FS.length) % FS.length;
  document.documentElement.style.setProperty("--fs", FS[i][1]);
  for (const b of document.querySelectorAll(".fs-btn")) b.title = `译文字号：${FS[i][0]}（点一下换）`;
  store.set("fs", i);
  return i;
}
let fsIdx = setFs(Number.isInteger(store.get("fs", 1)) ? store.get("fs", 1) : 1);
let fsShow = 0;
for (const b of document.querySelectorAll(".fs-btn")) b.onclick = e => {
  e.stopPropagation(); fsIdx = setFs(fsIdx + 1); track("fs", { to: fsIdx });
  const bub = $("#bubble"); if (bub) positionBubble(bub, bub._anchor, true);
  const all = document.querySelectorAll(".fs-btn");  // no hover on phones: show the level for a moment
  for (const x of all) x.textContent = FS[fsIdx][0];
  clearTimeout(fsShow); fsShow = setTimeout(() => { for (const x of all) x.textContent = "Aa"; }, 1200);
};

// 解锁全部: what a guest can read now, the rest comes with an account. While an invite code that opens
// every issue can be used (/api/me "signup_all") the way to sign up is here; otherwise it says the next
// places are yet to come (a code that only gives the trial is not worth this dialog's promise: whoever has
// one signs up from the login page). Friends with an account log in from here.
function unlockSignup(open) {
  ME.signup = !!open;
  $("#unlock-open").hidden = $("#unlock-join").hidden = !ME.signup;
  $("#unlock-shut").hidden = ME.signup;
}
function openUnlock() {
  track("unlock");
  unlockSignup(ME.signup);
  openDlg($("#unlockdlg"));
  $("#unlock-close").focus();
  // it may have opened or filled up since the page loaded (an answer that is not one, e.g. 429: as it was)
  fetch("/api/me").then(r => r.ok ? r.json() : Promise.reject(r.status)).then(me => unlockSignup(me.signup_all)).catch(() => {});
}
$("#unlock-join").onclick = () => { track("unlock_join"); flushEvents(); };   // the page is about to go: send it now

// In-app browsers (小红书, WeChat, QQ, Weibo) may wipe what they store, and with it where a guest got to:
// guests are told to open the phone's own browser, until they close the tip (accounts keep their place anyway)
function inappHint() {
  const hint = $("#inapp");
  if (!hint || !ME.user?.guest || !/xhsdiscover|XiaoHongShu|MicroMessenger|QQ\/|Weibo/i.test(navigator.userAgent)
      || store.get("inapp", false)) return;
  hint.hidden = false;
  hint.querySelector("button").onclick = () => { hint.hidden = true; store.set("inapp", true); track("inapp_close"); };
}

// ---------------------------------------------------------------- end of an issue
// Turning past the last page: what to read next (one issue of every other magazine this account can
// open, in shelf order) and a line to say what they'd like to read; that goes in as feedback 「想看：…」.
let endFor = null;  // the issue the wish draft belongs to: kept while the card is closed and reopened
async function openEnd() {
  const dlg = $("#enddlg"), mag = S.mag;
  if (isDlgOpen(dlg)) return;
  $("#end-title").textContent = `读完了！${seriesName(mag)} ${issueName(mag)}`;
  $("#end-msg").textContent = "";
  if (endFor !== mag.id) { $("#end-wish").value = ""; endFor = mag.id; }
  $("#end-next").innerHTML = "";
  // local no-account mode: nobody to send a wish to (same as the page feedback)
  $("#end-wish-box").hidden = $("#end-send").hidden = !ME.auth;
  openDlg(dlg);
  track("end", { mag: mag.id });
  $("#end-close").focus();  // not the text box: on a phone that would pop the keyboard over the covers
  let lib;
  try { lib = await api("/api/library"); } catch {
    if (S.mag === mag && isDlgOpen(dlg)) $("#end-next").innerHTML = `<p class="hint">推荐没加载出来，回书架看看。</p>`;
    return;
  }
  if (S.mag !== mag || !isDlgOpen(dlg)) return;
  const rank = seriesRank(lib);
  // the newest issue of every magazine this account can open, this one's own magazine too (its next
  // issue is the obvious read), but not the issue just finished
  const seen = new Set(), next = [];
  for (const m of lib.magazines.filter(canOpen).sort(byIssue)) {  // newest first; same rule as the shelf
    if (m.id === mag.id || seen.has(m.series)) continue;
    seen.add(m.series); next.push(m);
  }
  next.sort((a, b) => rank(a.series) - rank(b.series));
  $("#end-next").innerHTML = next.length ? `<h3>接着看</h3><div class="end-list">${next.slice(0, 8).map(m => `
    <a href="#/m/${encodeURIComponent(m.id)}" data-id="${esc(m.id)}"><img loading="lazy" alt="" src="/api/mag/${m.id}/page/${m.cover || 0}.png?w=360">
      <span>${esc(seriesName(m))}</span><small>${esc(issueName(m))}</small></a>`).join("")}</div>` : "";
  for (const a of $("#end-next").querySelectorAll("a")) a.onclick = () => { track("end_next", { mag: a.dataset.id }); closeDlg(dlg); };
}
$("#end-send").onclick = async () => {
  const text = $("#end-wish").value.trim(), msg = $("#end-msg");
  if (!text) { msg.textContent = "写一句再发送"; $("#end-wish").focus(); return; }
  $("#end-send").disabled = true;
  try {
    await uapi("/api/feedback", "POST", { mag_id: S.mag.id, page: S.order[S.order.length - 1], text: "想看：" + text });
    track("wish");
    $("#end-wish").value = ""; msg.textContent = "收到了，谢谢！";
  } catch (e) { msg.textContent = e.message; }
  $("#end-send").disabled = false;
};


// ---------------------------------------------------------------- region select
function bindSelect(pg) {
  if (!canTranslate()) return;
  const ov = $(".ov", pg), n = +pg.dataset.page;
  ov.addEventListener("mousedown", e => {
    if (!S.selecting || e.button !== 0) return;
    e.preventDefault();
    const r = ov.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const start = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
    const box = document.createElement("div"); box.className = "sel"; ov.appendChild(box);
    const cleanup = () => {
      removeEventListener("mousemove", move);
      removeEventListener("mouseup", up);
      removeEventListener("blur", cancel);
    };
    const cancel = () => { cleanup(); box.remove(); };
    const move = ev => {
      if (!S.selecting || !ov.isConnected) return cancel();
      const rr = ov.getBoundingClientRect();
      if (!rr.width || !rr.height) return;
      const x = Math.min(1, Math.max(0, (ev.clientX - rr.left) / rr.width)), y = Math.min(1, Math.max(0, (ev.clientY - rr.top) / rr.height));
      const [x0, x1] = [start[0], x].sort((a, b) => a - b), [y0, y1] = [start[1], y].sort((a, b) => a - b);
      Object.assign(box.style, { left: x0 * 100 + "%", top: y0 * 100 + "%", width: (x1 - x0) * 100 + "%", height: (y1 - y0) * 100 + "%" });
      box.dataset.bbox = JSON.stringify([x0, y0, x1, y1]);
    };
    const up = async () => {
      cleanup();
      const bbox = S.selecting && ov.isConnected && box.dataset.bbox && JSON.parse(box.dataset.bbox);
      if (!bbox || (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) < 0.002) { box.remove(); return; }
      $("#status").textContent = "正在识别框选区域…";
      try {
        const res = await api(`/api/mag/${S.mag.id}/page/${n}/region`, { method: "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ bbox }) });
        $("#status").textContent = `框选区域新增 ${res.added} 段`;
        delete S.resp?.[n];
        setSelecting(false); loadPage(n);
      } catch (err) { $("#status").textContent = "框选识别失败：" + err.message; }
      box.remove();
    };
    addEventListener("mousemove", move);
    addEventListener("mouseup", up);
    addEventListener("blur", cancel);
  });
}

// ---------------------------------------------------------------- thumbs
let thumbObs = null;
function buildThumbs() {
  thumbObs?.disconnect(); thumbObs = null;
  const box = $("#thumbs");
  if (!S.mag || fixedFit()) { box.innerHTML = ""; S.thumbsMag = null; return; }
  const st = S.mag.statuses || {}, tw = Math.max(32, Math.round(64 * (S.mag.aspect || 0.75)));
  // Use data-src + IntersectionObserver so Safari < 15.4 (which ignores loading="lazy") never floods all 240 thumbs into 429s
  box.innerHTML = S.order.map(i =>
    `<img width="${tw}" height="64" data-page="${i}" class="${st[i] === "done" ? "done" : ""}" data-src="/api/mag/${S.mag.id}/page/${i}.png?w=360" title="P.${i + 1}">`).join("");
  S.thumbsMag = S.mag.id;
  box.onclick = e => { const p = e.target.dataset?.page; if (p && S.mag) location.hash = `#/m/${S.mag.id}/${+p + 1}`; };
  if (typeof IntersectionObserver !== "undefined") {
    thumbObs = new IntersectionObserver(entries => {
      for (const en of entries) {
        if (!en.isIntersecting) continue;
        const img = en.target;
        if (img.dataset.src) { img.src = img.dataset.src; delete img.dataset.src; }
        thumbObs.unobserve(img);
      }
    }, { root: box, rootMargin: "0px 450px" });
    for (const img of box.querySelectorAll("img[data-src]")) thumbObs.observe(img);
  } else {
    for (const img of box.querySelectorAll("img[data-src]")) { img.src = img.dataset.src; delete img.dataset.src; }
  }
}
const markThumb = n => $(`#thumbs img[data-page="${n}"]`)?.classList.add("done");

// ---------------------------------------------------------------- toolbar
function syncToolButtons() {
  document.querySelectorAll("#mode button").forEach(b => b.classList.toggle("on", b.dataset.mode === S.mode));
  $("#panel").className = "mode-" + S.mode + (S.boxes ? "" : " hidemeta");
  $("#btn-spread").classList.toggle("on", S.spread !== "off");
  $("#btn-spread").textContent = { auto: "跨页·自动", all: "跨页·全部", off: "跨页·关" }[S.spread];
  $("#btn-dir").textContent = S.rtl ? "日式 ⇐" : "中式 ⇒";
  $("#btn-boxes").classList.toggle("on", S.boxes);
  $("#btn-select").classList.toggle("on", S.selecting);
  $("#btn-tap").classList.toggle("on", S.tap === "bubble");
}
function setSelecting(v) { S.selecting = v; $("#pages").classList.toggle("selecting", v); syncToolButtons(); }
$("#mode").onclick = e => { if (e.target.dataset.mode) { S.mode = e.target.dataset.mode; store.set("mode", S.mode); closeBubble(); syncToolButtons(); track("mode", { to: S.mode }); } };
$("#btn-spread").onclick = () => {      // 自动 -> 全部 -> 关 -> 自动
  S.spread = { auto: "all", all: "off", off: "auto" }[S.spread]; store.set("spreads", S.spread); render();
};
$("#btn-dir").onclick = () => { S.rtl = !S.rtl; store.set("rtl", S.rtl); render(); };
$("#btn-boxes").onclick = () => { S.boxes = !S.boxes; render(); };
$("#btn-select").onclick = () => setSelecting(!S.selecting);
$("#btn-tap").onclick = () => {
  S.tap = S.tap === "bubble" ? "sheet" : "bubble"; store.set("tap", S.tap); closeBubble();
  if (S.tap === "bubble") {
    if (sheetOn() && SHEET.lvl > 0) setSheet(0);
    pulseBoxes();
  }
  syncToolButtons(); track("tap", { to: S.tap });
};
$("#btn-retry").onclick = () => { if (S.mag) visiblePages().forEach(retryPage); };
// per-page retry buttons in the panel (no inline onclick: the CSP forbids inline handlers)
$("#panel").addEventListener("click", e => { const b = e.target.closest(".retry-page"); if (b && S.mag) retryPage(+b.dataset.page); });
async function retryPage(n) { delete S.resp?.[n]; delete S.data?.[n]; await api(`/api/mag/${S.mag.id}/page/${n}/retranslate`, { method: "POST" }); loadPage(n); }
$("#prev").onclick = () => { if (S.mag) go(S.rtl ? 1 : -1, "button"); };
$("#next").onclick = () => { if (S.mag) go(S.rtl ? -1 : 1, "button"); };
$("#pageinput").onchange = e => {
  if (!S.mag) return;
  const v = parseInt(e.target.value, 10);
  if (!Number.isFinite(v)) { e.target.value = visiblePages()[0] + 1; return; }
  location.hash = `#/m/${S.mag.id}/${clampPage(v - 1) + 1}`;
};
document.addEventListener("keydown", e => {
  const fb = document.querySelector("dialog.dlg-fb[open]");
  if (fb) {
    if (e.key === "Escape" && !e.isComposing) { e.preventDefault(); e.stopImmediatePropagation(); closeDlg(fb); return; }
    if (e.key === "Tab") {
      const f = [...fb.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]):not([hidden]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])')]
        .filter(x => x.offsetParent !== null);
      if (f.length) {
        const i = f.indexOf(document.activeElement);
        if (e.shiftKey ? i <= 0 : i < 0 || i === f.length - 1) { e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0].focus(); }
      }
      return;
    }
  }
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  if ($("#reader").hidden || !S.mag || e.target.closest?.("input, textarea, select, [contenteditable]") || document.querySelector("dialog[open]")) return;
  if (e.key === "ArrowLeft") go(S.rtl ? 1 : -1, "key");
  else if (e.key === "ArrowRight") go(S.rtl ? -1 : 1, "key");
  else if (e.key === "s") $("#btn-spread").click();
  else if (e.key === "b" && isAdmin()) $("#btn-boxes").click();
  else if (e.key === "r" && canTranslate()) $("#btn-select").click();
  else if (e.key === "Escape") { closeBubble(); hidePop(); setSelecting(false); }
  else if (e.key === "+" || e.key === "=") setZoom(zoomNow() * 1.25);
  else if (e.key === "-" || e.key === "_") setZoom(zoomNow() / 1.25);
  else if (e.key === "0") setZoom(1);
  else if (["1", "2", "3", "4"].includes(e.key)) { if (!spreadOn()) setFit(["page", "width", "height", "fill"][+e.key - 1]); }  // (no fit to choose for a spread)
});
// resizable divider
$("#divider").onmousedown = e => {
  if (e.button !== 0) return;
  e.preventDefault();
  closeBubble();
  const move = ev => {
    const maxW = Math.max(0.3, Math.min(0.8, (innerWidth - 285) / innerWidth));
    const w = Math.min(maxW, Math.max(0.3, ev.clientX / innerWidth));
    $("#left").style.flex = `0 0 ${w * 100}%`; $("#right").style.flex = "1 1 0";
  };
  const up = () => { removeEventListener("mousemove", move); removeEventListener("mouseup", up); removeEventListener("blur", up); };
  addEventListener("mousemove", move); addEventListener("mouseup", up); addEventListener("blur", up);
};

// ---------------------------------------------------------------- glossary
let gloss = [];
const GLOSS_LIMIT = 200;
$("#btn-gloss").onclick = async () => {
  const r = await api(`/api/glossary/${encodeURIComponent(S.mag.series)}`);
  gloss = r.terms; $("#gloss-series").textContent = S.mag.series; $("#gloss-filter").value = "";
  drawGloss(); openDlg($("#gloss"));
};
function drawGloss() {
  const f = $("#gloss-filter").value.trim().toLowerCase();
  const hits = [];
  for (let i = 0; i < gloss.length; i++) {
    const t = gloss[i];
    if (!f || (t.ja || "").toLowerCase().includes(f) || (t.zh || "").toLowerCase().includes(f)) hits.push([t, i]);
  }
  const shown = hits.slice(0, GLOSS_LIMIT);
  const rows = shown.map(([t, i]) => `
    <div class="gr ${t.locked ? "locked" : ""}" data-i="${i}">
      <input value="${esc(t.ja)}" data-k="ja" placeholder="日文"><input value="${esc(t.zh)}" data-k="zh" placeholder="中文">
      <select data-k="kind">${["brand", "shop", "place", "person", "column", "product", "other"].map(k => `<option ${k === t.kind ? "selected" : ""}>${k}</option>`).join("")}</select>
      <button type="button" data-del="${i}">×</button>
    </div>`).join("");
  const more = hits.length > GLOSS_LIMIT ? `<div class="empty">仅显示前 ${GLOSS_LIMIT} / ${hits.length} 条，输入关键词筛选</div>` : "";
  $("#gloss-table").innerHTML = rows ? rows + more : `<div class="empty">${gloss.length ? "没有匹配的术语。" : "还没有术语。翻译几页后会自动出现。"}</div>`;
}
$("#gloss-filter").oninput = drawGloss;
$("#gloss-table").oninput = e => { const row = e.target.closest(".gr"); const t = gloss[row.dataset.i]; t[e.target.dataset.k] = e.target.value; t.locked = 1; };
$("#gloss-table").onclick = e => { if (e.target.dataset.del) { gloss.splice(+e.target.dataset.del, 1); drawGloss(); } };
$("#gloss-add").onclick = () => { gloss.unshift({ ja: "", zh: "", kind: "other", locked: 1 }); $("#gloss-filter").value = ""; drawGloss(); $("#gloss-table input").focus(); };
$("#gloss-save").onclick = async () => {
  await api(`/api/glossary/${encodeURIComponent(S.mag.series)}`, { method: "PUT",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ terms: gloss }) });
  closeDlg($("#gloss")); $("#status").textContent = "术语表已保存（之后翻译的页面生效；已翻的页可点「重译」）";
};

// ---------------------------------------------------------------- my account (anyone logged in with one)
// like api(), but surfaces the server's error message (e.g. "当前密码不对") instead of just the status
async function uapi(p, method = "GET", body, headers = {}) {
  const r = await fetch(p, { method, headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...headers },
    body: body ? JSON.stringify(body) : undefined });
  const j = await r.json().catch(() => ({}));
  // logged out (not a wrong old password, which is a 401 too)
  if (r.status === 401 && j.detail === "login required") { location.href = "/"; throw new Error("login required"); }
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : `出错了（${r.status}）`);
  return j;
}
// 我的账号: change your own password (knowing the old one), log out. Not on an account that is handed around
// (the public trial: anyone on it could lock the others out; the server refuses it too).
const handedAround = u => !!(u && u.shared);   // the server's handed_around: a password posted publicly
function openMe() {
  const u = ME.user, shared = handedAround(u);
  $("#me-who").textContent = `${u.name} · ${u.role === "admin" ? "管理员" : u.trial ? "试读：每种杂志最新几期" : u.mags ? "限定的几期" : "全部杂志"}`;
  $("#me-pw").hidden = shared; $("#me-shared").hidden = !shared;
  $("#me-name").value = u.name; $("#me-old").value = $("#me-new").value = "";
  meMsg("");
  openDlg($("#medlg"));
}
function meMsg(text, err = false) { const m = $("#me-msg"); m.textContent = text; m.classList.toggle("err", err); }
$("#me-save").onclick = async () => {
  const old = $("#me-old").value, neu = $("#me-new").value, btn = $("#me-save");
  if (!old || !neu) { meMsg("两个都要填", true); (old ? $("#me-new") : $("#me-old")).focus(); return; }
  btn.disabled = true;
  try {
    await uapi("/api/me/password", "POST", { old, new: neu }, { "X-MagLens": "password" });
    $("#me-old").value = $("#me-new").value = "";
    meMsg("改好了。别的设备上要用新密码重新登录。");
  } catch (e) { meMsg(e.message, true); }
  btn.disabled = false;
};
// Enter in a password field saves (the form is method="dialog": Enter would just close it)
for (const id of ["#me-old", "#me-new"])
  $(id).onkeydown = e => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); $("#me-save").click(); } };
$("#me-logout").onclick = async () => {
  await fetch("/api/logout", { method: "POST" });
  location.href = "/login.html";
};

// ---------------------------------------------------------------- progress + magazine switcher
const P = { last: null, timer: 0, started: false };
function scheduleProgress(ms) {
  clearTimeout(P.timer);
  P.timer = setTimeout(() => { P.timer = 0; if (!document.hidden) pollProgress(); }, ms);
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && isAdmin()) scheduleProgress(500);
});
const cardLine = m => `${seriesName(m)} · ` + (isAdmin()
  ? (!m.available ? `已翻译 ${m.done}/${m.pages}` : `${m.pages} 页`) + (m.cost ? ` · $${m.cost.toFixed(2)}` : "")
  : (m.available ? `${m.pages} 页` : "即将上线"));
const pct = (a, b) => b ? (100 * a / b) : 0;
// newest issue first: 'popeye2026.11' / 'POPEYE 2026.08' / '2026年 06月号'; undated (Special) last. Keep in step with library.py.
const issueKey = t => { const m = t.match(/(20\d\d)(?:年\s*|[-._/\s])?(0?[1-9]|1[0-2])(?!\d)/); return m ? +m[1] * 100 + +m[2] : 0; };
// undated issues numbered like "BRUTUS No.1061": newest number first; specials with neither go last (no lookbehind: Safari < 16.4)
const issueNo = t => { const m = t.match(/(?:^|[^A-Za-z])No\.?\s*(\d+)/i); return m ? +m[1] : 0; };
const byIssue = (a, b) => issueKey(b.title) - issueKey(a.title) || issueNo(b.title) - issueNo(a.title)
  || a.title.localeCompare(b.title);
// "popeye2026.11" / "POPEYE 2026.08 " / "2026年 06月号" -> "2026年11月号"; undated -> what follows the series name
const seriesName = m => (/^\d/.test(m.series || "") ? m.series : (m.series || "").toUpperCase()) || "杂志";  // "2nd" stays lowercase
function issueName(m) {
  const k = issueKey(m.title);
  if (k) return `${Math.floor(k / 100)}年${k % 100}月号`;
  const s = (m.series || "").toLowerCase(), t = m.title.trim();
  return (s && t.toLowerCase().startsWith(s) ? t.slice(s.length).trim() : "") || t;
}
function fmtDur(s) {
  if (s == null) return "";
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? `${h} 小时 ${m} 分` : `${m} 分钟`;
}
// phones show only the issue ("11月号"); the full "POPEYE 2026年11月号" stays in title / aria-label
const shortIssue = m => { const k = issueKey(m.title); return k ? `${k % 100}月号` : issueName(m); };
function fillMagSelect() {
  const sel = $("#magsel"), name = $("#magname"), mags = P.last?.magazines;
  if (!S.mag) return;
  // until /api/progress has answered we don't know whether this is a dropdown or plain text: show neither
  // (if it failed, fall back to the open issue alone)
  if (!mags && !P.failed) { sel.hidden = name.hidden = true; return; }
  let list = mags ? [...mags].sort(byIssue) : [{ id: S.mag.id, title: S.mag.title, done: 0, pages: S.mag.pages, available: true }];
  if (!isAdmin()) list = list.filter(m => m.available || m.id === S.mag.id);
  const withSeries = m => ({ ...m, series: m.series || S.mag.series });
  const short = sheetOn();
  // phones list only this series (other magazines are on the shelf), so "11月号" doesn't clash with another
  // magazine's November issue and fall back to a full name too wide for the bar
  const ser = m => (withSeries(m).series || "").toLowerCase();
  if (short) list = list.filter(m => ser(m) === ser(S.mag) || m.id === S.mag.id);
  // short labels must stay unique: 2025年11月号 vs 2026年11月号 keep the year, two series in the same month the series
  const shorts = list.map(m => shortIssue(withSeries(m))), names = list.map(m => issueName(withSeries(m)));
  const clash = (arr, v) => arr.indexOf(v) !== arr.lastIndexOf(v);
  const label = m => {
    const mm = withSeries(m), full = `${seriesName(mm)} ${issueName(mm)}`, s = shortIssue(mm);
    const text = !short ? full : !clash(shorts, s) ? s : !clash(names, issueName(mm)) ? issueName(mm) : full;
    return { full, text: text + (isAdmin() && m.available === false ? `（${m.done}/${m.pages}）` : "") };
  };
  // only one issue to choose from (e.g. the public trial account): plain text instead of a dropdown
  const single = list.length < 2;
  sel.hidden = single; name.hidden = !single;
  if (single) {
    const l = label(list[0] || S.mag);
    name.textContent = l.text; name.title = l.full;
    sel.innerHTML = "";
    return;
  }
  sel.innerHTML = list.map(m => {
    const l = label(m);
    return `<option value="${m.id}" title="${esc(l.full)}" aria-label="${esc(l.full)}"${m.id === S.mag.id ? " selected" : ""}>` +
      esc(l.text) + `</option>`;
  }).join("");
  sel.setAttribute("aria-label", "切换杂志：" + label(list.find(m => m.id === S.mag.id) || S.mag).full);
}
$("#magsel").onchange = e => { location.hash = `#/m/${e.target.value}`; };
$("#magsel").addEventListener("blur", () => { if (S.mag && !$("#reader").hidden) fillMagSelect(); });  // skipped while focused

async function pollProgress() {
  clearTimeout(P.timer); P.timer = 0; if (isAdmin()) P.started = true;
  // Readers only need the issue list once (for the reader switcher); shelf already seeds P.last from /api/library.
  if (!isAdmin() && P.last) {
    $("#progress").hidden = true; document.documentElement.classList.remove("has-progress");
    if (S.mag && !$("#reader").hidden && document.activeElement?.id !== "magsel") fillMagSelect();
    return;
  }
  let p;
  try { p = await api("/api/progress"); }
  catch {
    // no list of issues yet: at least name the open one (plain text) instead of leaving the bar blank
    if (!P.last && !P.failed) { P.failed = true; if (S.mag && !$("#reader").hidden) fillMagSelect(); }
    if (isAdmin()) scheduleProgress(10000);
    return;
  }
  const prev = P.last; P.last = p;
  if (!isAdmin()) {
    $("#progress").hidden = true; document.documentElement.classList.remove("has-progress");
    if (S.mag && !$("#reader").hidden && document.activeElement?.id !== "magsel") fillMagSelect();
    return;
  }
  const r = p.runner, live = r && ["running", "paused", "starting"].includes(r.state) &&
    Date.now() / 1000 - (r.updated || 0) < 1800;
  const show = !!live;
  $("#progress").hidden = !show;
  document.documentElement.classList.toggle("has-progress", show);
  if (show) {
    $("#pbar-all").style.width = pct(p.done, p.pages).toFixed(2) + "%";
    const parts = [`全部 <b>${p.done}</b> / ${p.pages} 页（${pct(p.done, p.pages).toFixed(1)}%）`];
    if (live && r.current) {
      const cur = p.magazines.find(m => m.id === r.current.id);
      if (cur) parts.push(`正在翻 <b>${esc(cur.title.trim())}</b> ${cur.done}/${cur.pages}`);
    }
    if (S.mag && !$("#reader").hidden) {
      const me = p.magazines.find(m => m.id === S.mag.id);
      if (me && (!live || r.current?.id !== me.id)) parts.push(`本册 ${me.done}/${me.pages}`);
    }
    if (live && r.state === "paused") {
      const t = r.resume_at * 1000 > Date.now() ? new Date(r.resume_at * 1000).toLocaleTimeString().slice(0, 5) : "";
      const cliName = r.cli === "agy" ? "Antigravity (agy login)" : "Claude Code";
      parts.push(r.pause_reason === "login"
        ? `<span class="paused">已暂停：${cliName} 登录过期，重新登录后自动继续</span>`
        : `<span class="paused">已暂停（额度或限流）${t ? `，${t} 自动重试` : ""}</span>`);
    } else if (live && r.eta_sec != null) parts.push(`预计还要 ${fmtDur(r.eta_sec)}`);
    else if (r && r.state === "done") parts.push("批处理已完成");
    if (p.cost) parts.push(`折算 $${p.cost.toFixed(2)}`);
    $("#ptext").innerHTML = parts.join(" · ");
  }
  // shelf cards
  if (!$("#shelf").hidden) for (const m of p.magazines) {
    const c = $(`.card[data-id="${m.id}"]`); if (!c) continue;
    c.querySelector(".s").textContent = cardLine(m);
    const bar = c.querySelector(".prog i"); if (bar) bar.style.width = pct(m.done, m.pages).toFixed(1) + "%";
    c.classList.toggle("running", !!(live && r.current?.id === m.id));
  }
  // reader: switcher labels + thumbnail marks for the open magazine
  if (S.mag && !$("#reader").hidden) {
    if (!document.activeElement || document.activeElement.id !== "magsel") fillMagSelect();
    const me = p.magazines.find(m => m.id === S.mag.id), before = prev?.magazines.find(m => m.id === S.mag.id);
    if (me && (!before || before.done !== me.done || live)) {
      try {
        const st = (await api(`/api/mag/${S.mag.id}`)).statuses || {};
        document.querySelectorAll("#thumbs img").forEach(t => {
          const s = st[t.dataset.page];
          t.classList.toggle("done", s === "done"); t.classList.toggle("running", s === "running");
        });
      } catch {}
    }
  }
  scheduleProgress(live ? 4000 : 15000);
}

(async () => {
  try { const me = await api("/api/me"); if (me.auth && !me.user) { location.href = "/login.html"; return; } setUser(me.user, me.auth, me.model); ME.signup = !!me.signup_all; } catch {}
  route();
  if (isAdmin() || location.hash.startsWith("#/m/")) pollProgress();
})();

// ---------------------------------------------------------------- tokyo dispatch ("日潮速报")
const NEWS = { req: 0, issues: [], current: null, gallery: [], lbIdx: -1, lbStep: 1, filter: "all",
               imgWait: 0, imgLater: new Set(), imgTimer: 0, imgRounds: 0 };   // pictures that did not load: newsPhotoFailed
function clearNewsRetry() {
  clearTimeout(NEWS.imgTimer); NEWS.imgTimer = 0; NEWS.imgLater.clear(); NEWS.imgRounds = 0;
}
const NEWS_EN = {
  quiet_craft: "URBAN MINIMAL & QUIET CRAFT",
  city_boy: "CITY BOY & URBAN",
  amekaji_ivy: "AMEKAJI & IVY HERITAGE",
  tech_outdoor: "GORPCORE & URBAN TECH",
  street_sneaker: "TOKYO STREET & SNEAKERS",
  avant_designer: "TOKYO DESIGNERS & RUNWAY",
  drops: "FEATURED DROPS",
  shops: "SHOP NEWS",
  briefs: "TOKYO BRIEFS",
  media: "WATCH & READ",
};
const NEWS_SHORT = {
  quiet_craft: "极简静奢",
  city_boy: "City Boy",
  amekaji_ivy: "阿美咔叽",
  tech_outdoor: "机能山系",
  street_sneaker: "街头球鞋",
  avant_designer: "先锋时装",
};
const fmtNewsDate = d => (d || "").replace(/-/g, ".");
// Photo frames follow the picture. Each frame takes the shape of its own picture (the server sends every
// picture's width and height), held within a range that suits the place it sits in, so a picture is only cut
// when it is extremely tall or wide. [tallest, widest] as width / height:
const NEWS_FRAME = { card: [0.8, 1.91], brief: [0.75, 1.91], media: [1, 1.91], lead: [0.75, 1.91], shop: [0.8, 1.6] };
const newsShape = size => (size && size[0] > 0 && size[1] > 0 ? size[0] / size[1] : 1.5);   // size unknown: an ordinary photo
const newsUpright = shape => shape < 1.15;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const newsImgUrl = (date, name) => `/api/news/${encodeURIComponent(date)}/img/${encodeURIComponent(name)}`;

function renderShelfBanners(newsIssues, wardrobeEpisodes) {
  const el = $("#news-banner");
  if (!el) return;
  const cards = [];
  if (newsIssues.length) {
    const top = newsIssues[0];
    const lead = (top.trends || []).map(t => t.lead || t.text).filter(Boolean).slice(0, 2).join(" · ");
    const cover = top.cover ? `<img alt="" src="${newsImgUrl(top.date, top.cover)}">` : "";
    cards.push(`<a class="ndisp" href="#/news/${esc(top.date)}">
      <span class="sticker" aria-hidden="true">ソクホウ!</span>
      ${cover}
      <span class="info">
        <span class="k">日潮速报 · 最新一期 · 共 ${newsIssues.length} 期</span>
        <span class="ttl">${esc(fmtNewsDate(top.date))} · ${top.item_count} 篇精选</span>
        ${lead ? `<span class="sub">${esc(lead)}</span>` : ""}
      </span>
      <span class="go">看本期速报 →</span>
    </a>`);
  }
  if (wardrobeEpisodes.length) {
    const ep = wardrobeEpisodes[0];
    const artName = ep.poster_thumb || ep.cover;   // what the episode is made of: its posters (else its drawing)
    const art = artName ? `<span class="wdisp-art${ep.poster_thumb ? " poster" : ""}"><img alt="" src="${wardrobeImgUrl(ep.slug, artName)}"></span>` : "";
    // the issue's one line (its people's names say nothing to someone who has not seen the film), else the names
    const line = ep.film?.subtitle || (ep.character_names || []).join(" · ");
    const yr = ep.film?.year ? ` (${ep.film.year})` : "";
    cards.push(`<a class="wdisp" href="#/wardrobe/${esc(ep.slug)}">
      <span class="sticker" aria-hidden="true">CINEMA!</span>
      ${art}
      <span class="info">
        <span class="k">电影衣橱 · ${esc(ep.issue_no || "VOL.01")} · 共 ${wardrobeEpisodes.length} 期</span>
        <span class="ttl">${esc(ep.film?.zh || ep.slug)}${esc(yr)}</span>
        ${line ? `<span class="sub">${wdLine(line, ep)}</span>` : ""}
      </span>
      <span class="go">看本期衣橱 →</span>
    </a>`);
  }
  if (!cards.length) { el.innerHTML = ""; return; }
  el.innerHTML = cards.length > 1 ? `<div class="shelf-banners">${cards.join("")}</div>` : cards[0];
}

async function openNews(reqDate) {
  $("#shelf").hidden = true; $("#reader").hidden = true; $("#tools").hidden = true; $("#wardrobe").hidden = true; $("#news").hidden = false;
  $("#bar").classList.remove("reading");
  $("#status").textContent = "";
  setTopNav("news");
  clearPolls();
  clearNewsRetry();
  flushPos();
  dwellEnd();
  closeNewsLightbox();

  const body = $("#news-body"), head = $("#news-head"), arch = $("#news-archive");
  body.innerHTML = `<div class="empty"><div class="spinner"></div>加载中…</div>`;
  head.innerHTML = ""; arch.innerHTML = "";

  // an answer still on its way is dropped once another issue was asked for or the reader went elsewhere
  const req = ++NEWS.req, stale = () => req !== NEWS.req || $("#news").hidden;
  let listResp;
  try { listResp = await api("/api/news"); }
  catch (e) {
    if (stale()) return;
    body.innerHTML = `<div class="empty">暂时无法加载日潮速报（${esc(String(e.status || e.message))}）</div>`;
    return;
  }
  if (stale()) return;
  if (listResp.user !== undefined) setUser(listResp.user, listResp.auth);
  const issues = NEWS.issues = listResp.issues || [];
  if (!issues.length) {
    body.innerHTML = `<div class="empty">还没有发布日潮速报。<br>本机生成并同步后会自动出现在这里。</div>`;
    return;
  }
  const target = (reqDate && issues.some(i => i.date === reqDate)) ? reqDate : issues[0].date;
  const missing = !!reqDate && target !== reqDate;   // a date no issue has (an old link, a typo): the latest, and why
  let issue;
  try { issue = await api(`/api/news/${encodeURIComponent(target)}`); }
  catch (e) {
    if (stale()) return;
    if (e.status === 429) { slowDown(e.retry); body.innerHTML = `<div class="empty">稍等几秒再刷新</div>`; return; }
    body.innerHTML = `<div class="empty">没有找到这一期速报。</div>`;
    return;
  }
  if (stale()) return;
  NEWS.current = issue;
  renderNewsIssue(issue, issues);
  if (missing) {   // the address says the issue shown, so a reload or a shared link does not repeat the notice
    history.replaceState(null, "", `#/news/${target}`);
    $("#news-head .nh-row")?.insertAdjacentHTML("afterend", `<p class="wh-miss" role="status">这一期找不到了，先看最新一期。</p>`);
  }
  $("#news").scrollTop = 0;
}

function renderNewsIssue(issue, issues) {
  NEWS.gallery = [];
  clearNewsRetry();   // what was waiting to be asked about belonged to the issue before
  const date = issue.date;
  // `shown`: it has a frame on the page (the others are only reached in the full-screen view)
  const regImg = (name, item, shown = false) => {
    const idx = NEWS.gallery.length;
    NEWS.gallery.push({ src: newsImgUrl(date, name), title: item.title, url: item.url, item, shown,
                        shape: newsShape((item.sizes || [])[(item.images || []).indexOf(name)]) });
    return idx;
  };
  // frame: the frame's shape; shape: the picture's own. A picture taller than its frame keeps its upper part.
  const photoHtml = (name, item, { frame, shape, row = false, badge = "", play = false }) => {
    const idx = regImg(name, item, true);
    const f = frame.toFixed(3);
    return `<div class="nphoto${shape < frame * 0.97 ? " cut-tall" : ""}" role="button" tabindex="0" data-lb-idx="${idx}"
      style="aspect-ratio:${f}${row ? `;flex:${f} 1 0` : ""}" aria-label="放大查看：${esc(item.title)}">
      <img loading="lazy" alt="${esc(item.title)}" src="${newsImgUrl(date, name)}">
      ${play ? `<span class="nplay" aria-hidden="true">▶</span>` : ""}
      ${badge ? `<span class="nphoto-badge">${esc(badge)}</span>` : ""}
    </div>`;
  };
  // An item's pictures for one place on the page -> { html, shape (of the whole, width / height), upright }.
  // Two pictures share a row, at the same height, when at least one of them is upright and the row does not
  // come out flatter than `flattest`; two wide ones side by side would both be small, so then only the first
  // is shown and the rest open in the full-screen view.
  const mediaHtml = (item, place, pairs, flattest = 9) => {
    const imgs = item.images || [];
    if (!imgs.length) return { html: "", shape: 0, upright: false };
    const shapes = imgs.map((_, i) => newsShape((item.sizes || [])[i]));
    const two = [0, 1].map(i => newsUpright(shapes[i]) ? clamp(shapes[i], 0.72, 1.15) : clamp(shapes[i], 1.15, 1.5));
    if (pairs && imgs.length >= 2 && (newsUpright(shapes[0]) || newsUpright(shapes[1])) && two[0] + two[1] <= flattest) {
      const html = `<div class="npair">${[0, 1].map(i => photoHtml(imgs[i], item, {
        shape: shapes[i], frame: two[i],
        row: true, badge: i === 1 && imgs.length > 2 ? `+${imgs.length - 2}` : "", play: i === 0 && !!item.is_video,
      })).join("")}</div>`;
      for (const extra of imgs.slice(2)) regImg(extra, item);
      return { html, shape: two[0] + two[1], upright: false };
    }
    const [tallest, widest] = NEWS_FRAME[place];
    const frame = clamp(shapes[0], tallest, widest);
    const html = photoHtml(imgs[0], item, {
      shape: shapes[0], frame, badge: imgs.length > 1 ? `${imgs.length} 图` : "", play: !!item.is_video,
    });
    for (const extra of imgs.slice(1)) regImg(extra, item);
    return { html, shape: frame, upright: newsUpright(frame) };
  };
  const metaHtml = item => {
    const srcs = (item.sources || []).map(s =>
      s.url ? `<a class="nsrc" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.name)}</a>`
            : `<span class="nsrc">${esc(s.name)}</span>`
    ).join("");
    const link = item.url ? `<a class="nout" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>` : "";
    return `<div class="nmeta">${srcs}${link}</div>`;
  };
  const titleLink = item => item.url
    ? `<a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a>`
    : esc(item.title);

  // Masthead with instant style filter tabs
  NEWS.filter = "all";
  const secs = issue.sections || [];
  $("#news-head").innerHTML = `<header class="nh">
    <div class="nh-top">
      <span class="nh-stamp">TOKYO DISPATCH</span>
      <span class="nh-sub">日潮速报 · ${secs.length} 个栏目 · ${issue.item_count} 篇精选 · 点图片看大图</span>
      ${issues.length > 1 ? `<div class="nh-sel-wrap"><select id="news-sel" aria-label="切换期号">${
        issues.map(i => `<option value="${esc(i.date)}"${i.date === date ? " selected" : ""}>${esc(fmtNewsDate(i.date))}（${i.item_count} 篇）</option>`).join("")
      }</select></div>` : ""}
    </div>
    <div class="nh-row"><h1>${esc(fmtNewsDate(date))}</h1></div>
    <nav class="njump" aria-label="按风格筛选">
      <button type="button" class="on" data-filter="all">全部 <span class="ncnt">${issue.item_count}</span></button>
      ${secs.map(s =>
        `<button type="button" data-filter="${esc(s.id)}">${esc(NEWS_SHORT[s.kind] || s.title)} <span class="ncnt">${s.items.length}</span></button>`
      ).join("")}
    </nav>
  </header>`;

  // Editorial Brief ("本期核心风向")
  let html = "";
  if (issue.trends && issue.trends.length) {
    html += `<section class="ntrends" id="news-trends" aria-label="本期核心风向">${
      issue.trends.map((t, i) => `<div class="ntrend">
        <span class="ntrend-num">0${i + 1}</span>
        ${t.lead ? `<div class="ntrend-lead">${esc(t.lead)}</div>` : ""}
        <p class="ntrend-txt">${txt(t.text)}</p>
      </div>`).join("")
    }</section>`;
  }

  // Sections with varied magazine rhythms across the 6 style pillars
  const renderPhotoCard = (item, cls, twoUp, order) => {
    const media = mediaHtml(item, cls === "ncard" ? "card" : cls === "nmedia" ? "media" : "brief", twoUp).html;
    return `<article class="${cls}${media ? "" : " no-media"}" style="order:${order}">${media}<div class="${cls}-body">
      <h3>${titleLink(item)}</h3>
      ${item.body ? `<p class="nbody">${txt(item.body)}</p>` : ""}
      ${metaHtml(item)}
    </div></article>`;
  };
  // Cards are dealt out to `n` columns in turn (the 1st to the first column, the 2nd to the second, ...): each
  // column stacks cards of their own heights (pictures differ in shape), and reading across the top still
  // follows the issue's order. Every card carries its place (`order`) for the narrower layouts, where the
  // columns dissolve (style.css). The cards are made in the issue's order first, so the full-screen view
  // steps through the pictures in that order too.
  const dealHtml = (gridCls, n, items, cls, twoUp) => {
    const cards = items.map((it, i) => renderPhotoCard(it, cls, twoUp, i));
    return `<div class="${gridCls} ncols">${Array.from({ length: n }, (_, c) =>
      `<div class="ncol">${cards.filter((_, i) => i % n === c).join("")}</div>`).join("")}</div>`;
  };

  for (const sec of secs) {
    const en = NEWS_EN[sec.kind] || "DISPATCH";
    let inner = "";
    if (sec.kind === "drops" || sec.kind === "quiet_craft" || sec.kind === "avant_designer") {
      const [lead, ...rest] = sec.items;
      if (lead) {
        // The picture column is as tall as its pictures ask (the column carries their shape); when the text
        // beside it runs taller, the pictures fill the column
        const m = mediaHtml(lead, "lead", true, 2.2);
        const media = m.html ? `<div class="ndrop-lead-media" style="aspect-ratio:${m.shape.toFixed(3)}">${m.html}</div>` : "";
        const featTag = sec.kind === "avant_designer" ? "RUNWAY & DESIGN" : sec.kind === "quiet_craft" ? "CRAFT PICK" : "LEAD PICK";
        inner += `<article class="ndrop-lead${media ? "" : " no-media"}${m.upright ? " upright" : ""}${lead.body ? "" : " no-body"}">${media}<div class="ndrop-lead-body">
          <span class="nfeat-k">${featTag}</span>
          <h3>${titleLink(lead)}</h3>
          ${lead.body ? `<p class="nbody">${txt(lead.body)}</p>` : ""}
          ${metaHtml(lead)}
        </div></article>`;
      }
      if (rest.length) inner += dealHtml("ndrop-grid", 2, rest, "ncard", true);
    } else if (sec.kind === "shops" || sec.kind === "amekaji_ivy") {
      inner += `<div class="nshop-list">${sec.items.map(item => {
        const m = mediaHtml(item, "shop", false).html;
        const media = m ? `<div class="nshop-media">${m}</div>` : "";
        return `<article class="nshop${media ? "" : " no-media"}">${media}<div class="nshop-body">
          <h3>${titleLink(item)}</h3>
          ${item.body ? `<p class="nbody">${txt(item.body)}</p>` : ""}
          ${metaHtml(item)}
        </div></article>`;
      }).join("")}</div>`;
    } else if (sec.kind === "tech_outdoor") {
      inner += dealHtml("ndrop-grid", 2, sec.items, "ncard", true);
    } else if (sec.kind === "media") {
      inner += dealHtml("nmedia-grid", 2, sec.items, "nmedia", false);
    } else {
      // city_boy, street_sneaker, briefs: crisp 3-column visual lookbook wall
      inner += dealHtml("nbrief-grid", 3, sec.items, "nbrief", false);
    }
    html += `<section class="nsec" id="nsec-${esc(sec.id)}" data-sec-id="${esc(sec.id)}">
      <div class="nsec-head"><h2>${esc(sec.title)}</h2><span class="nsec-en">${en}</span></div>
      ${inner}
    </section>`;
  }
  $("#news-body").innerHTML = html;

  // Archive strip
  $("#news-archive").innerHTML = issues.length > 1 ? `<section class="narch">
    <div class="narch-head">全部速报 · 共 ${issues.length} 期</div>
    <div class="narch-row">${issues.map(i => `<a class="narch-card${i.date === date ? " cur" : ""}" href="#/news/${esc(i.date)}">
      ${i.cover ? `<img loading="lazy" alt="" src="${newsImgUrl(i.date, i.cover)}">` : ""}
      <span class="nt">${esc(fmtNewsDate(i.date))}</span>
      <span class="ns">${i.item_count} 篇精选</span>
    </a>`).join("")}</div>
  </section>` : "";

  // Wire controls (CSP-safe: zero inline handlers)
  const sel = $("#news-sel");
  if (sel) sel.onchange = () => { location.hash = `#/news/${sel.value}`; };
  for (const b of document.querySelectorAll("#news-head .njump button")) {
    b.onclick = () => {
      const targetId = b.dataset.filter;
      NEWS.filter = targetId;
      for (const btn of document.querySelectorAll("#news-head .njump button"))
        btn.classList.toggle("on", btn === b);
      const trends = $("#news-trends");
      if (trends) trends.hidden = targetId !== "all";
      for (const sEl of document.querySelectorAll("#news-body .nsec"))
        sEl.hidden = targetId !== "all" && sEl.dataset.secId !== targetId;
    };
  }
}

// CSP-safe HD lightbox
// `step`: which way to go on from a picture that would not load (see dropNewsPhoto)
// The film wardrobe borrows the view for its own pictures (NEWS.lbWardrobe, see wardrobeLightbox): the news
// page's list and everything that looks after its pictures are left out of it.
function openNewsLightbox(idx, step = 1) {
  const all = NEWS.lbWardrobe ? WD.lbAll || WD.gallery : NEWS.gallery, n = all.length, shown = all.filter(g => !g.gone);
  if (!shown.length) return closeNewsLightbox();
  idx = (idx % n + n) % n;
  while (all[idx].gone) idx = (idx + step + n) % n;
  NEWS.lbIdx = idx;
  NEWS.lbStep = step;
  const g = all[idx];
  $("#nlb-img").src = g.src;
  $("#nlb-img").alt = g.title;
  const one = shown.length < 2;
  $("#nlb-prev").hidden = $("#nlb-next").hidden = one;
  $("#nlb-count").textContent = one ? "" : `${shown.indexOf(g) + 1} / ${shown.length}`;
  $("#nlb-title").textContent = g.title;
  const lk = $("#nlb-link");
  lk.textContent = NEWS.lbWardrobe ? "出处 ↗" : "原文 ↗";
  if (g.url) { lk.href = g.url; lk.hidden = false; } else lk.hidden = true;
  const lb = $("#news-lb");
  if (lb.hidden) {   // opening: the focus goes in, and back where it was on closing
    NEWS.lbBack = document.activeElement;
    lb.hidden = false;
    $("#nlb-close").focus({ preventScroll: true });
  }
  if (!one && typeof Image !== "undefined") {
    let nxt = (idx + step + n) % n;
    while (all[nxt].gone && nxt !== idx) nxt = (nxt + step + n) % n;
    if (nxt !== idx && all[nxt]?.src) { const pre = new Image(); pre.src = all[nxt].src; }
  }
}
// follow: the wardrobe's page moves to the picture last seen (the reader closed the view: close button, Escape, the
// backdrop). A route change closing it leaves the page alone.
function closeNewsLightbox(follow = false) {
  const lb = $("#news-lb"), back = lb && !lb.hidden ? NEWS.lbBack : null;
  const seen = follow === true && lb && !lb.hidden && NEWS.lbWardrobe ? WD.lbAll?.[NEWS.lbIdx]?.board : undefined;   // (wardrobeLightbox)
  NEWS.lbBack = null;
  if (lb) lb.hidden = true;
  $("#nlb-img")?.removeAttribute("src");
  if (back?.isConnected) back.focus({ preventScroll: true });
  NEWS.lbIdx = -1;
  NEWS.lbWardrobe = false;
  WD.lbAll = null;
  if (lb) lb.classList.remove("w-lb");
  // the wardrobe's view paged on to another picture: the page shows that one now, its zoom button with the focus
  if (seen !== undefined && seen !== WD.pi && WD.current && !$("#wardrobe").hidden) {
    wardrobeShowPoster(seen);
    $("#w-body .wp-zoom")?.focus({ preventScroll: true });
  }
}
$("#news-body").addEventListener("click", e => {
  const ph = e.target.closest(".nphoto[data-lb-idx]");
  if (ph) openNewsLightbox(+ph.dataset.lbIdx);
});
$("#news-body").addEventListener("keydown", e => {
  const ph = e.target.closest(".nphoto[data-lb-idx]");
  if (ph && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openNewsLightbox(+ph.dataset.lbIdx); }
});
// A picture that did not load: ask the server what became of it, one question at a time. Only "it is not
// there any more" (404: the issue has been given other pictures since the page was opened) takes it off the
// page (dropNewsPhoto). A picture the server does have is tried once more and then left as it is. While the
// server is turning requests away (the picture limit, a restart) or cannot be reached, the frame stays as it
// is, nothing more is asked for as long as the server says, and then it is asked about again (newsAskLater).
let newsAsking = Promise.resolve();
function newsPhotoFailed(idx) {
  const g = NEWS.gallery[idx];
  if (!g || g.gone || g.asked) return;
  g.asked = true;
  newsAsking = newsAsking.then(async () => {
    if (NEWS.gallery[idx] !== g) return;                             // another issue is on the page by now
    if (Date.now() < NEWS.imgWait) { g.asked = false; return newsAskLater(idx); }   // told to wait
    let status = 0, wait = 60;
    const stop = new AbortController(), giveUp = setTimeout(() => stop.abort(), 8000);   // no answer is an answer too
    try {
      const r = await fetch(g.src, { signal: stop.signal });
      status = r.status;
      wait = retryAfter(r);
      // a picture that is there is read to the end: the one more try then comes out of the browser's cache
      // instead of being another request against the reader's picture limit
      if (status === 200) await r.blob(); else if (r.body) r.body.cancel().catch(() => {});
    } catch (e) { status = 0; }
    clearTimeout(giveUp);
    if (NEWS.gallery[idx] !== g) return;
    if (status === 404) return dropNewsPhoto(idx);
    if (status === 401) { location.href = "/"; return; }             // the login has run out: as api() does
    g.asked = false;
    if (status === 200) { if (!g.retried) { g.retried = true; retryNewsPhoto(idx); } return; }
    NEWS.imgWait = Date.now() + wait * 1000;
    newsAskLater(idx);
  }).catch(() => {});                                                // one that goes wrong must not hold up the rest
}
// Pictures left as they are while the server would not say: asked about again once the wait is over -- a few
// times at most, so that a page left open without a connection does not keep knocking.
function newsAskLater(idx) {
  NEWS.imgLater.add(idx);
  if (NEWS.imgTimer || NEWS.imgRounds >= 5) return;
  NEWS.imgRounds++;
  NEWS.imgTimer = setTimeout(() => {
    NEWS.imgTimer = 0;
    const again = [...NEWS.imgLater];
    NEWS.imgLater.clear();
    if ($("#news").hidden) return;
    for (const i of again) newsPhotoFailed(i);
  }, Math.max(0, NEWS.imgWait - Date.now()) + 500);
}
const newsFrame = idx => document.querySelector(`#news-body .nphoto[data-lb-idx="${idx}"]`);
const newsLbShows = idx => !$("#news-lb").hidden && !NEWS.lbWardrobe && NEWS.lbIdx === idx;
function retryNewsPhoto(idx) {   // only where it is in fact not showing: the page's frame, the full-screen view
  const src = NEWS.gallery[idx].src, ph = newsFrame(idx);
  for (const img of [ph && ph.querySelector("img"), newsLbShows(idx) && $("#nlb-img")])
    if (img && img.complete && !img.naturalWidth) img.src = src;
}
// A frame that stands alone takes the shape its picture asks for, within what its place allows (as mediaHtml
// gives a single picture); the lead's picture column follows it.
function frameNewsPhoto(ph, pic, art) {
  const place = { ncard: "card", nmedia: "media", nbrief: "brief", nshop: "shop" }[art.classList[0]] || "lead";
  const frame = clamp(pic.shape, ...NEWS_FRAME[place]), wrap = ph.closest(".ndrop-lead-media");
  ph.style.aspectRatio = frame.toFixed(3);
  if (ph.closest(".npair")) ph.style.flex = "1 1 0";                 // the one left of a pair: the whole row
  ph.classList.toggle("cut-tall", pic.shape < frame * 0.97);
  if (wrap) {
    wrap.style.aspectRatio = frame.toFixed(3);
    art.classList.toggle("upright", newsUpright(frame));
  }
}
// The picture is gone. Its frame goes to another picture of the same item that has none yet (the ones only
// seen full-screen); with none to take over, the frame goes too, and an item left without any frame reads as
// a text item (.no-media in style.css), the same as one that never had a picture.
function dropNewsPhoto(idx) {
  const all = NEWS.gallery, g = all[idx];
  if (!g || g.gone) return;
  g.gone = true;
  const mine = x => x.item === g.item && !x.gone;
  const ph = g.shown ? newsFrame(idx) : null;
  let art = ph && ph.closest("article");
  if (art) {
    const spare = x => mine(x) && !x.shown, pair = ph.closest(".npair");
    const fresh = all.findIndex(x => spare(x) && !x.retried), next = fresh >= 0 ? fresh : all.findIndex(spare);   // rather one not known to fail
    if (next >= 0) {
      all[next].shown = true;
      ph.dataset.lbIdx = next;
      ph.querySelector("img").src = all[next].src;
      if (pair) ph.classList.toggle("cut-tall", all[next].shape < parseFloat(ph.style.aspectRatio) * 0.97);
      else frameNewsPhoto(ph, all[next], art);
    } else {
      const wrap = ph.closest(".ndrop-lead-media, .nshop-media"), play = ph.querySelector(".nplay");
      if (ph.contains(document.activeElement)) {                     // keep the keyboard's place: the title, or the item
        const to = art.querySelector("h3 a") || art;
        if (to === art) art.tabIndex = -1;
        to.focus();
      }
      ph.remove();
      const left = pair && pair.querySelector(".nphoto");
      if (left) {
        if (play) left.appendChild(play);
        frameNewsPhoto(left, all[+left.dataset.lbIdx], art);
      } else {
        if (pair) pair.remove();
        if (wrap) wrap.remove();
        art.classList.add("no-media");
        art.classList.remove("upright");
      }
    }
  } else {   // it had no frame of its own: its item's card still counts it
    const other = all.findIndex(x => mine(x) && x.shown), frame = other >= 0 ? newsFrame(other) : null;
    art = frame && frame.closest("article");
  }
  if (art) {   // how many more there are to see, on the last frame: "3 图" on a single one, "+1" after a pair
    const frames = art.querySelectorAll(".nphoto"), alive = all.filter(mine).length;
    for (const old of art.querySelectorAll(".nphoto-badge")) old.remove();
    if (frames.length && alive > frames.length) {
      const badge = document.createElement("span");
      badge.className = "nphoto-badge";
      badge.textContent = frames.length === 1 ? `${alive} 图` : `+${alive - frames.length}`;
      frames[frames.length - 1].appendChild(badge);
    }
  }
  if (newsLbShows(idx)) openNewsLightbox(idx + NEWS.lbStep, NEWS.lbStep);   // on, the way the reader was going
  else if (!$("#news-lb").hidden && !NEWS.lbWardrobe && all[NEWS.lbIdx]) {  // one fewer to count while another is on show
    const shown = all.filter(x => !x.gone), one = shown.length < 2;
    $("#nlb-prev").hidden = $("#nlb-next").hidden = one;
    $("#nlb-count").textContent = one ? "" : `${shown.indexOf(all[NEWS.lbIdx]) + 1} / ${shown.length}`;
  }
}
$("#news-body").addEventListener("error", e => {   // error does not bubble: caught on the way down
  const ph = e.target.tagName === "IMG" && e.target.closest(".nphoto[data-lb-idx]");
  if (ph) newsPhotoFailed(+ph.dataset.lbIdx);
}, true);
$("#nlb-img").addEventListener("error", () => {
  if (NEWS.lbWardrobe) return;
  const g = NEWS.gallery[NEWS.lbIdx];   // only when it is the picture now on show that failed, not one already left
  if (!$("#news-lb").hidden && g && $("#nlb-img").src === new URL(g.src, location.href).href) newsPhotoFailed(NEWS.lbIdx);
});
$("#nlb-close").addEventListener("click", () => closeNewsLightbox(true));
$("#nlb-prev").addEventListener("click", () => openNewsLightbox(NEWS.lbIdx - 1, -1));
$("#nlb-next").addEventListener("click", () => openNewsLightbox(NEWS.lbIdx + 1));
$("#news-lb").addEventListener("click", e => { if (e.target === $("#news-lb")) closeNewsLightbox(true); });
document.addEventListener("keydown", e => {
  if ($("#news-lb").hidden) return;
  if (e.key === "Tab") {   // the focus stays in the view while it is open
    const f = [...$("#news-lb").querySelectorAll("button, a[href]")].filter(x => !x.hidden);
    const i = f.indexOf(document.activeElement);
    if (f.length && (e.shiftKey ? i <= 0 : i < 0 || i === f.length - 1)) { e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0].focus(); }
    return;
  }
  if (e.key === "Escape") closeNewsLightbox(true);
  else if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key === "ArrowLeft") { e.preventDefault(); openNewsLightbox(NEWS.lbIdx - 1, -1); }
  else if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key === "ArrowRight") { e.preventDefault(); openNewsLightbox(NEWS.lbIdx + 1); }
});
// Touch swipe inside lightbox on phones
(() => {
  const lb = $("#news-lb");
  let t0 = null;
  lb.addEventListener("touchstart", e => {
    t0 = e.touches.length === 1 && !pinched() ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
  }, { passive: true });
  lb.addEventListener("touchmove", e => { if (e.touches.length > 1) t0 = null; }, { passive: true });
  lb.addEventListener("touchcancel", () => { t0 = null; }, { passive: true });
  lb.addEventListener("touchend", e => {
    if (!t0 || !e.changedTouches.length || pinched()) { t0 = null; return; }
    const dx = e.changedTouches[0].clientX - t0.x, dy = e.changedTouches[0].clientY - t0.y;
    t0 = null;
    if (Math.abs(dx) > 48 && Math.abs(dx) > 1.5 * Math.abs(dy)) openNewsLightbox(NEWS.lbIdx + (dx < 0 ? 1 : -1), dx < 0 ? 1 : -1);
  }, { passive: true });
})();

// ---------------------------------------------------------------- film wardrobe ("电影衣橱")
// One film per episode, told through its posters. Each poster lies over the drawing made from it pose for pose:
// drag across the picture to compare them. Numbered pins mark the garments; the panel beside it tells about the
// one picked, the character's other pieces on this poster, and how to wear the look today.
const WD = { episodes: [], current: null, boards: [], pi: 0, pin: -1, who: "", split: 50, gallery: [], stageLen: 0, req: 0,
  moreHtml: "", reveal: 0 };   // what is under the still now (#wp-more), so the same again is not rewritten and read out
const WARDROBE_TIER = { inferred: "推测", style: "穿搭思路" };     // a garment with a source needs no badge
const wardrobeImgUrl = (slug, name) => `/api/wardrobe/${encodeURIComponent(slug)}/img/${encodeURIComponent(name)}`;
const WD_NARROW = matchMedia("(max-width: 960px)");   // one column (style.css: the same width)
const WD_ROW = matchMedia("(max-width: 1199px)");      // the rail runs across the top (style.css: the same width)
const wardrobeNarrow = () => WD_NARROW.matches;

async function openWardrobe(reqSlug) {
  $("#shelf").hidden = true; $("#reader").hidden = true; $("#tools").hidden = true; $("#news").hidden = true; $("#wardrobe").hidden = false;
  $("#bar").classList.remove("reading");
  $("#status").textContent = "";
  setTopNav("wardrobe");
  clearPolls();
  clearNewsRetry();
  flushPos();
  dwellEnd();
  closeNewsLightbox();

  const head = $("#w-head"), body = $("#w-body"), arch = $("#w-archive");
  body.innerHTML = `<div class="empty"><div class="spinner"></div>加载中…</div>`;
  head.innerHTML = ""; arch.innerHTML = "";

  // an answer still on its way is dropped once another wardrobe visit started (catalog <-> episode) or the
  // reader went elsewhere (every other view hides #wardrobe)
  const req = ++WD.req, stale = () => req !== WD.req || $("#wardrobe").hidden;
  let listResp;
  try { listResp = await api("/api/wardrobe"); }
  catch (e) {
    if (stale()) return;
    body.innerHTML = `<div class="empty">暂时无法加载电影衣橱（${esc(String(e.status || e.message))}）</div>`;
    return;
  }
  if (stale()) return;
  if (listResp.user !== undefined) setUser(listResp.user, listResp.auth);
  const episodes = WD.episodes = listResp.episodes || [];
  if (!episodes.length) {
    body.innerHTML = `<div class="empty">还没有发布电影衣橱专题。</div>`;
    return;
  }
  // #/wardrobe is the catalog; an episode that is not there (taken down, a bad link) lands there too
  if (!reqSlug || !episodes.some(e => e.slug === reqSlug)) {
    renderWardrobeCatalog(episodes, !!reqSlug);
    if (reqSlug) history.replaceState(null, "", "#/wardrobe");   // (no hashchange: nothing renders twice)
    $("#wardrobe").scrollTop = 0;
    return;
  }
  const target = reqSlug;
  let ep;
  try { ep = await api(`/api/wardrobe/${encodeURIComponent(target)}`); }
  catch (e) {
    if (stale()) return;
    if (e.status === 429) { slowDown(e.retry); body.innerHTML = `<div class="empty">稍等几秒再刷新</div>`; return; }
    body.innerHTML = `<div class="empty">没有找到这一期电影衣橱。</div>`;
    return;
  }
  if (stale()) return;
  WD.current = ep;
  WD.boards = wardrobeBoards(ep);
  WD.pi = 0;
  WD.split = 50;
  WD.reveal++;   // (a card move still waiting for its frame belonged to the page before)
  wardrobeSelect(WD.boards[0]?.pins.length ? 0 : -1);
  renderWardrobeEpisode(ep, episodes);
  $("#wardrobe").scrollTop = 0;
}

// The catalog: one card per film, newest first. While there are only a few, a dashed card says more are coming.
function renderWardrobeCatalog(episodes, missing = false) {
  WD.current = null;
  WD.reveal++;
  WD.gallery = [];
  $("#w-head").innerHTML = `<header class="wh">
    <div class="wh-top">
      <span class="wh-stamp">FILM WARDROBE</span>
    </div>
    <h1>电影衣橱</h1>
    <p class="wh-sub">一部电影一期：角色的衣服、配饰一件件标出来，再说说今天怎么穿。</p>
    ${missing ? `<p class="wh-miss" role="status">这一期找不到了，看看下面这些。</p>` : ""}
  </header>`;
  const cards = episodes.map(e => {
    const f = e.film || {};
    const line = f.subtitle || (e.character_names || []).join(" · ");   // as on the shelf banner
    const art = e.poster_thumb || e.cover;
    // a third of the row (style.css .wcat-grid): the poster itself where the small picture would be soft, by the
    // card's real width once it is laid out (below)
    const [pw, ph] = e.poster_size || [];
    const big = e.poster_thumb && e.poster_full && pw > 0 && ph > 0 ? ` data-full="${wardrobeImgUrl(e.slug, e.poster_full)}"
      data-thumb-w="${Math.round(pw * Math.min(1, WD_THUMB / Math.max(pw, ph)))}" data-ratio="${(pw / ph).toFixed(4)}"` : "";
    return `<a class="wcat-card" href="#/wardrobe/${esc(e.slug)}">
      <span class="wcat-art">
        ${art ? `<img loading="lazy" alt=""${e.poster_thumb ? ` class="poster"` : ""} src="${wardrobeImgUrl(e.slug, art)}"${big}>` : ""}
        ${e.issue_no ? `<span class="wcat-vol">${esc(e.issue_no)}</span>` : ""}
      </span>
      <span class="wcat-t">${esc(f.zh || e.slug)}</span>
      ${f.en ? `<span class="wcat-en">${esc(f.en)}${f.year ? ` · ${esc(String(f.year))}` : ""}</span>` : ""}
      <span class="wcat-s">${wdLine(line, e)}</span>
    </a>`;
  });
  if (episodes.length < 3) cards.push(`<div class="wcat-card wcat-soon"><span class="wcat-art">下一部<br>准备中</span></div>`);
  $("#w-body").innerHTML = `<div class="wcat-grid">${cards.join("")}</div>`;
  wardrobeCatalogPics();
  $("#w-archive").innerHTML = "";
}

// An episode from before the posters: each look's figure stands in for a poster, with its own pins.
function wardrobeBoards(ep) {
  const shown = p => !!wardrobeLook(ep, p.character, p.look).look?.annotations[p.item];
  if (ep.posters?.length) return ep.posters.map(b => ({ ...b, pins: b.pins.filter(shown) }));
  return ep.characters.flatMap(c => c.looks.filter(lk => lk.figure).map(lk => ({
    id: `${c.id}-${lk.id}`, label: lk.label || c.name, kind: "", note: "", source: "", source_label: "",
    poster: null, poster_size: null, drawing: lk.figure, drawing_size: lk.figure_size, thumb: lk.figure, cutout: true,
    cast: [{ character: c.id, look: lk.id }],
    pins: lk.annotations.map((a, i) => a.anchor && { character: c.id, look: lk.id, item: i, at: a.anchor }).filter(Boolean),
  })));
}
const wardrobeLook = (ep, cid, lid) => {
  const ch = ep.characters.find(c => c.id === cid);
  return { ch, look: ch?.looks.find(l => l.id === lid) };
};
// Pick a pin of the current poster, or with -1 only a character (the first of its cast by default).
function wardrobeSelect(pin, who) {
  const b = WD.boards[WD.pi];
  WD.pin = b && pin >= 0 && pin < b.pins.length ? pin : -1;
  WD.who = WD.pin >= 0 ? b.pins[WD.pin].character : (who || b?.cast[0]?.character || "");
}
function wardrobeAddImg(ep, name, title, url = "") {
  const idx = WD.gallery.length;
  WD.gallery.push({ src: wardrobeImgUrl(ep.slug, name), title, url, item: {}, gone: false });
  return idx;
}
const wardrobePal = colors => colors && colors.length
  ? `<span class="w-pal" aria-label="配色">${colors.map(c =>
      `<span class="w-dot" style="background:${esc(c)}" title="${esc(c)}"></span>`).join("")}</span>`
  : "";
const wardrobeKws = kws => kws && kws.length
  ? `<div class="w-kws">${kws.map(k => `<span class="w-kw"># ${esc(k)}</span>`).join("")}</div>`
  : "";
const WD_ARROWS = `<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6l-6 6 6 6M15 6l6 6-6 6"/></svg>`;
const WD_ZOOM = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/></svg>`;

const WD_GROUPS = { official: "正式海报", regional: "各地海报", still: "剧照", in_film: "片中片" };
const WD_THUMB = 640;   // the long edge of a picture's small version (maglens/wardrobe.py THUMB_EDGE)
// A catalog card's poster in full only where the card is wider than the small one is sharp for on this screen, with a
// quarter to spare (a tablet's third of a row, 223px on a 2x screen, wants 446 pixels: the small one's 427 do; a
// srcset would fetch the full one for those 4%). The card crops its poster to fill a 3:4 box, so a wide one is as
// wide as the box is tall over its shape. Right after drawing (a lazy picture is fetched after this, so only one of
// them is) and again when the window changes (a tablet turned, a page zoomed): never back to the small one, unless
// the full one fails to load. (At most three pictures are measured, once each; none away from the catalog.)
function wardrobeCatalogPics() {
  if ($("#wardrobe").hidden) return;
  for (const img of document.querySelectorAll("#w-body .wcat-art img[data-full]")) {
    const r = img.getBoundingClientRect();
    const need = Math.max(r.width, r.height * +img.dataset.ratio) * (window.devicePixelRatio || 1);
    if (need <= +img.dataset.thumbW * 1.25) continue;
    const small = img.src;
    img.addEventListener("error", () => { img.src = small; }, { once: true });
    img.src = img.dataset.full;
    delete img.dataset.full;
  }
}
const wdNoun = b => b?.kind === "still" ? "剧照" : "海报";
function wdCounts(e) {
  const pics = (e.poster_count || 0) + (e.still_count || 0);
  const what = (e.look_count || 0) > (e.character_count || 0) ? `${e.look_count} 套造型` : e.item_count ? `${e.item_count} 件单品` : "";
  return [pics && `${pics} 张图`, what].filter(Boolean).join(" · ");
}
// 「一句话 · 7 张图 · 11 套造型」 in HTML: each count whole on its line (style.css .n), and every 「·」 held by a
// no-break space to what comes before it, so no line starts with one
function wdGlue(t) { return String(t).replace(/ ·/g, "\u00a0·"); }
// A short label of a few parts (「美国海报 · 全家福」) in HTML: it breaks between its parts only (style.css .w-seg), not
// inside one with the 「·」 starting the next line, nor 「美国海 / 报 · 全家福」 as a no-break space would
const wdSegs = t => String(t).split(" · ").map((x, i, a) => `<span class="w-seg">${esc(x)}${i < a.length - 1 ? " ·" : ""}</span>`).join(" ");
function wdLine(line, e) {   // (declared, not const: the shelf banner uses it too)
  return [line ? esc(wdGlue(line)) : "", ...wdCounts(e).split(" · ").filter(Boolean)
    .map(c => `<span class="n">${esc(c)}</span>`)].filter(Boolean).join("\u00a0· ");
}
// the section's name: what the pictures in it are
const wdPictures = boards => {
  const still = boards.some(b => b.kind === "still"), poster = boards.some(b => b.poster && b.kind !== "still");
  return still && poster ? "海报和剧照" : still ? "剧照" : "海报";
};
const wdRatio = b => { const [w, h] = b?.poster_size || b?.drawing_size || [2, 3]; return w > 0 && h > 0 ? w / h : 2 / 3; };
const wdWide = b => wdRatio(b) > 1.2;   // a still (or any landscape picture): laid out as one everywhere
const wdShort = name => String(name || "").split(/\s+/)[0];
// First names among these people, except for those who share one (「Mr. Pink」「Mr. White」): their full names
function wdShortIn(names) {
  const firsts = names.map(wdShort);
  return name => firsts.filter(f => f === wdShort(name)).length > 1 ? name : wdShort(name);
}
const wdScroll = () => REDUCED_MOTION_MQ.matches ? "auto" : "smooth";

// The page reads top down: what the film is about, who the people are, then their clothes poster by poster.
function renderWardrobeEpisode(ep, episodes) {
  const film = ep.film || {};
  const yr = film.year ? ` (${film.year})` : "";
  const boards = WD.boards;
  const tiers = boards.flatMap(b => b.pins.map(p => wardrobeLook(ep, p.character, p.look).look?.annotations[p.item]?.tier));
  const guessed = tiers.filter(t => t === "inferred").length;
  WD.allGuessed = guessed > 0 && guessed === tiers.length;   // then no 「推测」 on every garment's card
  const meta = [
    film.setting && `时间地点 · ${film.setting}`,
    film.costume_designer && `服装设计 · ${film.costume_designer}`,
    film.director && `导演 · ${film.director}`,
    WD.allGuessed && "单品 · 都是看图推测的，品牌和型号没有查到",
  ].filter(Boolean);
  $("#w-head").innerHTML = `<header class="wh">
    <a class="wh-all" href="#/wardrobe">全部${episodes.length > 1 ? ` ${episodes.length} 期` : "电影"}</a>
    <div class="wh-top">
      <span class="wh-stamp">FILM WARDROBE</span>
      ${ep.issue_no ? `<span class="wh-vol">${esc(ep.issue_no)}</span>` : ""}
      ${film.en ? `<span class="wh-en">${esc(film.en)}${esc(yr)}</span>` : ""}
    </div>
    <h1>${esc(film.zh || ep.slug)}</h1>
    ${film.subtitle ? `<p class="wh-sub">${esc(film.subtitle)}</p>` : ""}
    ${meta.length ? `<div class="w-meta-row">${meta.map(p => `<span>${esc(p)}</span>`).join("")}</div>` : ""}
  </header>`;

  const people = ep.characters.filter(c => c.intro || c.portrait);
  // one short name per person in the whole issue: the cards and every picture's tabs say the same
  const shortName = WD.shortName = wdShortIn(ep.characters.map(c => c.name));
  const introHtml = (film.synopsis?.length || people.length) ? `<section class="wi">
    ${film.synopsis?.length ? `<div class="wi-film">
      <h2 class="wi-k">这部电影讲什么</h2>
      ${film.synopsis.map(p => `<p>${esc(p)}</p>`).join("")}
    </div>` : ""}
    ${people.length ? `<h2 class="wi-k">人物</h2>
    <div class="wi-cards${[1, 2, 4].includes(people.length) ? " row" : ""}" data-n="${people.length}">${people.map(c => {
      const img = c.portrait;
      const looks = c.looks.map(lk => ({ lk, at: boards.findIndex(b => b.cast.some(x => x.character === c.id && x.look === lk.id)
        && b.pins.some(p => p.character === c.id)) })).filter(x => x.at >= 0);
      return `<article class="wi-card">
        ${img ? `<div class="wi-face"><img loading="lazy" alt="${esc(c.name)}" src="${wardrobeImgUrl(ep.slug, img)}"></div>` : ""}
        <div class="wi-body">
          <h3>${esc(c.name)}</h3>
          <div class="wi-actor">${c.actor ? `${esc(c.actor)} 饰 · ` : ""}${esc(c.zh_role)}</div>
          ${c.intro ? `<p>${esc(c.intro)}</p>` : ""}
          ${c.style_line ? `<div class="wi-style">${esc(c.style_line)}</div>` : ""}
        </div>
        ${looks.length ? `<div class="wi-looks" role="group" aria-label="${esc(shortName(c.name))} 的 ${looks.length} 套造型">
          <div class="wi-looks-k">${esc(shortName(c.name))} 的 ${looks.length} 套造型</div>
          ${looks.map((x, n) => `<button type="button" class="wi-look" data-wgo="${esc(c.id)}" data-wat="${x.at}">${
            esc(x.lk.label || `造型 ${n + 1}`)}</button>`).join("")}
        </div>` : ""}
      </article>`;
    }).join("")}</div>` : ""}
  </section>` : "";

  let group = "";
  const rail = boards.length > 1 ? `<nav class="wp-rail" aria-label="${wdPictures(boards)}">${boards.map((b, i) => {
    const g = WD_GROUPS[b.kind] && b.kind !== group ? WD_GROUPS[b.kind] : "";
    if (g) group = b.kind;
    return `${g ? `<div class="wp-rail-k">${g}</div>` : ""}<button type="button" class="wp-thumb${i === WD.pi ? " on" : ""}${wdWide(b) ? " wide" : ""}"
        data-wposter="${i}" aria-pressed="${i === WD.pi}">
      ${g ? `<small class="wp-grp">${g}</small>` : ""}
      <span class="wp-thumb-art${b.cutout ? " cutout" : ""}${wdWide(b) ? " wide" : ""}">${b.thumb
        ? `<img loading="lazy" alt="" src="${wardrobeImgUrl(ep.slug, b.thumb)}">` : ""}</span>
      <span class="wp-thumb-t">${wdSegs(b.label)}</span>
    </button>`;
  }).join("")}</nav>` : "";
  const bridgeHtml = ep.mag_tags?.length ? `<section class="w-bridge">
    <div>
      <div class="w-bridge-t">在杂志里接着看 →</div>
      <div class="w-bridge-s">点标签，看书架上同一类风格的杂志</div>
    </div>
    <div class="w-bridge-tags">${ep.mag_tags.map(t =>
      `<a class="w-btag" href="#/t/${encodeURIComponent(t)}"># ${esc(t)}</a>`).join("")}</div>
  </section>` : "";
  const guessNote = guessed && !WD.allGuessed ? "标「推测」的单品没有查到出处，是看图写的。" : "";
  $("#w-body").innerHTML = boards.length
    ? `${introHtml}<h2 class="wx-h" id="wx">${!boards.some(b => b.poster) ? "造型拆解" : `${wdPictures(boards)}里的穿搭`}
        <small>点圆点看单品</small></h2>${guessNote ? `<p class="wx-note">${guessNote}</p>` : ""}
      <section class="wp${rail ? "" : " solo"}">${rail}<div class="wp-stage" id="wp-stage"></div>
        <aside class="wp-panel" id="wp-panel" aria-live="polite"></aside></section>${bridgeHtml}`
    : `<div class="empty">这一期还没有可以看的图。</div>`;
  renderWardrobePoster(ep);
  $("#w-body .wp-rail")?.addEventListener("scroll", wardrobeRailEnds, { passive: true });
  wardrobeRailEnds();

  $("#w-archive").innerHTML = episodes.length > 1 ? `<section class="narch w-narch">
    <div class="narch-head">全部电影衣橱 · 共 ${episodes.length} 期</div>
    <div class="narch-row">${episodes.map(e => {
      const art = e.poster_thumb || e.scene?.image;
      return `<a class="narch-card${e.slug === ep.slug ? " cur" : ""}" href="#/wardrobe/${esc(e.slug)}">
        ${art ? `<img loading="lazy" alt=""${e.poster_thumb ? ` class="poster"` : ""} src="${wardrobeImgUrl(e.slug, art)}">` : ""}
        <span class="nt">${esc(e.film?.zh || e.slug)}</span>
        <span class="ns">${esc([e.issue_no, wdCounts(e)].filter(Boolean).join(" · "))}</span>
      </a>`;
    }).join("")}</div>
  </section>` : "";
}

// A garment's small picture: the poster itself, enlarged `zoom` times around its pin (no picture of its own needed).
function wardrobeCrop(ep, b, pin) {
  const name = b.poster || b.drawing, [w, h] = b.poster_size || b.drawing_size || [2, 3];
  if (!name || b.cutout) return "";
  const r = w > 0 && h > 0 ? w / h : 2 / 3, z = (pin.zoom || 3) * Math.max(1, r), zy = z / r;   // zy: the height's zoom
  const clamp = v => Math.max(0, Math.min(1, v));
  const px = z > 1 ? clamp((pin.at[0] * z - .5) / (z - 1)) : .5, py = zy > 1 ? clamp((pin.at[1] * zy - .5) / (zy - 1)) : .5;
  return `background-image:url('${wardrobeImgUrl(ep.slug, name)}');background-size:${(z * 100).toFixed(1)}% auto;` +
    `background-position:${(px * 100).toFixed(2)}% ${(py * 100).toFixed(2)}%`;
}

// A poster (or, when there is one, the poster over the drawing made from it, cut by a line the reader drags).
// `step` says which way the reader went, for the slide in.
function renderWardrobePoster(ep, step = 0) {
  const stage = $("#wp-stage"), b = WD.boards[WD.pi];
  if (!stage || !b) return;
  WD.gallery = [];
  const both = !!(b.poster && b.drawing), film = ep.film?.zh || "", n = WD.boards.length;
  const ratio = wdRatio(b), wp = stage.closest(".wp");
  wp?.classList.toggle("wide", wdWide(b));
  wp?.style.setProperty("--wp-r", ratio.toFixed(4));   // the picture's column follows its shape (style.css .wp)
  const posterIdx = b.poster ? wardrobeAddImg(ep, b.poster, `${film} · ${b.label}`, b.source || "") : -1;
  const drawIdx = b.drawing ? wardrobeAddImg(ep, b.drawing, `${film} · ${b.label} · 手绘`) : -1;
  WD.stageLen = WD.gallery.length;
  const pins = b.pins.map((p, i) => {
    const a = wardrobeLook(ep, p.character, p.look).look?.annotations[p.item];
    return a ? `<button type="button" class="w-pin${i === WD.pin ? " on" : ""}" data-wpin="${i}"
      style="left:${(p.at[0] * 100).toFixed(2)}%;top:${(p.at[1] * 100).toFixed(2)}%"
      aria-label="${i + 1}. ${esc(a.title)}">${i + 1}</button>` : "";
  }).join("");
  const noun = wdNoun(b);
  const cap = [   // what is said about the picture, if anything: under it, or on one column after the panel
    b.note ? `<p>${esc(b.note)}</p>` : "",
    b.source ? `<a class="w-src" href="${esc(b.source)}" target="_blank" rel="noopener noreferrer">${noun}出处 · ${
      esc(b.source_label || "原文")} ↗</a>` : "",
  ].join("");
  const hint = both ? `<div class="wp-hint">在图上左右拖，对照${noun}和手绘</div>`   // (style.css hides the swipe hint from a mouse)
    : n > 1 ? `<div class="wp-hint swipe">在图上左右滑，换一张</div>` : "";
  stage.closest(".wp")?.querySelector(":scope > .wp-cap")?.remove();   // the last picture's, moved after the panel
  stage.innerHTML = `<div class="wp-bar">
    ${n > 1 ? `<span class="wp-nav">
      <button type="button" data-wstep="-1" aria-label="上一张"${WD.pi === 0 ? " disabled" : ""}>‹</button>
      <span class="wp-count">${WD.pi + 1} / ${n}</span>
      <button type="button" data-wstep="1" aria-label="下一张"${WD.pi === n - 1 ? " disabled" : ""}>›</button>
    </span>` : ""}
    ${WD_GROUPS[b.kind] ? `<span class="wp-kind ${esc(b.kind)}">${WD_GROUPS[b.kind]}</span>` : ""}<b>${wdSegs(b.label)}</b>
  </div>
  <div class="wp-frame-wrap${step ? ` wp-in${step > 0 ? "-r" : "-l"}` : ""}">
    <div class="wp-frame${both ? " both" : ""}${b.cutout ? " cutout" : ""}" id="wp-frame" style="--wp-split:${WD.split}%">
      ${b.poster ? `<img class="wp-img" alt="${esc(b.label)} · ${noun}" src="${wardrobeImgUrl(ep.slug, b.poster)}" draggable="false">` : ""}
      ${b.drawing ? `<div class="wp-over"><img class="wp-img" alt="${esc(b.label)} · 照着${noun}画的手绘"
        src="${wardrobeImgUrl(ep.slug, b.drawing)}" draggable="false"></div>` : ""}
      ${both ? `<span class="wp-tag a">${noun}</span><span class="wp-tag b">手绘</span>
        <div class="wp-split"><span class="wp-knob" role="slider" tabindex="0" aria-label="左右拖动，对照${noun}和手绘"
          aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(WD.split)}">${WD_ARROWS}</span></div>` : ""}
      ${pins}
      <button type="button" class="wp-zoom" data-wlb="${posterIdx >= 0 ? posterIdx : drawIdx}" aria-label="放大看">${WD_ZOOM}</button>
    </div>
  </div>
  ${cap ? `<div class="wp-cap">${cap}</div>` : ""}
  ${hint}
  <div class="wp-tabs" id="wp-tabs"></div>
  <div class="wp-pick" id="wp-pick" aria-live="polite"></div>
  <div class="wp-more" id="wp-more" aria-live="polite"></div>`;
  WD.moreHtml = "";
  wardrobePinsMark();
  wardrobeCapPlace();
  // the pins wait for the picture: on a slow line they would stand on an empty frame (style.css .wp-frame.ready)
  const frame = $("#wp-frame"), img = frame?.querySelector(".wp-img"), ready = () => frame.classList.add("ready");
  if (!img || img.complete) ready();
  else { img.addEventListener("load", ready, { once: true }); img.addEventListener("error", ready, { once: true }); }
  renderWardrobePanel(ep, !!step);
}
// On one column what is said about the picture (its note, its source) goes after the panel: the garment picked, the
// rest of that person's look and how to wear it then read on from the picture, nothing in between.
function wardrobeCapPlace() {
  const cap = $("#w-body .wp-cap"), stage = $("#wp-stage"), wp = stage?.closest(".wp");
  if (!cap || !wp) return;
  if (wardrobeNarrow()) { if (cap.parentElement !== wp) wp.append(cap); }
  else if (cap.parentElement !== stage) stage.querySelector(".wp-frame-wrap")?.after(cap);
}
// The pin picked lights up; with several people on a picture, the pins of all but the one picked are quieter.
function wardrobePinsMark() {
  const b = WD.boards[WD.pi];
  if (!b) return;
  const who = b.cast.length > 1 ? (b.cast.find(x => x.character === WD.who) || b.cast[0])?.character : "";
  for (const el of document.querySelectorAll("#wp-frame .w-pin")) {
    el.classList.toggle("on", +el.dataset.wpin === WD.pin);
    el.classList.toggle("other", !!who && b.pins[+el.dataset.wpin]?.character !== who);
  }
}

// Who is on this poster (tabs when more than one), the garment picked, that character's other pins on this
// poster, and how to wear the look worn on it. Beside a still (short and wide) on a wide screen, how to wear it
// goes under the still instead (#wp-more), where there is room, and the two columns come out about even. On one
// column the garment picked goes under the picture (#wp-pick; only the swipe hint and the person tabs between), so
// a tap shows it with the picture in view.
function renderWardrobePanel(ep, fade = false) {
  const host = $("#wp-panel"), b = WD.boards[WD.pi];
  if (!host || !b) return;
  WD.gallery.length = WD.stageLen;
  const c = b.cast.find(x => x.character === WD.who) || b.cast[0];
  const { ch, look } = wardrobeLook(ep, c?.character, c?.look);
  const more = $("#wp-more");
  const pick = $("#wp-pick"), tabsAt = $("#wp-tabs");
  if (!ch || !look) {
    host.innerHTML = ""; if (more) more.innerHTML = WD.moreHtml = ""; if (pick) pick.innerHTML = "";
    if (tabsAt) tabsAt.innerHTML = "";
    wardrobeStick(); return;
  }
  const mine = b.pins.map((p, i) => ({ p, i, m: p.character === ch.id && wardrobeLook(ep, p.character, p.look).look?.annotations[p.item] }))
    .filter(x => x.m);
  const cur = WD.pin >= 0 && b.pins[WD.pin]?.character === ch.id ? b.pins[WD.pin] : null;   // a number past this picture's pins: none
  const a = cur ? wardrobeLook(ep, cur.character, cur.look).look?.annotations[cur.item] : null;
  const posterIdx = b.poster || b.drawing ? 0 : -1;    // the first picture of the stage's gallery

  const names = b.cast.map(x => ep.characters.find(cc => cc.id === x.character)?.name || x.character);
  const short = WD.shortName || wdShort;
  const tabs = b.cast.length > 1 ? `<div class="wp-who" role="group" aria-label="选角色">${b.cast.map((x, k) => {
    const name = names[k], on = x.character === ch.id;
    return `<button type="button" class="wp-tab${on ? " on" : ""}" data-wwho="${esc(x.character)}" aria-pressed="${on}"
      title="${esc(name)}">${esc(short(name))}</button>`;   // the first name: three Gheorghius side by side wrapped
  }).join("")}</div>` : "";
  const when = [look.label, look.when].filter(Boolean).join(" · ");
  const head = `<div class="wp-head">
    ${tabs ? "" : `<h2>${esc(ch.name)}</h2>`}
    <div class="wp-role">${esc(ch.zh_role)}${look.vibe ? ` · 「${esc(look.vibe)}」` : ""}</div>
    ${when ? `<div class="wp-when">${esc(when)}</div>` : ""}
    ${wardrobePal(look.palette)}
  </div>`;

  let card = "";
  if (a) {
    const n = WD.pin + 1, crop = wardrobeCrop(ep, b, cur);
    const st = !crop && a.sticker ? wardrobeAddImg(ep, a.sticker, `${ch.name} · ${a.title}`, a.source || "") : -1;
    const badge = WARDROBE_TIER[a.tier] && !(WD.allGuessed && a.tier === "inferred") ? `<span class="w-tier ${esc(a.tier)}">${WARDROBE_TIER[a.tier]}</span>` : "";
    const src = a.source && a.source !== b.source   // the picture's own source is under the picture already
      ? `<a class="w-src" href="${esc(a.source)}" target="_blank" rel="noopener noreferrer">出处 · ${
      esc(a.source_label || "原文")} ↗</a>` : "";
    const tile = crop
      ? `<div class="wp-crop" role="button" tabindex="0" data-wlb="${posterIdx}" aria-label="看整张${wdNoun(b)}：${esc(a.title)}" style="${crop}"></div>`
      : st >= 0 ? `<div class="w-item-st wp-card-st" role="button" tabindex="0" data-wlb="${st}" aria-label="放大看：${esc(a.title)}">
          <img alt="${esc(a.title)}" src="${wardrobeImgUrl(ep.slug, a.sticker)}"></div>`
      : `<div class="w-item-st wp-card-st ph" aria-hidden="true">${n}</div>`;
    card = `<article class="wp-card">
      <div class="wp-card-top">
        ${tile}
        <div class="wp-card-tt">
          <div class="w-item-top"><span class="w-num">${n}</span>${badge}</div>
          <h3>${esc(a.title)}</h3>
        </div>
      </div>
      ${a.note ? `<p>${esc(a.note)}</p>` : ""}
      ${src}
    </article>`;
  } else if (!mine.length) {
    card = `<p class="wp-none">这张${wdNoun(b)}上没有标 ${esc(ch.name)} 的单品。</p>`;
  }
  const rows = Math.ceil(mine.length / 3), cols = Math.ceil(mine.length / rows);   // even rows, at most three across
  const minis = mine.length > 1 ? `<div class="wp-minis" style="--wp-cols:${cols}">${mine.map(({ p, i, m }) => {
    const crop = wardrobeCrop(ep, b, p);
    return `<button type="button" class="wp-mini${i === WD.pin ? " on" : ""}" data-wpin="${i}">
      <span class="wp-mini-st">${crop ? `<span class="wp-crop" style="${crop}"></span>`
        : m.sticker ? `<img loading="lazy" alt="" src="${wardrobeImgUrl(ep.slug, m.sticker)}">` : `<b>${i + 1}</b>`}</span>
      <span class="wp-mini-t">${i + 1} · ${esc(m.title)}</span>
    </button>`;
  }).join("")}</div>` : "";
  const story = look.story_note ? `<div class="w-story">
    ${look.story_note.heading ? `<div class="w-story-h">${esc(look.story_note.heading)}</div>` : ""}
    ${(look.story_note.lines || []).map(l => `<p>${esc(l)}</p>`).join("")}
  </div>` : "";
  const htw = (look.formula || look.how_to_wear?.tip) ? `<div class="w-htw">
    <span class="w-htw-tag">今天怎么穿</span>
    ${look.formula ? `<p class="w-htw-formula">公式：${esc(look.formula)}</p>` : ""}
    ${look.how_to_wear?.tip ? `<p class="w-htw-tip">${esc(look.how_to_wear.tip.replace(/^今天怎么穿[：:]\s*/, ""))}</p>` : ""}
    ${wardrobeKws(look.how_to_wear?.keywords)}
  </div>` : "";
  const under = !!more && !!more.closest(".wp.wide") && !wardrobeNarrow();   // a still, two columns
  const pickHere = !!pick && wardrobeNarrow();
  const tabsHere = !!tabsAt && pickHere;   // (not in the live #wp-pick: a pick reads out the garment, not the names)
  host.innerHTML = `${tabsHere ? "" : tabs}${head}${pickHere ? "" : card}${minis}${under ? "" : story + htw}`;
  if (tabsAt) tabsAt.innerHTML = tabsHere ? tabs : "";
  if (pick) pick.innerHTML = pickHere ? card : "";
  const moreHtml = under ? story + htw : "", moreNew = !!more && WD.moreHtml !== moreHtml;
  if (moreNew) more.innerHTML = WD.moreHtml = moreHtml;   // unchanged: not rewritten, not read out again
  const animate = fade && !REDUCED_MOTION_MQ.matches;
  for (const el of [host, moreNew ? more : null, pickHere ? pick : null]) {
    if (!el) continue;
    el.classList.toggle("wp-fade", animate);
    if (animate) el.addEventListener("animationend", () => el.classList.remove("wp-fade"), { once: true });
  }
  wardrobeStick();
}
// Narrowing the window past one column (or widening it back) moves how to wear a still back beside it.
mqOn(WD_NARROW, () => {
  if (WD.current && !$("#wardrobe").hidden) { wardrobeCapPlace(); renderWardrobePanel(WD.current); }
});

// A pin picked on the picture or in the panel: the pins light up and the panel follows. On one column the card
// is right under the picture. `reveal` true (a pointer's pick): the card's top off screen below, the page moves
// up just enough; the card off screen above (picked from the panel further down), the page goes back to it, the
// picture over it. `reveal` an element (a key on a pin): the same move up, but only as far as that element stays
// in view (the picture is at most 66vh tall, so on a phone held upright the card's top still shows under it, past the
// hint and the tabs; on a short landscape screen the pin comes first). The move waits a frame, after
// the focus has been handed on: a browser that ignores preventScroll (iOS before 15) would otherwise undo it.
function setWardrobeActive(idx, reveal = false, who = "") {
  wardrobeSelect(idx, who);
  wardrobePinsMark();
  renderWardrobePanel(WD.current);
  const turn = ++WD.reveal;   // a later pick, another picture or page before the frame: this move is dropped
  if (!reveal || !wardrobeNarrow()) return;
  requestAnimationFrame(() => {
    const card = $("#wp-pick .wp-card"), view = $("#wardrobe");
    if (turn !== WD.reveal || !card || view.hidden || (reveal instanceof Element && !reveal.isConnected)) return;
    const r = card.getBoundingClientRect(), v = view.getBoundingClientRect(), need = Math.min(r.height, 180) + 12;
    let dy = r.top + need > v.bottom ? r.top + need - v.bottom
      : r.top >= v.top ? 0 : r.bottom - v.top >= need ? r.top - v.top - 12
      : Math.max(r.bottom + 12 - v.bottom, r.top - v.top - 12);   // (never past the card's top)
    if (dy > 0 && reveal instanceof Element) dy = Math.min(dy, reveal.getBoundingClientRect().top - v.top - 8);
    if (dy > 0 || (dy < 0 && reveal === true)) view.scrollBy({ top: dy, behavior: wdScroll() });
  });
}
// Another poster: from the rail, the arrows, a swipe, or a person's card above (`who`: start on that person).
function wardrobeShowPoster(i, who = "") {
  if (!WD.current || !WD.boards[i]) return;
  const step = Math.sign(i - WD.pi);
  WD.pi = i;
  WD.split = 50;
  WD.reveal++;
  const b = WD.boards[i], first = who ? b.pins.findIndex(p => p.character === who) : (b.pins.length ? 0 : -1);
  wardrobeSelect(first, who);
  for (const t of document.querySelectorAll(".wp-thumb")) {
    const on = +t.dataset.wposter === i;
    t.classList.toggle("on", on);
    t.setAttribute("aria-pressed", String(on));
    if (on) wardrobeRailShow(t);
  }
  renderWardrobePoster(WD.current, step);
}
// The thumb of the picture shown, scrolled into view inside the rail only: scrollIntoView would move the page too
// (on one column the rail is above the picture, and paging would pull the page up to it).
function wardrobeRailShow(t) {
  const rail = t.closest(".wp-rail");
  if (!rail) return;
  const r = rail.getBoundingClientRect(), q = t.getBoundingClientRect();
  if (WD_ROW.matches) {   // a row: sideways
    const dx = q.left < r.left ? q.left - r.left - 12 : q.right > r.right ? q.right - r.right + 12 : 0;
    if (dx) rail.scrollBy({ left: dx, behavior: wdScroll() });
  } else {   // a column: up or down, clear of the 48px fades at its ends (style.css .wp-rail.more-*)
    const dy = q.top < r.top + 48 ? q.top - r.top - 48 : q.bottom > r.bottom - 48 ? q.bottom - r.bottom + 48 : 0;
    if (dy) rail.scrollBy({ top: dy, behavior: wdScroll() });
  }
}
// The rail has no scrollbar: it fades out at an end with more posters past it (style.css .wp-rail.more-*).
function wardrobeRailEnds() {
  const r = $("#w-body .wp-rail");
  if (!r || $("#wardrobe").hidden) return;   // a hidden page measures nothing
  r.classList.toggle("more-up", r.scrollTop > 2);
  r.classList.toggle("more-down", r.scrollTop + r.clientHeight < r.scrollHeight - 2);
}
// The picture stays in view beside a long panel (style.css: sticky). One taller than the window sticks by its
// bottom instead, so what is under it (the note, the source) still comes into view.
function wardrobeStick() {
  const st = $("#wp-stage"), view = $("#wardrobe");
  if (!st || view.hidden) return;   // a hidden page measures 0: it is worked out again when the page is drawn
  st.style.top = wardrobeNarrow() ? "" : `${Math.min(16, view.clientHeight - st.offsetHeight - 16)}px`;
}
addEventListener("resize", () => { wardrobeRailEnds(); wardrobeStick(); wardrobeCatalogPics(); });
document.fonts?.addEventListener?.("loadingdone", () => { wardrobeRailEnds(); wardrobeStick(); });   // labels rewrap
function wardrobeSplit(v) {
  WD.split = Math.max(0, Math.min(100, v));
  const f = $("#wp-frame");
  if (!f) return;
  f.style.setProperty("--wp-split", `${WD.split}%`);
  f.querySelector(".wp-knob")?.setAttribute("aria-valuenow", String(Math.round(WD.split)));
}
const wardrobeSplitAt = (frame, x) => {
  const r = frame.getBoundingClientRect();
  if (r.width) wardrobeSplit((x - r.left) / r.width * 100);
};
// The news page's full-screen view, borrowed for the wardrobe's pictures until it closes (closeNewsLightbox).
// A picture on the page (the zoom button, a garment's crop): the view pages through every picture of the issue, as
// the news's does, from this one (closeNewsLightbox then leaves the page on the last one seen). A garment's own
// picture (a sticker, past the stage's in WD.gallery) opens alone.
function wardrobeLightbox(idx) {
  if (!(idx >= 0)) return;
  const ep = WD.current, film = ep?.film?.zh || "";
  let at = idx;
  WD.lbAll = null;
  if (ep && idx < WD.stageLen) {
    WD.lbAll = WD.boards.flatMap((b, i) => [b.poster, b.drawing].filter(Boolean).map(name => ({
      src: wardrobeImgUrl(ep.slug, name), title: `${film} · ${b.label}${name === b.drawing ? " · 手绘" : ""}`,   // (as renderWardrobePoster)
      url: name === b.poster ? b.source || "" : "", item: {}, gone: false, board: i,
    })));
    at = WD.lbAll.findIndex(g => g.board === WD.pi) + idx;   // (the stage's gallery: its poster, then its drawing)
  } else if (WD.gallery[idx]) {
    WD.lbAll = [WD.gallery[idx]];
    at = 0;
  }
  NEWS.lbWardrobe = true;
  $("#news-lb")?.classList.add("w-lb");
  openNewsLightbox(at);
}

const WD_REFOCUS = "#w-body [data-wpin], #w-body [data-wwho], #w-body [data-wstep], #w-body [data-wlb]";   // redrawn controls
// Focus: whatever activated a control that gets redrawn (a key, a pointer, a screen reader's double tap) hands the
// focus on to what replaced it. The page: a key's activation keeps the focused control in view; a pointer's moves the
// page only to show the card (setWardrobeActive), and the focus is put back without scrolling.
$("#w-body").addEventListener("click", e => {
  const key = e.detail === 0;   // Enter, Space
  const back = (key ? document.activeElement : e.target)?.closest?.(WD_REFOCUS);
  wardrobeClick(e);
  if (back && !back.isConnected) wardrobeRefocus(back, false, key);
});
// The same control in what was drawn instead of it. After paging to another picture (`paged`) a pin's number means
// another garment: a garment tile or a pin gives way to the picked one (the tile, else the pin). Last of all: a step
// button that is on. `show`: scroll what gets the focus into view when it is off screen.
function wardrobeRefocus(old, paged = false, show = false) {
  const d = old.dataset, pin = old.classList.contains("w-pin");
  const sels = d.wstep ? [`[data-wstep="${d.wstep}"]`] : d.wwho ? [`[data-wwho="${CSS.escape(d.wwho)}"]`]
    : old.classList.contains("wp-zoom") ? [".wp-zoom"] : d.wlb !== undefined ? [".wp-card [data-wlb]"]
    : paged ? (pin ? ["#wp-frame .w-pin.on"] : ["#wp-panel .wp-mini.on", "#wp-frame .w-pin.on"])
    : [`${pin ? "#wp-frame .w-pin" : "#wp-panel .wp-mini"}[data-wpin="${d.wpin}"]`];
  const to = [...sels, "[data-wstep]:not(:disabled)"].map(x => $(`#w-body ${x}`)).find(x => x && !x.disabled);
  if (!to) return;
  to.focus({ preventScroll: true });
  if (!show) return;
  const r = to.getBoundingClientRect(), v = $("#wardrobe").getBoundingClientRect();
  if (r.top < v.top || r.bottom > v.bottom) to.scrollIntoView({ block: "nearest", behavior: wdScroll() });
}
document.addEventListener("keydown", e => {
  if ($("#wardrobe").hidden || !WD.current || !$("#news-lb").hidden || e.altKey || e.metaKey || e.ctrlKey || e.shiftKey) return;
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  if (e.target.closest?.("input, textarea, select, [contenteditable], .wp-knob") || document.querySelector("dialog[open]")) return;
  const rail = e.target.closest?.(".wp-rail");   // a row of thumbs that scrolls sideways keeps its arrows
  if (rail && WD_ROW.matches && rail.scrollWidth > rail.clientWidth + 1) return;
  const to = WD.pi + (e.key === "ArrowRight" ? 1 : -1);
  if (!WD.boards[to]) return;
  e.preventDefault();
  const back = document.activeElement?.closest?.(WD_REFOCUS);
  wardrobeShowPoster(to);
  if (back && !back.isConnected) wardrobeRefocus(back, true, true);
});
function wardrobeClick(e) {
  const poster = e.target.closest("[data-wposter]");
  if (poster) return wardrobeShowPoster(+poster.dataset.wposter);
  const step = e.target.closest("[data-wstep]");
  if (step) return wardrobeShowPoster(WD.pi + +step.dataset.wstep);
  const go = e.target.closest("[data-wgo]");
  if (go) {
    const who = go.dataset.wgo, i = go.dataset.wat !== undefined ? +go.dataset.wat
      : WD.boards.findIndex(b => b.pins.some(p => p.character === who));
    if (i < 0) return;
    if (i === WD.pi) setWardrobeActive(WD.boards[i].pins.findIndex(p => p.character === who), false, who);
    else wardrobeShowPoster(i, who);
    $(WD_ROW.matches ? "#wp-stage" : "#wx")?.scrollIntoView({ block: "start", behavior: wdScroll() });
    return;
  }
  const who = e.target.closest("[data-wwho]");
  if (who) {
    const b = WD.boards[WD.pi], first = b ? b.pins.findIndex(p => p.character === who.dataset.wwho) : -1;
    return setWardrobeActive(first, e.detail > 0, who.dataset.wwho);   // (a key's: the page stays, with the focus)
  }
  const lb = e.target.closest("[data-wlb]");
  if (lb) { e.stopPropagation(); wardrobeLightbox(+lb.dataset.wlb); return; }
  const pin = e.target.closest("[data-wpin]");
  if (pin) {   // (a key on a pin on the picture: the card shows as far as the pin stays in view)
    e.stopPropagation();
    setWardrobeActive(+pin.dataset.wpin, e.detail > 0 || (pin.classList.contains("w-pin") && pin));
  }
}
$("#w-body").addEventListener("keydown", e => {
  const knob = e.target.closest(".wp-knob");
  if (knob) {
    const step = e.shiftKey ? 20 : 5;
    const to = { ArrowLeft: WD.split - step, ArrowDown: WD.split - step, ArrowRight: WD.split + step,
                 ArrowUp: WD.split + step, Home: 0, End: 100 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    return wardrobeSplit(to);
  }
  if (e.key !== "Enter" && e.key !== " ") return;
  const lb = e.target.closest("[data-wlb]");
  if (!lb || lb.tagName === "BUTTON") return;
  e.preventDefault();
  wardrobeLightbox(+lb.dataset.wlb);
});
// On the picture: with a drawing, drag (or tap) to move the line between poster and drawing; without one, a
// sideways swipe goes to the next or previous poster. Vertical swipes stay with the page (touch-action: pan-y);
// the browser then cancels the gesture.
let wdDrag = null;
$("#w-body").addEventListener("pointerdown", e => {
  if (wdDrag && e.pointerId !== wdDrag.id) { wdDrag = null; return; }  // second finger: pinch, not drag
  const f = e.target.closest("#wp-frame");
  if (!f || e.button > 0 || pinched() || e.target.closest(".w-pin, .wp-zoom")) return;
  const compare = f.classList.contains("both");
  if (!compare && e.pointerType === "mouse") return;
  wdDrag = { id: e.pointerId, type: e.pointerType, f, compare, moved: false, locked: e.pointerType === "mouse", x0: e.clientX, y0: e.clientY };
  if (compare && e.pointerType === "mouse") { e.preventDefault(); wardrobeSplitAt(f, e.clientX); }
});
addEventListener("pointermove", e => {
  if (!wdDrag || e.pointerId !== wdDrag.id) return;
  if (pinched() || (wdDrag.type === "mouse" && e.buttons === 0)) { wdDrag = null; return; }
  const dx = e.clientX - wdDrag.x0, dy = e.clientY - wdDrag.y0;
  if (!wdDrag.locked) {
    if (Math.hypot(dx, dy) < 10) return;
    if (Math.abs(dy) >= Math.abs(dx)) { wdDrag = null; return; }  // vertical scroll intent: leave split line alone
    wdDrag.locked = true;
  }
  wdDrag.moved = true;
  if (wdDrag.compare) wardrobeSplitAt(wdDrag.f, e.clientX);
});
addEventListener("pointerup", e => {
  if (!wdDrag || e.pointerId !== wdDrag.id) return;
  const d = wdDrag, dx = e.clientX - d.x0, dy = e.clientY - d.y0;
  wdDrag = null;
  if (pinched()) return;
  if (d.compare) { if (!d.moved) wardrobeSplitAt(d.f, e.clientX); return; }   // a tap moves the line there
  if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.5) wardrobeShowPoster(WD.pi + (dx < 0 ? 1 : -1));
});
addEventListener("pointercancel", () => { wdDrag = null; });
addEventListener("blur", () => { wdDrag = null; });

// ---------------------------------------------------------------- home screen
// An installed iOS app has its own cookie jar, so a new tab (Safari) would not be logged in: export in place.
if (navigator.standalone || matchMedia("(display-mode: standalone)").matches) {
  $("#btn-export").removeAttribute("target"); $("#btn-export").setAttribute("download", "");
}
// iPhone Safari never offers to install, so the shelf says once how to add MagLens to the home screen.
// Only real Safari: other iOS browsers and in-app web views (WeChat, QQ, Weibo...) lack "Safari/" or add their tag.
(() => {
  const hint = $("#a2hs"), ua = navigator.userAgent;
  if (!hint || !/iPhone|iPod/.test(ua) || !/ Safari\//.test(ua) || /CriOS|FxiOS|EdgiOS|OPiOS|MicroMessenger|QQ\/|Weibo/i.test(ua) ||
      navigator.standalone !== false || store.get("a2hs", false)) return;
  hint.hidden = false;
  hint.querySelector("button").onclick = () => { hint.hidden = true; store.set("a2hs", true); };
})();
