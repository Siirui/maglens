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
  $("#user").innerHTML = auth && user
    ? `<span class="uname">${esc(user.guest ? "游客" : user.name)}</span>` + (isAdmin() ? `<button id="btn-ac" title="谁在看、看了什么">访问</button><button id="btn-fb" title="读者提交的反馈">反馈</button><button id="btn-users" title="新建、删除账号，重置密码">账号</button>` : "")
      + (user.guest ? `<button id="unlock" class="unlock" title="试读之外的往期">解锁全部</button>` : `<button id="logout" title="退出登录">退出</button>`) : "";
  if ($("#unlock")) $("#unlock").onclick = openUnlock;  // guests
  if ($("#logout")) $("#logout").onclick = async () => {  // accounts
    await fetch("/api/logout", { method: "POST" });
    location.href = "/login.html";
  };
  if ($("#btn-users")) $("#btn-users").onclick = openUsers;
  if ($("#btn-fb")) $("#btn-fb").onclick = openFeedback;
  if ($("#btn-ac")) $("#btn-ac").onclick = () => openAccess(24);
  // guests: just 「游客」, their session id never goes into screenshots
  setWatermark(auth && user ? `${user.guest ? "游客" : user.name} · ${location.host}` : "");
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
  boxes: false, selecting: false, data: {}, polls: {},
  fit: store.get("fit", "page"), zoom: store.get("zoom", 1),
  tap: store.get("tap", "sheet"),  // phones: "sheet" (tap a passage -> the sheet scrolls to it) or "bubble"
};
// Phones (portrait): the page fills the screen and the translation lives in a bottom sheet with three
// heights: 0 = just a strip with the page title, 1 = half the screen, 2 = almost all of it.
const SHEET = { mq: matchMedia("(max-width: 600px), (max-width: 860px) and (orientation: portrait)"),
  lvl: store.get("sheet", 0) };
const sheetOn = () => SHEET.mq.matches;
// landscape phones hide the fit/zoom buttons, so they must not inherit a fit or zoom saved elsewhere
const LANDPHONE = matchMedia("(max-height: 500px) and (orientation: landscape)");
const fixedFit = () => sheetOn() || LANDPHONE.matches;
LANDPHONE.addEventListener("change", () => fitPages());
// A picture printed across two pages (the server tells which pages: maglens.spreads) is shown as one, across
// the window, with each page's translation under it. On a screen with the room for it only.
const WIDE = matchMedia("(min-width: 900px) and (min-height: 501px)");
const autoSpread = () => S.spread === "auto" && WIDE.matches;
const spreadLayout = vis => autoSpread() && vis.length === 2;
const spreadOn = () => $("#reader").classList.contains("spread");   // what render() last decided
WIDE.addEventListener("change", () => { if (S.mag && !$("#reader").hidden && S.spread === "auto") render(); });

// ---------------------------------------------------------------- routing
function setTopNav(tab) {
  for (const a of document.querySelectorAll("#topnav a"))
    a.classList.toggle("on", a.dataset.tab === tab);
}
window.addEventListener("hashchange", route);
async function route() {
  hidePop();    // (it hangs on <body>: leaving the reader with the pointer on a passage would leave it up)
  const m = location.hash.match(/^#\/m\/([\w]+)(?:\/(\d+))?/);
  if (m) return openReader(m[1], m[2] ? +m[2] - 1 : await resumePage(m[1]));
  const n = location.hash.match(/^#\/news(?:\/(\d{4}-\d{2}-\d{2}))?/);
  if (n) return openNews(n[1] || null);
  showShelf();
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
const RS = { server: null, timer: 0, pending: null, skew: 0, SAVE_AFTER: 1500 };
// local single-user mode and issue-limited accounts (the shared public trial account, used by many
// strangers) keep the position in this browser only
// same rule as the server: not for a shared account (the public trial: many strangers); a guest is one browser
const syncOn = () => ME.auth && !!ME.user && (ME.user.role === "admin" || !!ME.user.guest || !!ME.user.own || (ME.user.mags == null && !ME.user.trial));
const atMs = e => (e && Date.parse(e.at)) || 0;
const newer = (a, b) => (!a ? b : !b ? a : atMs(b) > atMs(a) ? b : a);
function noteSkew(r) { const d = Date.parse(r.headers.get("date")); if (d) RS.skew = d - Date.now(); }
function localPos(id) {
  // who.<id>: the account that read it here, or "" for a guest (this browser's, whoever it is now). An account
  // takes its own and guests' places; a guest takes only guests' (never an account's who used this browser)
  const page = store.get("last." + id, null), who = store.get("who." + id, null);
  const mine = who === null || who === "" || (!ME.user?.guest && who === ME.user?.name);
  if (!Number.isInteger(page) || (syncOn() && !mine)) return null;
  return { mag_id: id, page, at: store.get("at." + id, "") };
}
// newest known position in one issue (server or this browser), or null
function knownPos(id) {
  const s = RS.server?.pages?.[id];
  return newer(localPos(id), s && { mag_id: id, ...s });
}
async function loadServerPos() {
  if (!syncOn()) return null;
  try {
    const r = await fetch("/api/reading", { cache: "no-store" });
    noteSkew(r);
    if (r.ok) RS.server = await r.json();
  } catch {}
  return RS.server;
}
async function resumePage(id) {
  await loadServerPos();
  return knownPos(id)?.page ?? 0;
}
function rememberPos(id, page) {
  store.set("lastMag", id); store.set("last." + id, page);
  store.set("at." + id, new Date(Date.now() + RS.skew).toISOString());
  if (!syncOn()) return;
  store.set("who." + id, ME.user.guest ? "" : ME.user.name);  // a guest's: this browser's (see localPos)
  if (RS.pending && RS.pending.mag_id !== id) flushPos();  // switched issues: keep where the last one stopped
  RS.pending = { mag_id: id, page };
  clearTimeout(RS.timer);
  RS.timer = setTimeout(flushPos, RS.SAVE_AFTER);  // only once the reader stays on a page
}
function flushPos(keepalive = false) {
  clearTimeout(RS.timer);
  const body = RS.pending;
  if (!body) return;
  RS.pending = null;
  fetch("/api/reading", { method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), keepalive })
    .then(r => { noteSkew(r); return r.ok ? r.json() : null; })
    .then(j => {
      if (!j) return;
      if (store.get("last." + body.mag_id) === body.page) store.set("at." + body.mag_id, j.at);  // one clock
      if (RS.server) {
        RS.server.pages[body.mag_id] = { page: body.page, at: j.at };
        RS.server.last = { mag_id: body.mag_id, page: body.page, at: j.at };
      }
    })
    .catch(() => {});
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") flushPos(true); });
window.addEventListener("pagehide", () => flushPos(true));

// ---------------------------------------------------------------- shelf
async function showShelf() {
  $("#reader").hidden = true; $("#tools").hidden = true; $("#news").hidden = true; $("#shelf").hidden = false;
  $("#bar").classList.remove("reading");
  setTopNav("shelf");
  flushPos();  // coming back from the reader: save where it stopped right away
  dwellEnd();
  const [lib, server, newsList] = await Promise.all([
    api("/api/library"),
    loadServerPos(),
    api("/api/news").catch(() => ({ issues: [] })),
  ]);
  setUser(lib.user, lib.auth);
  renderShelfNewsBanner(newsList?.issues || []);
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

  // one row per series, with a sticker index on top so every magazine is visible at a glance. Issues this
  // account can't open come as a count per series (lib.more) and close the row as one "还有 N 期" card.
  // series in the server's order (lib.order: most translated first, the same for every account)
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
  $("#grid").innerHTML = series.length ? `
    <nav class="mags" aria-label="杂志目录">
      <div class="mags-k">${series.length} 种杂志</div>
      <div class="chips">${series.map((mags, i) => `<button type="button" class="chip${mags.some(canOpen) ? "" : " soon"}"
        data-to="ser-${i}">${esc(seriesName(mags[0]))}<span class="n">${count(mags)}</span></button>`).join("")}</div>
    </nav>` + series.map((mags, i) => `
    <section class="series" id="ser-${i}">
      <div class="series-head">
        <h2>${esc(seriesName(mags[0]))}</h2>
        <span class="sub">${total(mags)} 期</span>
      </div>
      <div class="issues">${mags.map(card).join("")}${moreCard(mags)}</div>
    </section>`).join("") : `<div class="empty">${isAdmin() ? "目录里没有找到 PDF。" : "还没有可以阅读的杂志。"}</div>`;
  for (const c of document.querySelectorAll("#grid .card.more.lock")) {
    c.onclick = openUnlock;
    c.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openUnlock(); } };
  }
  for (const b of document.querySelectorAll("#grid .chip"))
    b.onclick = () => { track("chip"); document.getElementById(b.dataset.to)?.scrollIntoView({ behavior: "smooth", block: "start" }); };
}

// placeholders are known by name only (no pages here): a magazine with nothing translated yet
const canOpen = m => m.available || (isAdmin() && !m.placeholder);
// what an account is told about issues that are translated but not open to it
// guests: the rest comes with an account; a trial account already has one
const closedWord = user => user?.guest ? "注册后解锁" : user?.trial ? "试读不开放" : "不开放";
function card(m) {
  const open = canOpen(m);
  return `
    <${open ? "a" : "div"} class="card${open ? "" : " soon"}" data-id="${m.id}" ${open ? `href="#/m/${m.id}"` : ""}>
      ${open ? `<img loading="lazy" alt="" src="/api/mag/${m.id}/page/${m.cover || 0}.png?w=360">`
        : `<div class="ph">COMING SOON</div>`}
      <div class="t">${esc(issueName(m))}</div>
      <div class="s">${m.placeholder ? `${esc(seriesName(m))} · 即将上线` : cardLine(m)}</div>
      ${isAdmin() && !m.available && !m.placeholder ? `<div class="prog"><i style="width:${(100 * m.done / m.pages).toFixed(1)}%"></i></div>` : ""}
    </${open ? "a" : "div"}>`;
}

// ---------------------------------------------------------------- reader
async function openReader(id, page) {
  $("#shelf").hidden = true; $("#news").hidden = true; $("#reader").hidden = false; $("#tools").hidden = false;
  $("#bar").classList.add("reading");
  setTopNav("");
  if (!S.mag || S.mag.id !== id) {
    S.mag = await api(`/api/mag/${id}`); S.data = {};
    track("open", { mag: id });
    FB.draft = "";  // a draft belongs to the magazine it was written in
    setOrder();
    fillMagSelect();
    $("#pagetotal").textContent = "/ " + S.mag.pages;
    $("#btn-export").href = `/api/mag/${id}/export.md`;
    buildThumbs();
  }
  S.page = clampPage(page);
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
  if (!S.mag || !pgs.length) return;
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
    const img = p.querySelector("img");
    if (img && !img.src.endsWith("w=" + want) && !(want === 1600 && img.src.endsWith("w=2400")))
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
  z = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round(z * 100) / 100));
  if (spreadOn()) S.szoom = z; else { S.zoom = z; store.set("zoom", z); }
  fitPages(anchor);
}
function setFit(f) { S.fit = f; store.set("fit", f); S.zoom = 1; store.set("zoom", 1); fitPages(); $("#stage").scrollTo(0, 0); }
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
  // desktop / landscape: the original quick-swipe on the page area
  let t0 = null;
  $("#stage").addEventListener("touchstart", e => {
    t0 = !sheetOn() && e.touches.length === 1 && !pinched() && !$("#stage").classList.contains("pannable") && !S.selecting
      ? { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() } : null;
  }, { passive: true });
  $("#stage").addEventListener("touchend", e => {
    if (!t0) return;
    const dx = e.changedTouches[0].clientX - t0.x, dy = e.changedTouches[0].clientY - t0.y;
    if (Math.abs(dx) > 50 && Math.abs(dx) > 1.5 * Math.abs(dy) && Date.now() - t0.t < 800)
      go(dx > 0 ? (S.rtl ? 1 : -1) : (S.rtl ? -1 : 1), "swipe");   // same as ←/→
    t0 = null;
  }, { passive: true });
}
// Phones (sheet UI): drag the page like a sheet of paper, on the page area and on the translation sheet.
// CSS gives both areas `touch-action: pan-y pinch-zoom`, so vertical scrolling and pinch-zoom stay native
// and every listener here can be passive. Direction is locked in the first few pixels; a drag turns the
// page past 22% of the width, or on a quick flick, and otherwise springs back.
{
  const LOCK = 10, COMMIT = 0.22, FLICK = 0.35, LONGPRESS = 500, EDGE = 16;  // px, × stage width, px/ms, ms, px
  const panel = $("#panel"), stage = $("#stage"), calm = matchMedia("(prefers-reduced-motion: reduce)");
  const still = () => calm.matches;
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
    if (busy || !sheetOn() || e.touches.length !== 1 || pinched() || S.selecting || stage.classList.contains("pannable")) return;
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
      if (g.lock === "x") hideHint();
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
  function maybeHint() {
    if (hint || $("#reader").hidden || !sheetOn() || store.get("swipeHint", false)) return;
    store.set("swipeHint", true);
    hint = document.createElement("div");
    hint.id = "swipe-hint"; hint.setAttribute("aria-hidden", "true");
    hint.textContent = "← 左右滑动翻页 →";
    // just above the sheet at its saved height, but never off the top of a short screen
    hint.style.bottom = Math.min(sheetLevels()[SHEET.lvl] + 18, $("#reader").clientHeight - 48) + "px";
    $("#left").appendChild(hint);
    setTimeout(hideHint, 3000);
  }
  new MutationObserver(maybeHint).observe($("#reader"), { attributes: true, attributeFilter: ["hidden"] });
  SHEET.mq.addEventListener("change", () => setTimeout(maybeHint));  // after applyLayout() has built the sheet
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
  const up = () => { st.classList.remove("panning"); removeEventListener("mousemove", move); removeEventListener("mouseup", up); };
  addEventListener("mousemove", move); addEventListener("mouseup", up);
});
// refit whenever the stage changes size (window resize, divider drag, progress strip appearing)
new ResizeObserver(() => fitPages()).observe($("#stage"));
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
  if (S.spread !== "all" || pos === 0) return [o[pos]];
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
function prefetchAhead(vis) {
  const pos = posOf(vis[vis.length - 1]);
  for (const n of S.order.slice(pos + 1, pos + 1 + (S.spread === "all" ? 4 : 2))) {
    const url = `/api/mag/${S.mag.id}/page/${n}.png?w=${S.imgW || 1600}`;
    if (prefetched.has(url)) continue;
    prefetched.add(url);
    const im = new Image();
    im.onerror = () => prefetched.delete(url);  // e.g. rate limited: try again on a later page turn
    im.src = url;
  }
}

function render() {
  const vis = visiblePages(), wide = spreadLayout(vis);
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
  const order = S.mag.spreads?.binding === "lb" ? vis : [...vis].reverse();
  $("#pages").innerHTML = order.map(n => `
    <div class="pg" data-page="${n}">
      <img src="/api/mag/${S.mag.id}/page/${n}.png?w=${S.imgW || 1600}" draggable="false">
      <div class="ov"></div>
    </div>`).join("");
  $("#pages").classList.toggle("showboxes", S.boxes);
  $("#pages").classList.toggle("selecting", S.selecting);
  document.querySelectorAll(".pg").forEach(bindSelect);
  document.querySelectorAll(".pg img").forEach(img => img.addEventListener("error", () => retryImage(img)));
  fitPages();
  prefetchAhead(vis);
  // thumbs
  document.querySelectorAll("#thumbs img").forEach(t => {
    t.classList.toggle("cur", vis.includes(+t.dataset.page));
  });
  const cur = $("#thumbs img.cur"); if (cur) cur.scrollIntoView({ block: "nearest", inline: "center" });
  // right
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
  let r; try { r = await fetch(url, { cache: "no-store" }); } catch { img._retrying = null; return; }  // only after a failure
  if (r.status !== 429 || !img.isConnected) { img._retrying = null; return; }
  const sec = retryAfter(r);
  slowDown(sec);
  img.classList.add("waiting");  // hide the browser's broken-image icon meanwhile
  img.addEventListener("load", () => img.classList.remove("waiting"), { once: true });
  setTimeout(() => { if (img.isConnected && img.getAttribute("src") === url) { img._retrying = null; img.src = url; } }, sec * 1000);
}

async function loadPage(n) {
  clearTimeout(S.polls[n]);
  const sec = $(`.psec[data-page="${n}"]`);
  if (!sec) return;
  let r;
  try { r = await api(`/api/mag/${S.mag.id}/page/${n}`); }
  catch (e) {
    if (e.status === 429) {  // reading too fast: say so, then load it by itself once allowed
      sec.innerHTML = `<div class="empty">看得太快了，稍等一下译文就出来…</div>`;
      slowDown(e.retry); S.polls[n] = setTimeout(() => loadPage(n), e.retry * 1000);
      return;
    }
    sec.innerHTML = `<div class="err">加载失败：${e.message}</div>`; return;
  }
  if (!visiblePages().includes(n)) return;
  if (r.status === "done") {
    S.data[n] = r.data; drawPanel(n, r); drawBoxes(n); markThumb(n);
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
  return `<div class="phead"><b>P.${n + 1}</b>${first}${d ? `<span class="kind">${KIND_LABEL[d.page_kind] || d.page_kind}</span>` : ""}<span class="meta">${meta}</span></div>`;
}

// "2", "#1", "A": photo numbers and markers. Nothing to read, so keep them out of the panel.
const squash = s => (s || "").replace(/\s+/g, "").toLowerCase();
const trivial = b => { const z = squash(b.zh); return z.length <= 3 && !/[\u3040-\u30ff\u4e00-\u9fff]/.test(z); };
const readable = b => b.type !== "meta" && b.zh && !trivial(b);   // real text a reader would want
const showJa = b => !!b.ja && squash(b.ja) !== squash(b.zh);       // Japanese worth showing under the Chinese

function drawPanel(n, r) {
  const d = r.data, sec = $(`.psec[data-page="${n}"]`);
  const blocks = d.blocks.filter(b => !trivial(b)).map(b => `
    <div class="blk t-${b.type}" data-id="${b.id}" data-page="${n}">
      <div class="tag">${TYPE_LABEL[b.type] || b.type}${b.supplement ? `<span class="sup">补漏</span>` : ""}</div>
      <div class="zh">${txt(b.zh)}</div>
      ${showJa(b) ? `<div class="ja" lang="ja">${txt(b.ja)}</div>` : ""}
      ${showNote(b.note) ? `<div class="note">${txt(b.note)}</div>` : ""}
    </div>`).join("");
  // readers only get the AI page summary when the page has no text of its own (e.g. a photo page)
  const hasText = d.blocks.some(readable);
  sec.innerHTML = head(n, d, r) + (d.page_summary && (isAdmin() || !hasText) ? `<div class="summary">${esc(d.page_summary)}</div>` : "") +
    (blocks || `<div class="empty">这一页没有识别到文字</div>`);
  const pk = $("#peek-text"), first = n === visiblePages()[0];
  if (first || !pk.dataset.page) { pk.textContent = peekTitle(d); pk.dataset.page = first ? n : ""; }
  sec.querySelectorAll(".blk").forEach(el => {
    el.onmouseenter = () => activate(n, el.dataset.id, false);
    el.onmouseleave = () => activate(n, null);
    el.onclick = () => { activate(n, el.dataset.id, false); if (spreadOn() && getSelection().isCollapsed) toBox(n, el.dataset.id); };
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
  ov.innerHTML = d.blocks.filter(b => b.type !== "meta" || S.boxes).filter(b => !drawn.has(boxKey(b)) && drawn.add(boxKey(b))).map(b => {
    const [x0, y0, x1, y1] = b.bbox;
    return `<div class="bx" data-id="${b.id}" style="left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%"></div>`;
  }).join("");
  ov.querySelectorAll(".bx").forEach(el => {
    el.onmouseenter = () => { if (!sheetOn()) { activate(n, el.dataset.id, true, true); showPop(n, el.dataset.id, el); } };
    el.onmouseleave = () => { if (!sheetOn()) { activate(n, null); hidePop(); } };
    el.onclick = e => { e.stopPropagation(); tapBox(n, el.dataset.id, el); };
  });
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
  if (!sheetOn()) return blk.scrollIntoView({ block: "nearest", behavior: "smooth" });
  const pn = $("#panel");  // scroll only the sheet; scrollIntoView could also shift the clipped #right
  pn.scrollTo({ top: pn.scrollTop + blk.getBoundingClientRect().top - pn.getBoundingClientRect().top - 6, behavior: "smooth" });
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
  // what the panel below shows: the translation, both, or the Japanese alone
  const only = S.mode === "ja", jaOf = b => only ? b.ja || "" : S.mode === "bi" && showJa(b) && b.ja.length < 160 ? b.ja : "";
  const body = bs.map(b => (only ? "" : `<div class="zh">${txt(b.zh)}</div>`) + (jaOf(b) ? `<div class="ja" lang="ja">${txt(jaOf(b))}</div>` : "")).join("");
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
$("#reader").addEventListener("scroll", () => { syncTop(); hidePop(); }, { passive: true });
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
function applyLayout() {
  const on = sheetOn();
  document.documentElement.classList.toggle("sheet-ui", on);
  closeBubble();
  if (on) { $("#left").style.flex = ""; $("#right").style.flex = ""; setSheet(SHEET.lvl, false); }
  else { $("#right").style.height = ""; $("#reader").style.removeProperty("--peek"); }
  fitPages();
  if (S.mag && document.activeElement?.id !== "magsel") fillMagSelect();  // short issue labels on phones
}
SHEET.mq.addEventListener("change", applyLayout);
new ResizeObserver(() => { if (sheetOn()) setSheet(SHEET.lvl, false); }).observe($("#reader"));
applyLayout();
// drag the handle to resize (snaps to the nearest height); a tap cycles 0 -> 1 -> 2 -> 0
{
  const grab = $("#grab"), right = $("#right");
  let y0 = null, h0 = 0, moved = false, L = null;
  grab.addEventListener("pointerdown", e => {
    if (e.target.closest("button") || !sheetOn()) return;
    y0 = e.clientY; h0 = right.offsetHeight; moved = false; L = sheetLevels();
    grab.setPointerCapture(e.pointerId); right.classList.add("dragging");
  });
  grab.addEventListener("pointermove", e => {
    if (y0 === null) return;
    const dy = y0 - e.clientY; if (Math.abs(dy) > 5) moved = true;
    right.style.height = Math.max(L[0], Math.min(L[2], h0 + dy)) + "px";
  });
  const end = () => {
    if (y0 === null) return;
    y0 = null; right.classList.remove("dragging");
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
function tapBox(n, id, el) {
  if (S.selecting) return;
  if (!sheetOn()) { activate(n, id, true, true); return spreadOn() ? toText(n, id) : undefined; }
  if (S.tap === "bubble") return showBubble(n, id, el);
  const raise = SHEET.lvl === 0;
  if (raise) setSheet(1);
  activate(n, id, false, true);
  setTimeout(() => activate(n, id, true, true), raise ? 300 : 0);  // after the sheet has grown
}
function showBubble(n, id, el) {
  closeBubble();
  const bs = boxMates(S.data[n]?.blocks, id).filter(b => !trivial(b));    // every paragraph of the box tapped
  if (!bs.length) return;
  activate(n, id, false, true);
  const left = $("#left"), bub = document.createElement("div");
  const hasJa = bs.some(showJa), notes = bs.map(b => b.note).filter(showNote);
  bub.id = "bubble";
  bub.innerHTML = `<div class="bt"><span>P.${n + 1}</span><span class="grow"></span><button type="button" class="x" aria-label="关闭">✕</button></div>
    <div class="zh"></div>${hasJa ? `<div class="ja" lang="ja" hidden></div><div class="more">点一下看原文</div>` : ""}
    ${notes.length ? `<div class="note"></div>` : ""}`;
  bub.querySelector(".zh").innerHTML = bs.map(b => txt(b.zh)).join("<br><br>");
  if (hasJa) bub.querySelector(".ja").innerHTML = bs.filter(showJa).map(b => txt(b.ja)).join("<br><br>");
  if (notes.length) bub.querySelector(".note").innerHTML = notes.map(txt).join("<br>");
  left.appendChild(bub);
  const r = el.getBoundingClientRect(), L = left.getBoundingClientRect();
  const room = L.height - (parseFloat($("#reader").style.getPropertyValue("--peek")) || 64);
  const below = r.bottom - L.top + 8, above = r.top - L.top - bub.offsetHeight - 8;
  bub.style.top = (below + bub.offsetHeight <= room ? below : Math.max(8, above)) + "px";
  bub.querySelector(".x").onclick = e => { e.stopPropagation(); closeBubble(); };
  bub.onclick = () => {
    if (!hasJa) return;
    const ja = bub.querySelector(".ja"); ja.hidden = !ja.hidden;
    bub.querySelector(".more").textContent = ja.hidden ? "点一下看原文" : "点一下收起原文";
  };
}
function closeBubble() { const b = $("#bubble"); if (b) { b.remove(); activate(0, null); } }
// tapping the page outside any passage closes the bubble
$("#stage").addEventListener("click", e => { if (!e.target.closest(".bx")) closeBubble(); });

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
  t.textContent = "加载中…"; $("#fbdlg").showModal();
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
    a.onclick = () => $("#fbdlg").close();
    const who = document.createElement("span"); who.textContent = f.user;
    const when = document.createElement("span"); when.textContent = new Date(f.time).toLocaleString();
    h.append(a, who, when);
    const txt = document.createElement("div"); txt.className = "fbt"; txt.textContent = f.text;
    row.append(h, txt); t.appendChild(row);
  }
}

// the server's series order (lib.order: most translated first, the same for every account)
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
function flushEvents() {
  if (!T.q.length || !tracking()) return;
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
  } catch { again(); }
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
setInterval(() => flushEvents(), 15000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    const was = T.cur; dwellEnd(); flushEvents();
    T.resume = was && { mag: was.mag, pages: was.pages };
  } else if (T.resume && !$("#reader").hidden && S.mag?.id === T.resume.mag) {
    dwellStart(T.resume.mag, T.resume.pages); T.resume = null;
  }
});

// ---------------------------------------------------------------- table of contents & text size
// 目录: each article's headline and the page it starts on (server: /toc); the current one is marked
// one fetch per issue for readers (it can't change); admins fetch each time (translation may be running)
const TOC = { id: null, list: null, req: 0 };
async function openToc() {
  const dlg = $("#tocdlg"), list = $("#toc-list"), mag = S.mag, req = ++TOC.req;
  list.textContent = "加载中…";
  if (!dlg.open) dlg.showModal();
  let toc = TOC.id === mag.id && !isAdmin() ? TOC.list : null;
  if (!toc) {
    try { toc = (await api(`/api/mag/${mag.id}/toc`)).toc; }
    catch { if (req === TOC.req && S.mag === mag) list.textContent = "目录没加载出来，过一会儿再试"; return; }
    Object.assign(TOC, { id: mag.id, list: toc });
  }
  if (req !== TOC.req || S.mag !== mag || !dlg.open) return;
  if (!toc.length) { list.innerHTML = `<div class="empty">这一期没有可用的目录。</div>`; return; }
  const here = visiblePages()[0], cur = toc.reduce((c, t, i) => t.page <= here ? i : c, -1);
  list.innerHTML = toc.map((t, i) => `<a href="#/m/${encodeURIComponent(mag.id)}/${t.page + 1}" class="toc-row${i === cur ? " cur" : ""}">
    <span class="toc-t">${esc(t.title)}</span><span class="toc-p">${t.page + 1}</span></a>`).join("");
  for (const a of list.querySelectorAll("a")) a.onclick = () => { track("toc", { act: "jump" }); dlg.close(); };
  list.querySelector(".cur")?.scrollIntoView({ block: "center" });
}
for (const b of document.querySelectorAll(".toc-btn")) b.onclick = e => { e.stopPropagation(); track("toc", { act: "open" }); openToc(); };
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
  $("#unlockdlg").showModal();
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
  if (dlg.open) return;
  $("#end-title").textContent = `读完了！${seriesName(mag)} ${issueName(mag)}`;
  $("#end-msg").textContent = "";
  if (endFor !== mag.id) { $("#end-wish").value = ""; endFor = mag.id; }
  $("#end-next").innerHTML = "";
  // local no-account mode: nobody to send a wish to (same as the page feedback)
  $("#end-wish-box").hidden = $("#end-send").hidden = !ME.auth;
  dlg.showModal();
  track("end", { mag: mag.id });
  $("#end-close").focus();  // not the text box: on a phone that would pop the keyboard over the covers
  let lib;
  try { lib = await api("/api/library"); } catch {
    if (S.mag === mag && dlg.open) $("#end-next").innerHTML = `<p class="hint">推荐没加载出来，回书架看看。</p>`;
    return;
  }
  if (S.mag !== mag || !dlg.open) return;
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
  for (const a of $("#end-next").querySelectorAll("a")) a.onclick = () => { track("end_next", { mag: a.dataset.id }); dlg.close(); };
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

// ---------------------------------------------------------------- access summary (admin)
// /api/access/summary: guests added up in one block, then what was read, then accounts and recent 429s
let acReq = 0;  // the newest summary request: a slower older one must not overwrite it
async function openAccess(hours) {
  const body = $("#ac-body"), req = ++acReq;
  if (!$("#acdlg").open) $("#acdlg").showModal();
  for (const b of document.querySelectorAll(".ac-range button")) b.classList.toggle("on", +b.dataset.h === hours);
  body.textContent = "加载中…";
  const behaviour = uapi(`/api/analytics?hours=${hours}`);  // in parallel with the access summary
  behaviour.catch(() => {});
  let s;
  try { s = await uapi(`/api/access/summary?hours=${hours}`); } catch (e) { if (req === acReq) body.textContent = e.message; return; }
  if (req !== acReq) return;
  try { renderAccess(body, s); } catch (e) { body.textContent = "统计数据格式不对，刷新页面再试（" + e.message + "）"; }
  for (const a of body.querySelectorAll("a")) a.onclick = () => $("#acdlg").close();
  const bh = $("#ac-behaviour");
  bh.textContent = "";
  let b;
  try { b = await behaviour; } catch (e) { if (req === acReq) bh.textContent = e.message; return; }
  if (req !== acReq) return;
  try { renderBehaviour(bh, b); } catch (e) { bh.textContent = "行为数据格式不对（" + e.message + "）"; }
  for (const a of bh.querySelectorAll("a")) a.onclick = () => $("#acdlg").close();
}
// 行为 (maglens/analytics.py): where people drop off, how long they read, which features they use
function renderBehaviour(el, b) {
  const n = x => Number(x || 0).toLocaleString(), f = b.funnel;
  const share = (a, of) => of ? Math.round(100 * a / of) + "%" : "—";  // (pct() elsewhere returns a number)
  const step = (v, k) => `<div class="bh-step"><b>${n(v)}</b><span>${k}</span><i>${share(v, f.people)}</i></div>`;
  const split = (d, names) => {
    const all = Object.values(d || {}).reduce((x, y) => x + y, 0);
    return Object.entries(d || {}).sort((x, y) => y[1] - x[1])
      .map(([k, v]) => `${esc(names[k] ?? k)} ${share(v, all)}`).join(" · ") || "—";
  };
  const u = b.uses, t = b.time;
  const mags = Object.entries(b.mags).sort((x, y) => y[1].readers - x[1].readers);
  // where readers stopped: their deepest page, in ten slices of the issue
  const bars = m => {
    const slots = Array(10).fill(0), total = m.pages || Math.max(1, ...m.deepest);
    for (const d of m.deepest) slots[Math.min(9, Math.floor(10 * (d - 1) / total))]++;
    const top = Math.max(1, ...slots);
    return `<span class="bh-bars" title="读者停在哪一段（每格是全本的十分之一）">${slots.map(c =>
      `<i style="height:${Math.round(100 * c / top)}%"></i>`).join("")}</span>`;
  };
  const magName = m => m.series ? `${seriesName(m)} ${issueName(m)}` : m.title;
  el.innerHTML = `
    <h3>行为</h3>
    <p class="hint">读者和游客在阅读页做了什么（不记管理员）。百分比都是相对「来了」的人数。</p>
    <div class="bh-funnel">${step(f.people, `人来了（游客 ${n(f.guests)}）`)}${step(f.opened, "打开了一本")}
      ${step(f.read5, "读了 5 页以上")}${step(f.finished, "翻到最后")}${step(f.returned, "隔天又来")}</div>
    <div class="bh-line">每次读 <b>${n(t.median_minutes)}</b> 分钟 · 每页停 <b>${n(t.median_page_seconds)}</b> 秒 ·
      每次 <b>${n(t.median_pages)}</b> 页（中位数，共 ${n(t.sessions)} 次）</div>
    <h3>每本读到哪</h3>
    ${mags.length ? `<div class="ac-table">${mags.map(([id, m]) => `<div class="ac-row">
      <a href="#/m/${encodeURIComponent(id)}" class="ac-name">${esc(magName(m))}</a>
      <span>${n(m.readers)} 人 · 读完 ${share(m.finished, m.readers)} · 一般读到第 ${n(m.median_deepest)}${m.pages ? ` / ${m.pages}` : ""} 页</span>
      ${bars(m)}</div>`).join("")}</div>` : `<div class="empty">还没有数据。</div>`}
    <h3>怎么读的</h3>
    <div class="bh-line">设备：${split(b.settings.device, { phone: "手机", desktop: "电脑" })}</div>
    <div class="bh-line">浏览器：${split(b.settings.browser, { wechat: "微信", xhs: "小红书", safari: "Safari", chrome: "Chrome", edge: "Edge", firefox: "Firefox", other: "其他" })}</div>
    <div class="bh-line">译文模式：${split(b.settings.mode, { zh: "中文", bi: "对照", ja: "原文" })} · 手机点读：${split(b.settings.tap, { sheet: "抽屉", bubble: "气泡" })}</div>
    <div class="bh-line">字号：${split(b.settings.fs, { 0: "小", 1: "中", 2: "大", 3: "特大" })} · 主屏幕 App：${split(b.settings.app, { true: "是", false: "否" })}</div>
    <div class="bh-line">翻页：滑动 ${n(b.turns.swipe)} · 按钮 ${n(b.turns.button)} · 键盘 ${n(b.turns.key)} 次</div>
    <div class="bh-line">用过的人：换模式 ${n(u.mode)} · 点读开关 ${n(u.tap)} · 字号 ${n(u.fs)} · 打开目录 ${n(u.toc_open)}（跳转 ${n(u.toc_jump)}） ·
      书架贴纸 ${n(u.chip)} · 读完后「接着看」${n(u.end_next)} · 写了「想看」${n(u.wish)} · 点了「解锁全部」${n(u.unlock)} · 接着去注册 ${n(u.unlock_join)} · 关掉「在浏览器打开」提示 ${n(u.inapp_close)}</div>`;
}
function renderAccess(body, s) {
  const g = s.guests, n = x => Number(x || 0).toLocaleString();
  const when = t => { const d = t ? new Date(t) : null; return d && !isNaN(d) ? d.toLocaleString() : "—"; };
  const stat = (v, k) => `<div class="ac-stat"><b>${n(v)}</b><span>${k}</span></div>`;
  const table = rows => `<div class="ac-table">${rows.join("")}</div>`;
  const mags = Object.entries(s.mags).sort((a, b) => b[1].views - a[1].views);
  const users = Object.entries(s.users).sort((a, b) => b[1].views - a[1].views);
  const magName = m => m.series ? `${seriesName(m)} ${issueName(m)}` : m.title;
  body.innerHTML = `
    <h3>游客</h3>
    <div class="ac-stats">${stat(g.arrived, "次点「先随便看看」")}${stat(g.people, "位游客")}${stat(g.views, "页浏览")}${stat(g.ips, "个 IP")}${stat(g.limited, "次被限速")}</div>
    <h3>看了什么</h3>
    ${mags.length ? table(mags.map(([id, m]) => `<div class="ac-row">
      ${m.open ? `<a href="#/m/${encodeURIComponent(id)}" class="ac-name">${esc(magName(m))}</a>`
        : `<span class="ac-name">${esc(magName(m))}</span>`}
      <span>${n(m.views)} 页</span><span>${n(m.readers)} 人</span></div>`)) : `<div class="empty">还没有人看。</div>`}
    <h3>账号</h3>
    ${users.length ? table(users.map(([name, u]) => `<div class="ac-row">
      <span class="ac-name">${esc(name)}</span><span>${n(u.views)} 页</span><span>${n(u.ips)} 个 IP</span>
      <span class="ac-when">${esc(when(u.last_seen))}${u.limited ? ` · 限速 ${n(u.limited)} 次` : ""}</span></div>`))
      : `<div class="empty">没有账号来看过。</div>`}
    ${s.recent_limited.length ? `<h3>最近被限速</h3>` + table(s.recent_limited.map(e => `<div class="ac-row">
      <span class="ac-name">${esc(String(e.user))}</span>
      <span>${esc(String(e.event).replace("limited:", ""))}</span><span>${esc(String(e.ip))}</span>
      <span class="ac-when">${esc(when(e.time))}</span></div>`)) : ""}`;
}
for (const b of document.querySelectorAll(".ac-range button")) b.onclick = () => openAccess(+b.dataset.h);

// ---------------------------------------------------------------- region select
function bindSelect(pg) {
  const ov = $(".ov", pg), n = +pg.dataset.page;
  let start = null, box = null;
  ov.addEventListener("mousedown", e => {
    if (!S.selecting) return;
    e.preventDefault();
    const r = ov.getBoundingClientRect();
    start = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
    box = document.createElement("div"); box.className = "sel"; ov.appendChild(box);
  });
  window.addEventListener("mousemove", e => {
    if (!start) return;
    const r = ov.getBoundingClientRect();
    const x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
    const [x0, x1] = [start[0], x].sort((a, b) => a - b), [y0, y1] = [start[1], y].sort((a, b) => a - b);
    Object.assign(box.style, { left: x0 * 100 + "%", top: y0 * 100 + "%", width: (x1 - x0) * 100 + "%", height: (y1 - y0) * 100 + "%" });
    box.dataset.bbox = JSON.stringify([x0, y0, x1, y1]);
  });
  window.addEventListener("mouseup", async () => {
    if (!start) return;
    start = null;
    const bbox = box.dataset.bbox && JSON.parse(box.dataset.bbox);
    if (!bbox || (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) < 0.002) { box.remove(); return; }
    $("#status").textContent = "正在识别框选区域…";
    try {
      const r = await api(`/api/mag/${S.mag.id}/page/${n}/region`, { method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ bbox }) });
      $("#status").textContent = `框选区域新增 ${r.added} 段`;
      setSelecting(false); loadPage(n);
    } catch (e) { $("#status").textContent = "框选识别失败：" + e.message; }
    box.remove();
  });
}

// ---------------------------------------------------------------- thumbs
function buildThumbs() {
  const st = S.mag.statuses || {};
  $("#thumbs").innerHTML = S.order.map(i =>
    `<img loading="lazy" data-page="${i}" class="${st[i] === "done" ? "done" : ""}" src="/api/mag/${S.mag.id}/page/${i}.png?w=360" title="P.${i + 1}">`).join("");
  $("#thumbs").onclick = e => { const p = e.target.dataset?.page; if (p) location.hash = `#/m/${S.mag.id}/${+p + 1}`; };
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
$("#mode").onclick = e => { if (e.target.dataset.mode) { S.mode = e.target.dataset.mode; store.set("mode", S.mode); syncToolButtons(); track("mode", { to: S.mode }); } };
$("#btn-spread").onclick = () => {      // 自动 -> 全部 -> 关 -> 自动
  S.spread = { auto: "all", all: "off", off: "auto" }[S.spread]; store.set("spreads", S.spread); render();
};
$("#btn-dir").onclick = () => { S.rtl = !S.rtl; store.set("rtl", S.rtl); render(); };
$("#btn-boxes").onclick = () => { S.boxes = !S.boxes; render(); };
$("#btn-select").onclick = () => setSelecting(!S.selecting);
$("#btn-tap").onclick = () => { S.tap = S.tap === "bubble" ? "sheet" : "bubble"; store.set("tap", S.tap); closeBubble(); syncToolButtons(); track("tap", { to: S.tap }); };
$("#btn-retry").onclick = () => visiblePages().forEach(retry);
// per-page retry buttons in the panel (no inline onclick: the CSP forbids inline handlers)
$("#panel").addEventListener("click", e => { const b = e.target.closest(".retry-page"); if (b) retry(+b.dataset.page); });
window.retry = async n => { await api(`/api/mag/${S.mag.id}/page/${n}/retranslate`, { method: "POST" }); loadPage(n); };
$("#prev").onclick = () => go(S.rtl ? 1 : -1, "button");
$("#next").onclick = () => go(S.rtl ? -1 : 1, "button");
$("#pageinput").onchange = e => { location.hash = `#/m/${S.mag.id}/${clampPage(+e.target.value - 1) + 1}`; };
document.addEventListener("keydown", e => {
  if ($("#reader").hidden || ["INPUT", "TEXTAREA"].includes(e.target.tagName) || document.querySelector("dialog[open]")) return;
  if (e.key === "ArrowLeft") go(S.rtl ? 1 : -1, "key");
  else if (e.key === "ArrowRight") go(S.rtl ? -1 : 1, "key");
  else if (e.key === "s") $("#btn-spread").click();
  else if (e.key === "b" && isAdmin()) $("#btn-boxes").click();
  else if (e.key === "r" && canTranslate()) $("#btn-select").click();
  else if (e.key === "Escape") setSelecting(false);
  else if (e.key === "+" || e.key === "=") setZoom(zoomNow() * 1.25);
  else if (e.key === "-" || e.key === "_") setZoom(zoomNow() / 1.25);
  else if (e.key === "0") setZoom(1);
  else if (["1", "2", "3", "4"].includes(e.key)) { if (!spreadOn()) setFit(["page", "width", "height", "fill"][+e.key - 1]); }  // (no fit to choose for a spread)
});
// resizable divider
$("#divider").onmousedown = e => {
  e.preventDefault();
  const move = ev => { const w = Math.min(0.8, Math.max(0.3, ev.clientX / innerWidth)); $("#left").style.flex = `0 0 ${w * 100}%`; $("#right").style.flex = "1 1 0"; fitPages(); };
  const up = () => { removeEventListener("mousemove", move); removeEventListener("mouseup", up); };
  addEventListener("mousemove", move); addEventListener("mouseup", up);
};

// ---------------------------------------------------------------- glossary
let gloss = [];
$("#btn-gloss").onclick = async () => {
  const r = await api(`/api/glossary/${encodeURIComponent(S.mag.series)}`);
  gloss = r.terms; $("#gloss-series").textContent = S.mag.series; $("#gloss-filter").value = "";
  drawGloss(); $("#gloss").showModal();
};
function drawGloss() {
  const f = $("#gloss-filter").value.trim();
  $("#gloss-table").innerHTML = gloss.map((t, i) => (!f || t.ja.includes(f) || t.zh.includes(f)) ? `
    <div class="gr ${t.locked ? "locked" : ""}" data-i="${i}">
      <input value="${esc(t.ja)}" data-k="ja" placeholder="日文"><input value="${esc(t.zh)}" data-k="zh" placeholder="中文">
      <select data-k="kind">${["brand", "shop", "place", "person", "column", "product", "other"].map(k => `<option ${k === t.kind ? "selected" : ""}>${k}</option>`).join("")}</select>
      <button type="button" data-del="${i}">×</button>
    </div>` : "").join("") || `<div class="empty">还没有术语。翻译几页后会自动出现。</div>`;
}
$("#gloss-filter").oninput = drawGloss;
$("#gloss-table").oninput = e => { const row = e.target.closest(".gr"); const t = gloss[row.dataset.i]; t[e.target.dataset.k] = e.target.value; t.locked = 1; };
$("#gloss-table").onclick = e => { if (e.target.dataset.del) { gloss.splice(+e.target.dataset.del, 1); drawGloss(); } };
$("#gloss-add").onclick = () => { gloss.unshift({ ja: "", zh: "", kind: "other", locked: 1 }); $("#gloss-filter").value = ""; drawGloss(); $("#gloss-table input").focus(); };
$("#gloss-save").onclick = async () => {
  await api(`/api/glossary/${encodeURIComponent(S.mag.series)}`, { method: "PUT",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ terms: gloss }) });
  $("#gloss").close(); $("#status").textContent = "术语表已保存（之后翻译的页面生效；已翻的页可点「重译」）";
};

// ---------------------------------------------------------------- accounts (admin)
const U = { list: [], mags: [], confirm: null };
const ROLE_ZH = { reader: "读者", admin: "管理员" };
// like api(), but surfaces the server's error message (e.g. "账号已存在") instead of just the status
async function uapi(p, method = "GET", body) {
  const r = await fetch(p, { method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401) { location.href = "/login.html"; throw new Error("login required"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : `出错了（${r.status}）`);
  return j;
}
function genPassword() {
  const abc = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789";  // no 0/O, 1/l/I
  const b = crypto.getRandomValues(new Uint8Array(12));
  return Array.from(b, x => abc[x % abc.length]).join("");
}
function umsg(html, err = false) { const m = $("#users-msg"); m.innerHTML = html; m.classList.toggle("err", err); }
function showSecret(name, pw, what) {
  umsg(`${what}<b>${esc(name)}</b> 的密码：<code class="secret">${esc(pw)}</code>
    <button type="button" id="u-copy">复制账号和密码</button>`);
  $("#u-copy").onclick = async () => {
    try { await navigator.clipboard.writeText(`${location.origin}\n用户名：${name}\n密码：${pw}`); $("#u-copy").textContent = "已复制"; }
    catch { $("#u-copy").textContent = "复制失败，请手动选中"; }
  };
}
async function openUsers() {
  U.confirm = null; umsg(""); imsg("");
  $("#ua-name").value = ""; $("#ua-pass").value = ""; $("#ua-role").value = "reader"; $("#ua-mags").disabled = false;
  $("#users").showModal();
  try { setUsers(await uapi("/api/users")); fillScope($("#ua-mags"), null); drawUsers(); }
  catch (e) { umsg(esc(e.message), true); }
}
function setUsers(j) {
  U.list = j.users; U.mags = (j.magazines || []).slice().sort(byIssue);
  $("#ua-guest").checked = !!j.guest;
  $("#inv-box").hidden = !j.signup;   // sign-up switched off on this server (config [signup]): no codes to manage
  U.invites = j.invites || []; drawInvites();
}
// Invite codes: how many places, until when, what the accounts made with it may open, and who signed up.
// The code itself is what goes into a 小红书 note; the link (login page, sign-up form, code filled in) is
// for places where a link can be tapped.
const inviteLink = code => `${location.origin}/login.html#invite=${encodeURIComponent(code)}`;
function drawInvites() {
  const day = t => new Date(t * 1000).toLocaleDateString();
  $("#inv-list").innerHTML = U.invites.length ? U.invites.map(i => `
    <div class="inv-row${i.open ? "" : " off"}" data-code="${esc(i.code)}">
      <code class="inv-code">${esc(i.code)}</code>
      <span>${esc(i.state)} · ${i.used.length} / ${i.max} 人 · 到 ${esc(day(i.expires))} · ${i.trial ? "试读" : "全部杂志"}</span>
      ${i.note ? `<span class="inv-note">${esc(i.note)}</span>` : ""}
      <span class="grow"></span>
      <button type="button" data-act="code">复制邀请码</button>
      <button type="button" data-act="link">复制链接</button>
      <button type="button" data-act="${i.disabled ? "enable" : "disable"}">${i.disabled ? "启用" : "停用"}</button>
      ${i.used.length ? `<div class="inv-who">注册的人：${i.used.map(esc).join("、")}</div>` : ""}
    </div>`).join("") : `<div class="inv-none">还没有邀请码。</div>`;
}
$("#inv-add").onclick = async () => {
  try {
    const j = await uapi("/api/invites", "POST", { max: parseInt($("#inv-max").value, 10) || 0, days: parseInt($("#inv-days").value, 10) || 0,
      note: $("#inv-note").value, trial: $("#inv-scope").value === "trial", code: $("#inv-code").value });
    setUsers(j);
    $("#inv-note").value = $("#inv-code").value = "";
    imsg(`已生成邀请码 <code class="secret">${esc(j.new)}</code>，现在就能用它注册`);
  } catch (err) { imsg(esc(err.message), true); }
};
// invite messages next to the invite list (the dialog may be scrolled down here)
function imsg(html, err = false) { const m = $("#inv-msg"); m.innerHTML = html; m.classList.toggle("err", err); }
for (const id of ["#inv-max", "#inv-days", "#inv-code", "#inv-note"])  // Enter makes the code, not the dialog's 关闭
  $(id).onkeydown = e => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;   // not the Enter that picks a word while typing Chinese
    e.preventDefault(); $("#inv-add").click();
  };
$("#inv-list").onclick = async e => {
  const act = e.target.dataset.act, code = e.target.closest(".inv-row")?.dataset.code;
  if (!act || !code) return;
  if (act === "code" || act === "link") {
    const text = act === "code" ? code : inviteLink(code), what = act === "code" ? "邀请码" : "链接";
    try { await navigator.clipboard.writeText(text); imsg(`已复制 <b>${esc(code)}</b> 的${what}`); }
    catch { imsg(`复制失败，${what}是：${esc(text)}`, true); }
    return;
  }
  try {
    setUsers(await uapi(`/api/invites/${encodeURIComponent(code)}`, "POST", { disabled: act === "disable" }));
    imsg(act === "disable" ? `已停用 <b>${esc(code)}</b>，已经注册的账号不受影响` : `已启用 <b>${esc(code)}</b>`);
  } catch (err) { imsg(esc(err.message), true); }
};
$("#ua-guest").onchange = async e => {
  const on = e.target.checked;
  try {
    setUsers(await uapi("/api/guest/settings", "POST", { enabled: on }));
    umsg(on ? "已开放游客访问：登录页会出现「先随便看看」" : "已关闭游客访问，游客会被退出");
  } catch (err) { e.target.checked = !on; umsg(esc(err.message), true); }
};
// what a reader may open: "" = every issue, "trial" = the newest few issues of each magazine (public trial
// account, follows new issues), else one issue id (several ids only come from the CLI)
const TRIAL_LABEL = "试读：每种最新几期";
function scopeOptions(mags, trial) {
  const opts = [["", "全部杂志"], ["trial", TRIAL_LABEL], ...U.mags.map(m => [m.id, `仅 ${seriesName(m)} ${issueName(m)}`])];
  let v = trial ? "trial" : mags == null ? "" : mags.length === 1 ? mags[0] : "multi";
  if (v !== "" && !opts.some(o => o[0] === v)) v = "multi";  // several issues, or one not on the shelf
  if (v === "multi") opts.push(["multi", mags.length ? `已限定 ${mags.length} 期` : "已限定（无可看）"]);
  return opts.map(([k, t]) => `<option value="${esc(k)}" ${k === v ? "selected" : ""}>${esc(t)}</option>`).join("");
}
function fillScope(sel, mags) { sel.innerHTML = scopeOptions(mags, false); }
const scopeBody = v => v === "trial" ? { mags: null, trial: true } : { mags: v ? [v] : null, trial: false };
function drawUsers() {
  const me = ME.user?.name;
  $("#users-table").innerHTML = U.list.map(u => {
    const self = u.name === me, c = U.confirm === u.name;
    return `<div class="ur" data-name="${esc(u.name)}">
      <span class="un">${esc(u.name)}${self ? ' <small>（你）</small>' : ""}</span>
      <select data-act="role" ${self ? "disabled title='不能取消自己的管理员身份'" : ""}>
        ${Object.entries(ROLE_ZH).map(([k, v]) => `<option value="${k}" ${k === u.role ? "selected" : ""}>${v}</option>`).join("")}
      </select>
      <select data-act="mags" title="这个账号能看哪些杂志" ${u.role === "admin" ? "disabled" : ""}>
        ${u.role === "admin" ? `<option>全部杂志</option>` : scopeOptions(u.mags, u.trial)}
      </select>
      <button type="button" data-act="reset">重置密码</button>
      <button type="button" data-act="del" class="${c ? "danger" : ""}" ${self ? "disabled title='不能删除自己'" : ""}>${c ? "确认删除" : "删除"}</button>
    </div>`;
  }).join("") || `<div class="empty">还没有账号。</div>`;
}
$("#users-table").onchange = async e => {
  const act = e.target.dataset.act, name = e.target.closest(".ur")?.dataset.name, v = e.target.value;
  try {
    if (act === "role") {
      setUsers(await uapi(`/api/users/${encodeURIComponent(name)}/role`, "POST", { role: v }));
      drawUsers(); umsg(`已把 <b>${esc(name)}</b> 改成${ROLE_ZH[v]}`);
    } else if (act === "mags" && v !== "multi") {
      setUsers(await uapi(`/api/users/${encodeURIComponent(name)}/mags`, "POST", scopeBody(v)));
      drawUsers(); umsg(`<b>${esc(name)}</b> 现在可以看：${esc(e.target.selectedOptions[0].text.replace(/^仅 /, ""))}`);
    }
  } catch (err) { drawUsers(); umsg(esc(err.message), true); }
};
$("#users-table").onclick = async e => {
  const act = e.target.dataset.act; if (!act || act === "role" || act === "mags") return;
  const name = e.target.closest(".ur").dataset.name;
  try {
    if (act === "reset") {
      const pw = genPassword();
      setUsers(await uapi(`/api/users/${encodeURIComponent(name)}/password`, "POST", { password: pw }));
      U.confirm = null; drawUsers(); showSecret(name, pw, "已重置，");
    } else if (act === "del") {
      if (U.confirm !== name) { U.confirm = name; drawUsers(); umsg(`再点一次「确认删除」删除 <b>${esc(name)}</b>`); return; }
      setUsers(await uapi(`/api/users/${encodeURIComponent(name)}`, "DELETE"));
      U.confirm = null; drawUsers(); umsg(`已删除 <b>${esc(name)}</b>`);
    }
  } catch (err) { U.confirm = null; drawUsers(); umsg(esc(err.message), true); }
};
$("#ua-role").onchange = () => { $("#ua-mags").disabled = $("#ua-role").value === "admin"; };
$("#ua-gen").onclick = () => { $("#ua-pass").value = genPassword(); };
$("#ua-add").onclick = async () => {
  const name = $("#ua-name").value.trim(), pw = $("#ua-pass").value || genPassword(), role = $("#ua-role").value;
  const scope = role === "admin" ? "" : $("#ua-mags").value;
  if (!name) { umsg("请填写用户名", true); $("#ua-name").focus(); return; }
  try {
    setUsers(await uapi("/api/users", "POST", { name, password: pw, role, ...scopeBody(scope) }));
    U.confirm = null; drawUsers(); showSecret(name, pw, `已创建${ROLE_ZH[role]}，`);
    $("#ua-name").value = ""; $("#ua-pass").value = "";
  } catch (err) { umsg(esc(err.message), true); }
};
$("#ua-name").onkeydown = $("#ua-pass").onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); $("#ua-add").click(); } };

// ---------------------------------------------------------------- progress + magazine switcher
const P = { last: null };
const cardLine = m => `${seriesName(m)} · ` + (isAdmin()
  ? (!m.available ? `已翻译 ${m.done}/${m.pages}` : `${m.pages} 页`) + (m.cost ? ` · $${m.cost.toFixed(2)}` : "")
  : (m.available ? `${m.pages} 页` : "即将上线"));
const pct = (a, b) => b ? (100 * a / b) : 0;
// newest issue first: 'popeye2026.11' / 'POPEYE 2026.08' / '2026年 06月号'; undated (Special) last
const issueKey = t => { const m = t.match(/(20\d\d)\D{0,3}?(\d{1,2})(?!\d)/); return m ? +m[1] * 100 + +m[2] : 0; };
// undated issues numbered like "BRUTUS No.1061": newest number first; specials with neither go last
const issueNo = t => { const m = t.match(/\bNo\.?\s*(\d+)/i); return m ? +m[1] : 0; };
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
  let p;
  try { p = await api("/api/progress"); }
  catch {
    // no list of issues yet: at least name the open one (plain text) instead of leaving the bar blank
    if (!P.last && !P.failed) { P.failed = true; if (S.mag && !$("#reader").hidden) fillMagSelect(); }
    return setTimeout(pollProgress, 10000);
  }
  const prev = P.last; P.last = p;
  if (!isAdmin()) {
    $("#progress").hidden = true; document.documentElement.classList.remove("has-progress");
    if (S.mag && !$("#reader").hidden && document.activeElement?.id !== "magsel") fillMagSelect();
    return setTimeout(pollProgress, 60000);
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
      parts.push(r.pause_reason === "login"
        ? `<span class="paused">已暂停：Claude Code 登录过期，重新登录后自动继续</span>`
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
  setTimeout(pollProgress, live ? 4000 : 15000);
}

(async () => {
  try { const me = await api("/api/me"); if (me.auth && !me.user) { location.href = "/login.html"; return; } setUser(me.user, me.auth, me.model); ME.signup = !!me.signup_all; } catch {}
  route();
  pollProgress();
})();

// ---------------------------------------------------------------- tokyo dispatch ("日潮速报")
const NEWS = { issues: [], current: null, gallery: [], lbIdx: -1, lbStep: 1, filter: "all",
               imgWait: 0, imgLater: new Set(), imgTimer: 0, imgRounds: 0 };   // pictures that did not load: newsPhotoFailed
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

function renderShelfNewsBanner(issues) {
  const el = $("#news-banner");
  if (!el) return;
  if (!issues.length) { el.innerHTML = ""; return; }
  const top = issues[0];
  const lead = (top.trends || []).map(t => t.lead || t.text).filter(Boolean).slice(0, 2).join(" · ");
  const cover = top.cover ? `<img alt="" src="${newsImgUrl(top.date, top.cover)}">` : "";
  el.innerHTML = `<a class="ndisp" href="#/news/${esc(top.date)}">
    <span class="sticker" aria-hidden="true">ソクホウ!</span>
    ${cover}
    <span class="info">
      <span class="k">日潮速报 · 最新一期（共 ${issues.length} 期）</span>
      <span class="ttl">${esc(fmtNewsDate(top.date))} · ${top.item_count} 篇精选</span>
      ${lead ? `<span class="sub">${esc(lead)}</span>` : ""}
    </span>
    <span class="go">看本期速报 →</span>
  </a>`;
}

async function openNews(reqDate) {
  $("#shelf").hidden = true; $("#reader").hidden = true; $("#tools").hidden = true; $("#news").hidden = false;
  $("#bar").classList.remove("reading");
  $("#status").textContent = "";
  setTopNav("news");
  flushPos();
  dwellEnd();
  closeNewsLightbox();

  const body = $("#news-body"), head = $("#news-head"), arch = $("#news-archive");
  body.innerHTML = `<div class="empty"><div class="spinner"></div>加载中…</div>`;
  head.innerHTML = ""; arch.innerHTML = "";

  let listResp;
  try { listResp = await api("/api/news"); }
  catch (e) {
    body.innerHTML = `<div class="empty">暂时无法加载日潮速报（${esc(String(e.status || e.message))}）</div>`;
    return;
  }
  if (listResp.user !== undefined) setUser(listResp.user, listResp.auth);
  const issues = NEWS.issues = listResp.issues || [];
  if (!issues.length) {
    body.innerHTML = `<div class="empty">还没有发布日潮速报。<br>本机生成并同步后会自动出现在这里。</div>`;
    return;
  }
  const target = (reqDate && issues.some(i => i.date === reqDate)) ? reqDate : issues[0].date;
  let issue;
  try { issue = await api(`/api/news/${encodeURIComponent(target)}`); }
  catch (e) {
    if (e.status === 429) { slowDown(e.retry); body.innerHTML = `<div class="empty">稍等几秒再刷新</div>`; return; }
    body.innerHTML = `<div class="empty">没有找到这一期速报。</div>`;
    return;
  }
  NEWS.current = issue;
  renderNewsIssue(issue, issues);
  $("#news").scrollTop = 0;
}

function renderNewsIssue(issue, issues) {
  NEWS.gallery = [];
  NEWS.imgLater.clear(); NEWS.imgRounds = 0;   // what was waiting to be asked about belonged to the issue before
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
      <span class="nh-sub">日潮速报 · ${secs.length} 个栏目 · ${issue.item_count} 篇精选 · 点击图片全屏看高清原图</span>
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
    <div class="narch-head">往期速报（${issues.length} 期）</div>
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
function openNewsLightbox(idx, step = 1) {
  const all = NEWS.gallery, n = all.length, shown = all.filter(g => !g.gone);
  if (!shown.length) return closeNewsLightbox();
  idx = (idx % n + n) % n;
  while (all[idx].gone) idx = (idx + step + n) % n;
  NEWS.lbIdx = idx;
  NEWS.lbStep = step;
  const g = all[idx];
  $("#nlb-img").src = g.src;
  $("#nlb-img").alt = g.title;
  $("#nlb-count").textContent = `${shown.indexOf(g) + 1} / ${shown.length}`;
  $("#nlb-title").textContent = g.title;
  const lk = $("#nlb-link");
  if (g.url) { lk.href = g.url; lk.hidden = false; } else lk.hidden = true;
  $("#news-lb").hidden = false;
}
function closeNewsLightbox() {
  const lb = $("#news-lb");
  if (lb) lb.hidden = true;
  NEWS.lbIdx = -1;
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
    for (const i of again) newsPhotoFailed(i);
  }, Math.max(0, NEWS.imgWait - Date.now()) + 500);
}
const newsFrame = idx => document.querySelector(`#news-body .nphoto[data-lb-idx="${idx}"]`);
const newsLbShows = idx => !$("#news-lb").hidden && NEWS.lbIdx === idx;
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
  else if (!$("#news-lb").hidden && all[NEWS.lbIdx]) {                      // one fewer to count while another is on show
    const shown = all.filter(x => !x.gone);
    $("#nlb-count").textContent = `${shown.indexOf(all[NEWS.lbIdx]) + 1} / ${shown.length}`;
  }
}
$("#news-body").addEventListener("error", e => {   // error does not bubble: caught on the way down
  const ph = e.target.tagName === "IMG" && e.target.closest(".nphoto[data-lb-idx]");
  if (ph) newsPhotoFailed(+ph.dataset.lbIdx);
}, true);
$("#nlb-img").addEventListener("error", () => {
  const g = NEWS.gallery[NEWS.lbIdx];   // only when it is the picture now on show that failed, not one already left
  if (!$("#news-lb").hidden && g && $("#nlb-img").src === new URL(g.src, location.href).href) newsPhotoFailed(NEWS.lbIdx);
});
$("#nlb-close").addEventListener("click", closeNewsLightbox);
$("#nlb-prev").addEventListener("click", () => openNewsLightbox(NEWS.lbIdx - 1, -1));
$("#nlb-next").addEventListener("click", () => openNewsLightbox(NEWS.lbIdx + 1));
$("#news-lb").addEventListener("click", e => { if (e.target === $("#news-lb")) closeNewsLightbox(); });
document.addEventListener("keydown", e => {
  if ($("#news-lb").hidden) return;
  if (e.key === "Escape") closeNewsLightbox();
  else if (e.key === "ArrowLeft") openNewsLightbox(NEWS.lbIdx - 1, -1);
  else if (e.key === "ArrowRight") openNewsLightbox(NEWS.lbIdx + 1);
});
// Touch swipe inside lightbox on phones
(() => {
  const lb = $("#news-lb");
  let x0 = null;
  lb.addEventListener("touchstart", e => { if (e.touches.length === 1) x0 = e.touches[0].clientX; }, { passive: true });
  lb.addEventListener("touchend", e => {
    if (x0 === null || !e.changedTouches.length) return;
    const dx = e.changedTouches[0].clientX - x0; x0 = null;
    if (Math.abs(dx) > 48) openNewsLightbox(NEWS.lbIdx + (dx < 0 ? 1 : -1), dx < 0 ? 1 : -1);
  }, { passive: true });
})();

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
