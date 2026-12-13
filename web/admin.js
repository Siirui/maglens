// The admin's own pages: 用户 (accounts, invite codes, guests) and 数据 (who came, what they read, how).
// admin.html, this file and admin.css are served to admins only (server.py ADMIN_ONLY); readers never get them.
// Passwords never pass through here: a new account or a reset comes back as a one-time link for its owner.
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = x => Number(x || 0).toLocaleString();

// like app.js uapi(): the server's own message (e.g. 「账号已存在」) instead of just a status
async function api(p, method = "GET", body) {
  // X-MagLens: admin — the server takes account changes only with it (no other site can send it)
  const r = await fetch(p, { method, headers: { "X-MagLens": "admin", ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401) { location.href = "/login.html#next=admin"; throw new Error("请先登录"); }   // and back here
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : `出错了（${r.status}）`);
  return j;
}
function say(el, text, err = false) { el.textContent = text; el.classList.toggle("err", err); }

// issue names, as on the shelf (same rules as web/app.js and maglens/library.py; no lookbehind: Safari < 16.4)
const issueKey = t => { const m = t.match(/(20\d\d)(?:年\s*|[-._/\s])?(0?[1-9]|1[0-2])(?!\d)/); return m ? +m[1] * 100 + +m[2] : 0; };
const issueNo = t => { const m = t.match(/(?:^|[^A-Za-z])No\.?\s*(\d+)/i); return m ? +m[1] : 0; };
const byIssue = (a, b) => issueKey(b.title) - issueKey(a.title) || issueNo(b.title) - issueNo(a.title)
  || a.title.localeCompare(b.title);
const seriesName = m => (/^\d/.test(m.series || "") ? m.series : (m.series || "").toUpperCase()) || "杂志";
function issueName(m) {
  const k = issueKey(m.title);
  if (k) return `${Math.floor(k / 100)}年${k % 100}月号`;
  const s = (m.series || "").toLowerCase(), t = m.title.trim();
  return (s && t.toLowerCase().startsWith(s) ? t.slice(s.length).trim() : "") || t;
}
const magName = m => m.series ? `${seriesName(m)} ${issueName(m)}` : m.title;

// times: "3 小时前" for what just happened, a date for the rest
function ago(ms) {
  if (!ms) return "—";
  const s = (Date.now() - ms) / 1000;
  if (s < 90) return "刚刚";
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.round(s / 3600)} 小时前`;
  if (s < 2 * 86400) return "昨天";
  if (s < 30 * 86400) return `${Math.floor(s / 86400)} 天前`;
  return day(ms);
}
function day(ms) {
  const d = new Date(ms), y = d.getFullYear() !== new Date().getFullYear() ? `${d.getFullYear()}年` : "";
  return `${y}${d.getMonth() + 1}月${d.getDate()}日`;
}

// ---------------------------------------------------------------- pages
function route() {
  const tab = location.hash === "#data" ? "data" : "users";
  for (const a of document.querySelectorAll("#topnav a")) a.classList.toggle("on", a.dataset.tab === tab);
  $("#v-users").hidden = tab !== "users";
  $("#v-data").hidden = tab !== "data";
  document.title = (tab === "data" ? "数据" : "用户") + " · MagLens";
  if (tab === "users" && !U.loaded) loadUsers();
  if (tab === "data" && !D.loaded) loadData(D.hours);
}
window.addEventListener("hashchange", route);

// ================================================================ 用户
// U.act: per account, from the access log (slower, fetched once): last_seen, views (this week), joined
const U = { list: [], act: {}, actOk: false, actErr: "", mags: [], invites: [], me: "", loaded: false, open: new Set(), confirm: null, shown: 100,
  editWhen: null, when: null, linkFor: "" };   // the invite code whose 改有效期 form is open, and what is typed in it
const ROLE_ZH = { reader: "读者", admin: "管理员" };
const PAGE = 100;   // rows drawn at a time

async function loadUsers() {
  U.loaded = true;
  try {
    const me = await api("/api/me");
    U.me = me.user?.name || "";
    setUsers(await api("/api/users"));
  } catch (e) { U.loaded = false; $("#u-list").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  try { U.act = (await api("/api/users/activity")).users || {}; U.actOk = true; U.actErr = ""; drawUsers(); }
  catch (e) { U.actOk = false; U.actErr = e.message || "未知错误"; drawUsers(); }
}
function setUsers(j) {
  U.list = j.users || [];
  U.mags = (j.magazines || []).slice().sort(byIssue);
  U.invites = j.invites || [];
  $("#u-guest").checked = !!j.guest;
  $("#inv-box").hidden = !j.signup;   // sign-up switched off on this server (config [signup]): no codes to manage
  if (!$("#un-scope").options.length) $("#un-scope").innerHTML = scopeOptions(null, false);
  drawUsers(); drawInvites();
}

const act = u => U.act[u.name] || {};
const seenAt = u => Date.parse(act(u).last_seen) || 0;
const joinedAt = u => (u.created ? u.created * 1000 : Date.parse(act(u).joined)) || 0;
const weekViews = u => act(u).views || 0;
const alive = name => !String(name).endsWith("（已删除）");
const magLabel = id => { const m = U.mags.find(x => x.id === id); return m ? magName(m) : ""; };
const scopeText = u => u.role === "admin" ? "全部" : u.trial ? "试读" : u.mags == null ? "全部杂志"
  : u.mags.length === 1 ? (magLabel(u.mags[0]) || "限定 1 期") : `限定 ${u.mags.length} 期`;
const fromText = u => u.invite ? `邀请码 ${u.invite}` : "管理员建";

const FILTERS = {
  all: [() => true, "全部"],
  admin: [u => u.role === "admin", "管理员"],
  everything: [u => u.role === "reader" && !u.trial && u.mags == null, "能看全部杂志"],
  trial: [u => u.role === "reader" && !!u.trial, "试读"],
  limited: [u => u.role === "reader" && u.mags != null, "限定某几期"],
  pending: [u => !!u.pending, "还没设密码"],
  quiet: [u => !weekViews(u), "这周没读过"],
};
function filterOf(v) {
  if (v.startsWith("inv:")) { const code = v.slice(4); return u => u.invite === code; }
  return (FILTERS[v] || FILTERS.all)[0];
}
function drawFilter() {
  const sel = $("#u-filter"), was = sel.value || "all";
  const opts = Object.entries(FILTERS).filter(([k]) => k !== "quiet" || U.actOk)   // needs the activity data
    .map(([k, [f, label]]) => [k, `${label} ${U.list.filter(f).length}`])
    .filter(([k, label]) => k === "all" || k === was || !label.endsWith(" 0"));
  for (const i of U.invites) opts.push(["inv:" + i.code, `邀请码 ${i.code} · ${i.used.filter(alive).length} 人`]);
  sel.innerHTML = opts.map(([k, t]) => `<option value="${esc(k)}">${esc(t)}</option>`).join("");
  sel.value = opts.some(o => o[0] === was) ? was : "all";
}
const SORTS = {
  seen: (a, b) => seenAt(b) - seenAt(a) || joinedAt(b) - joinedAt(a),
  new: (a, b) => joinedAt(b) - joinedAt(a) || seenAt(b) - seenAt(a),
  views: (a, b) => weekViews(b) - weekViews(a) || seenAt(b) - seenAt(a),
  name: () => 0,
};
function visibleUsers() {
  const q = $("#u-q").value.trim().normalize("NFKC").toLowerCase(), f = filterOf($("#u-filter").value || "all");
  const sort = SORTS[$("#u-sort").value] || SORTS.seen;
  return U.list.filter(u => f(u) && (!q || u.name.normalize("NFKC").toLowerCase().includes(q)))
    .sort((a, b) => sort(a, b) || a.name.localeCompare(b.name, "zh"));
}
function drawSummary() {
  const n = U.list.length, seen = U.list.filter(u => weekViews(u)).length, pend = U.list.filter(u => u.pending).length;
  $("#u-sum").textContent = `共 ${n} 个账号` + (Object.keys(U.act).length ? ` · 这周来读过 ${seen} 人` : "")
    + (pend ? ` · ${pend} 个还没设密码` : "")
    + (U.actErr ? ` · 活动数据没取到（${U.actErr}），最近来过和这周的数先不显示` : "");
}
function drawUsers() {
  drawSummary(); drawFilter();
  const list = visibleUsers(), shown = list.slice(0, U.shown);
  const head = `<div class="u-head" aria-hidden="true"><span>用户名</span><span>可看</span><span>来源</span><span>最近来过</span><span>这周</span></div>`;
  $("#u-list").innerHTML = list.length ? head + shown.map(userRow).join("")
    : `<div class="empty">${U.list.length ? "没有符合条件的账号。" : "还没有账号。"}</div>`;
  const more = list.length - shown.length;
  $("#u-more").hidden = more <= 0;
  $("#u-more").textContent = `再显示 ${Math.min(more, PAGE)} 个（还有 ${more} 个）`;
}
function userRow(u) {
  const self = u.name === U.me, adm = u.role === "admin", c = U.confirm;
  const tags = (self ? `<i class="tag me">你</i>` : "") + (adm ? `<i class="tag adm">管理员</i>` : "")
    + (u.shared ? `<i class="tag shared">公用</i>` : "") + (u.pending ? `<i class="tag pend">没设密码</i>` : "");
  const linkLeft = u.link_expires ? u.link_expires * 1000 - Date.now() : 0;
  const pend = !u.pending ? "" : linkLeft > 0
    ? `<p class="u-pend">还没设密码：链接 ${esc(day(u.link_expires * 1000))}前有效。链接只在生成时显示一次，找不到了就点「重新生成链接」（旧链接作废）。</p>`
    : `<p class="u-pend">还没设密码，链接已经过期：点「重新生成链接」再发一次。</p>`;
  const resetLabel = c === `reset:${u.name}` ? (u.pending ? "确认：旧链接作废" : "确认：旧密码作废，对方退出")
    : u.pending ? "重新生成链接" : "重置密码";
  return `<details class="ur${u.pending ? " pending" : ""}" data-name="${esc(u.name)}"${U.open.has(u.name) ? " open" : ""}>
    <summary>
      <span class="u-name"><b>${esc(u.name)}</b>${tags}</span>
      <span class="u-scope">${esc(scopeText(u))}</span>
      <span class="u-from">${esc(fromText(u))}</span>
      <span class="u-seen" title="${seenAt(u) ? esc(new Date(seenAt(u)).toLocaleString()) : ""}">${esc(ago(seenAt(u)))}</span>
      <span class="u-views">${weekViews(u) ? `${num(weekViews(u))} 页` : "—"}</span>
    </summary>
    <div class="u-detail">
      <p class="u-facts">加入：${joinedAt(u) ? esc(day(joinedAt(u))) : "—"} · ${esc(fromText(u))} · 最近来过：${esc(ago(seenAt(u)))} · 这周读了 ${num(weekViews(u))} 页</p>
      ${pend}
      <div class="u-acts">
        <label>可看 <select data-act="mags" ${adm ? "disabled" : ""}>${adm ? `<option>全部杂志</option>` : scopeOptions(u.mags, u.trial)}</select></label>
        <label>角色 <select data-act="role" ${self ? "disabled title='不能取消自己的管理员身份'" : ""}>
          ${Object.entries(ROLE_ZH).map(([k, v]) => `<option value="${k}"${k === u.role ? " selected" : ""}>${v}</option>`).join("")}</select></label>
        ${adm || u.invite ? "" : `<label title="密码公开发出去、很多人一起用：阅读进度存在各自的浏览器，不能改密码，输错不锁账号"><input type="checkbox" data-act="shared"${u.shared ? " checked" : ""}> 公用账号</label>`}
        <span class="grow"></span>
        ${self ? `<span class="u-self">自己的密码：书架右上角点自己的名字修改</span>`
          : `<button type="button" data-act="reset" class="${c === `reset:${u.name}` ? "warn" : ""}">${resetLabel}</button>
             <button type="button" data-act="del" class="${c === `del:${u.name}` ? "danger" : ""}">${c === `del:${u.name}` ? "确认删除" : "删除"}</button>`}
      </div>
    </div>
  </details>`;
}
// what a reader may open: "" = every issue, "trial" = the newest few issues of each magazine (follows new
// issues), else one issue id (several ids only come from the command line)
function scopeOptions(mags, trial) {
  const opts = [["", "全部杂志"], ["trial", "试读：每种最新几期"], ...U.mags.map(m => [m.id, `仅 ${magName(m)}`])];
  let v = trial ? "trial" : mags == null ? "" : mags.length === 1 ? mags[0] : "multi";
  if (v !== "" && !opts.some(o => o[0] === v)) v = "multi";
  if (v === "multi") opts.push(["multi", mags.length ? `已限定 ${mags.length} 期` : "已限定（无可看）"]);
  return opts.map(([k, t]) => `<option value="${esc(k)}"${k === v ? " selected" : ""}>${esc(t)}</option>`).join("");
}
const scopeBody = v => v === "trial" ? { mags: null, trial: true } : { mags: v ? [v] : null, trial: false };
const userPath = name => `/api/users/${encodeURIComponent(name)}`;

// one pending second click on the whole page (a row's 删除 / 重置, or a code's 改成…): both lists show it
function redraw() { drawUsers(); drawInvites(); }
for (const id of ["#u-q", "#u-filter", "#u-sort"])
  $(id).addEventListener(id === "#u-q" ? "input" : "change", () => { U.shown = PAGE; U.confirm = null; redraw(); });
$("#u-more").onclick = () => { U.shown += PAGE; drawUsers(); };
// remember which row is open, so redrawing after a change keeps it open ("toggle" doesn't bubble: capture it)
$("#u-list").addEventListener("toggle", e => {
  const d = e.target.closest?.("details.ur");
  if (!d) return;
  if (d.open) U.open.add(d.dataset.name); else U.open.delete(d.dataset.name);
}, true);
$("#u-list").addEventListener("change", async e => {
  const what = e.target.dataset.act, name = e.target.closest(".ur")?.dataset.name, v = e.target.value;
  if (!name || !what) return;
  if (U.confirm) { U.confirm = null; redraw(); }
  try {
    if (what === "role") {
      setUsers(await api(`${userPath(name)}/role`, "POST", { role: v }));
      say($("#u-msg"), `已把 ${name} 改成${ROLE_ZH[v]}`);
    } else if (what === "shared") {
      setUsers(await api(`${userPath(name)}/shared`, "POST", { shared: e.target.checked }));
      say($("#u-msg"), e.target.checked ? `${name} 现在是公用账号` : `${name} 现在是一个人的账号`);
    } else if (what === "mags" && v !== "multi") {
      setUsers(await api(`${userPath(name)}/mags`, "POST", scopeBody(v)));
      say($("#u-msg"), `${name} 现在可以看：${e.target.selectedOptions[0].text.replace(/^仅 /, "")}`);
    }
  } catch (err) { redraw(); say($("#u-msg"), err.message, true); }
});
$("#u-list").addEventListener("click", async e => {
  const b = e.target.closest("button[data-act]"), name = b?.closest(".ur")?.dataset.name;
  if (!b || !name || b.disabled) return;
  const key = `${b.dataset.act}:${name}`;
  if (U.confirm !== key) {   // every reset and delete takes a second click
    U.confirm = key; redraw();
    const pending = U.list.find(u => u.name === name)?.pending;
    say($("#u-msg"), b.dataset.act === "del" ? `再点一次「确认删除」删除 ${name}（阅读进度一起删掉）`
      : pending ? `再点一次确认：${name} 之前的链接作废，换一个新的`
      : `再点一次确认：${name} 的旧密码马上作废，各设备都会退出登录`);
    return;
  }
  U.confirm = null;
  b.disabled = true;
  try {
    if (b.dataset.act === "reset") {
      const pending = U.list.find(u => u.name === name)?.pending;
      const j = await api(`${userPath(name)}/password`, "POST");
      setUsers(j); say($("#u-msg"), ""); showLink(j.link, pending ? "again" : "reset");
    } else if (b.dataset.act === "del") {
      const j = await api(userPath(name), "DELETE");
      U.open.delete(name);
      if (U.linkFor === name) { $("#u-link").hidden = true; $("#u-link").innerHTML = ""; U.linkFor = ""; }
      setUsers(j);
      say($("#u-msg"), `已删除 ${name}`);
    }
  } catch (err) { redraw(); say($("#u-msg"), err.message, true); }
  finally { b.disabled = false; }
});

// the one-time link: shown once, here, and gone once dismissed (auth.json keeps only its hash)
// how: "new" account, a "reset" password, or "again" (a new link for an account that never set one)
function showLink(link, how) {
  const url = `${location.origin}/login.html#setup=${encodeURIComponent(link.token)}`;
  const text = `MagLens 账号\n用户名：${link.name}\n打开这个链接设置密码（${link.days} 天内有效，只能用一次）：\n${url}`;
  const card = $("#u-link");
  U.linkFor = link.name;
  card.innerHTML = `
    <span class="u-link-tag">只显示这一次</span>
    <h2>${{ new: "已建好", reset: "已重置", again: "新链接" }[how]}：${esc(link.name)}</h2>
    <p>把下面的链接发给对方，对方打开后自己设密码，你看不到。${link.days} 天内有效，只能用一次${how === "reset"
      ? "；对方的旧密码已经作废，各设备上的登录也都退出了" : how === "again" ? "；之前发的链接作废了" : ""}。</p>
    <code class="u-url">${esc(url)}</code>
    <div class="row"><button type="button" class="primary" data-do="copy">复制（含用户名）</button>
      <span class="grow"></span><button type="button" data-do="done">发好了</button></div>`;
  card.hidden = false;
  card.onclick = async e => {
    const what = e.target.dataset.do;
    if (what === "done") { card.hidden = true; card.innerHTML = ""; U.linkFor = ""; return; }
    if (what !== "copy") return;
    try { await navigator.clipboard.writeText(text); e.target.textContent = "已复制"; }
    catch { getSelection().selectAllChildren($(".u-url", card)); e.target.textContent = "复制不了，已选中链接，请手动复制"; }
  };
  card.scrollIntoView({ block: "center", behavior: "smooth" });
}

// new account: a name and what it may open; no password field at all
$("#u-new-open").onclick = () => { $("#u-new").hidden = false; $("#un-name").focus(); };
$("#un-cancel").onclick = () => { $("#u-new").hidden = true; say($("#un-msg"), ""); };
$("#un-role").onchange = () => {
  const adm = $("#un-role").value === "admin";
  $("#un-scope").disabled = $("#un-shared").disabled = adm;
  if (adm) $("#un-shared").checked = false;
  unHint();
};
// picking 试读 / one issue: if the password is going to be posted, it should be a 公用 account
function unHint() {
  const limited = $("#un-role").value === "reader" && $("#un-scope").value !== "";
  $("#un-shared-hint").hidden = !$("#un-shared").checked;
  $("#un-limit-hint").hidden = !limited || $("#un-shared").checked;
}
$("#un-shared").onchange = $("#un-scope").onchange = unHint;
$("#un-add").onclick = async () => {
  const name = $("#un-name").value.trim(), role = $("#un-role").value;
  const scope = role === "admin" ? "" : $("#un-scope").value;
  if (!name) { say($("#un-msg"), "请填写用户名", true); $("#un-name").focus(); return; }
  const btn = $("#un-add"); btn.disabled = true;
  try {
    const shared = role === "reader" && $("#un-shared").checked;
    const j = await api("/api/users", "POST", { name, role, shared, ...scopeBody(scope) });
    $("#un-name").value = ""; $("#un-shared").checked = false; unHint();
    say($("#un-msg"), ""); $("#u-new").hidden = true;
    // the new row is drawn and open: not filtered out, and not past the rows drawn so far
    U.open.add(name); U.list = j.users;
    if (!visibleUsers().some(u => u.name === name)) { $("#u-q").value = ""; $("#u-filter").value = "all"; }
    U.shown = Math.max(U.shown, visibleUsers().findIndex(u => u.name === name) + 1);
    setUsers(j); showLink(j.link, "new");
  } catch (err) { say($("#un-msg"), err.message, true); }
  btn.disabled = false;
};
$("#un-name").onkeydown = e => {
  if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;   // not the Enter that picks a Chinese word
  e.preventDefault(); $("#un-add").click();
};

$("#u-guest").onchange = async e => {
  const on = e.target.checked;
  try {
    setUsers(await api("/api/guest/settings", "POST", { enabled: on }));
    say($("#u-msg"), on ? "已开放游客访问：登录页会出现「先随便看看」" : "已关闭游客访问，游客都已退出");
  } catch (err) { e.target.checked = !on; say($("#u-msg"), err.message, true); }
};

// ---------------------------------------------------------------- invite codes
// The code itself goes into a 小红书 note; the link (sign-up form with the code filled in) is for places where
// a link can be tapped. 「看这批人」 filters the list above; 「改成试读 / 全部杂志」 changes a whole batch at once.
const inviteLink = code => `${location.origin}/login.html#invite=${encodeURIComponent(code)}`;
function drawInvites() {
  $("#inv-list").innerHTML = U.invites.length ? U.invites.map(i => {
    // who the button changes: readers from this code who still have what it gave (hand-changed ones stay)
    const people = U.list.filter(u => u.invite === i.code && u.role === "reader" && !u.by_hand && !!u.trial === !!i.trial
      && u.mags == null).length;
    const to = i.trial ? "全部杂志" : "试读", c = U.confirm === `scope:${i.code}`;
    return `<div class="inv-row${i.open ? "" : " off"}" data-code="${esc(i.code)}">
      <code class="inv-code">${esc(i.code)}</code>
      <span class="inv-state">${esc(i.state)}</span>
      <span>${i.used.length} / ${i.max} 人 · ${i.expires == null ? "不限期" : `到 ${esc(day(i.expires * 1000))}`} · ${i.trial ? "试读" : "全部杂志"}</span>
      ${i.note ? `<span class="inv-note">${esc(i.note)}</span>` : ""}
      <span class="grow"></span>
      <span class="inv-acts">
        <button type="button" data-act="code">复制码</button>
        <button type="button" data-act="link">复制链接</button>
        ${i.used.some(alive) ? `<button type="button" data-act="who">看这批人</button>` : ""}
        <button type="button" data-act="scope" class="${c ? "warn" : ""}">${c ? `确认：${people} 人和以后注册的都改成${to}` : `改成${to}`}</button>
        <button type="button" data-act="when">改有效期</button>
        <button type="button" data-act="${i.disabled ? "enable" : "disable"}">${i.disabled ? "启用" : "停用"}</button>
      </span>
      ${U.editWhen === i.code ? whenForm(i) : ""}
    </div>`;
  }).join("") : `<div class="inv-none">还没有邀请码。</div>`;
}
// a code's 改有效期 form: starts at what the code has now (days left, or 不限期); what the admin types is kept in
// U.when, so redrawing the list (another action, a confirm) doesn't put it back
function whenForm(i) {
  const left = i.expires == null ? 14 : Math.min(365, Math.max(1, Math.ceil((i.expires * 1000 - Date.now()) / 864e5)));
  const w = U.when || { days: left, forever: i.expires == null };
  return `<span class="inv-when">从现在起 <input type="number" min="1" max="365" data-in="days" value="${esc(w.days)}"${w.forever ? " disabled" : ""}> 天
    <label><input type="checkbox" data-in="forever"${w.forever ? " checked" : ""}> 不限期</label>
    <button type="button" data-act="when-save" class="primary">保存</button><button type="button" data-act="when-cancel">取消</button>
    <small>名额和已经注册的人都不变</small></span>`;
}
$("#inv-add").onclick = async () => {
  const btn = $("#inv-add");
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const j = await api("/api/invites", "POST", { max: parseInt($("#inv-max").value, 10) || 0,
      days: $("#inv-forever").checked ? null : parseInt($("#inv-days").value, 10) || 0, note: $("#inv-note").value,
      trial: $("#inv-scope").value === "trial", code: $("#inv-code").value });
    setUsers(j);
    $("#inv-note").value = $("#inv-code").value = "";
    say($("#inv-msg"), `已生成邀请码 ${j.new}，现在就能用它注册`);
  } catch (err) { say($("#inv-msg"), err.message, true); }
  finally { btn.disabled = false; }
};
// 不限期 greys the days box out; also at load (a browser may bring the tick back on reload without a change event)
$("#inv-forever").onchange = () => { $("#inv-days").disabled = $("#inv-forever").checked; };
$("#inv-forever").onchange();
// a code's 改有效期 form: keep what is typed (U.when), grey the days out under 不限期, Enter saves
$("#inv-list").addEventListener("input", e => {
  const row = e.target.closest(".inv-row");
  if (!e.target.dataset.in || !row) return;
  U.when = { days: $("[data-in=days]", row).value, forever: $("[data-in=forever]", row).checked };
  $("[data-in=days]", row).disabled = U.when.forever;
});
$("#inv-list").addEventListener("keydown", e => {
  if (e.target.dataset.in !== "days" || e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
  e.preventDefault(); $("[data-act=when-save]", e.target.closest(".inv-row")).click();
});
for (const id of ["#inv-max", "#inv-days", "#inv-code", "#inv-note"])
  $(id).onkeydown = e => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    e.preventDefault(); $("#inv-add").click();
  };
$("#inv-list").onclick = async e => {
  const b = e.target.closest("button[data-act]"), code = b?.closest(".inv-row")?.dataset.code;
  if (!b || !code || b.disabled) return;
  const what = b.dataset.act, inv = U.invites.find(i => i.code === code);
  if (what === "code" || what === "link") {
    const text = what === "code" ? code : inviteLink(code), label = what === "code" ? "邀请码" : "链接";
    try { await navigator.clipboard.writeText(text); say($("#inv-msg"), `已复制 ${code} 的${label}`); }
    catch { say($("#inv-msg"), `复制失败，${label}是：${text}`, true); }
    return;
  }
  if (what === "when" || what === "when-cancel") {   // the small form under the row: N more days, or no end date
    U.editWhen = what === "when" && U.editWhen !== code ? code : null; U.when = null; drawInvites();
    return;
  }
  if (what === "when-save") {
    const row = b.closest(".inv-row"), forever = $("[data-in=forever]", row).checked;
    b.disabled = true;
    try {
      setUsers(await api(`/api/invites/${encodeURIComponent(code)}/expiry`, "POST",
        { days: forever ? null : parseInt($("[data-in=days]", row).value, 10) || 0 }));
      U.editWhen = null; U.when = null; drawInvites();
      const inv2 = U.invites.find(i => i.code === code);
      say($("#inv-msg"), forever ? `${code} 现在不限期：名额用完或者停用才失效`
        : inv2?.expires ? `${code} 现在到 ${day(inv2.expires * 1000)} 为止` : `${code} 的有效期改好了`);
    } catch (err) { say($("#inv-msg"), err.message, true); }
    finally { b.disabled = false; }
    return;
  }
  if (what === "who") {
    $("#u-filter").value = "inv:" + code; $("#u-q").value = ""; U.shown = PAGE; U.confirm = null; redraw();
    $("#u-filter").scrollIntoView({ block: "center", behavior: "smooth" });
    return;
  }
  if (what === "scope" && U.confirm !== `scope:${code}`) {
    U.confirm = `scope:${code}`; redraw();
    say($("#inv-msg"), "再点一次确认。以后想改回来，再点一次这个按钮就行");
    return;
  }
  if (U.confirm) { U.confirm = null; drawUsers(); }
  b.disabled = true;
  try {
    if (what === "scope") {
      const j = await api(`/api/invites/${encodeURIComponent(code)}/scope`, "POST", { trial: !inv.trial });
      setUsers(j);
      say($("#inv-msg"), j.same ? `${code} 本来就是${inv.trial ? "全部杂志" : "试读"}，没有改动`
        : `已把 ${j.changed.length} 个账号改成${inv.trial ? "全部杂志" : "试读"}，以后用 ${code} 注册的也一样`
        + (j.kept.length ? `。单独改过的 ${j.kept.length} 个没动：${j.kept.join("、")}` : ""));
    } else {
      setUsers(await api(`/api/invites/${encodeURIComponent(code)}`, "POST", { disabled: what === "disable" }));
      say($("#inv-msg"), what === "disable" ? `已停用 ${code}，已经注册的账号不受影响` : `已启用 ${code}`);
    }
  } catch (err) { redraw(); say($("#inv-msg"), err.message, true); }
  finally { b.disabled = false; }
};

// ================================================================ 数据
// /api/access/summary (page views, accounts, sign-ups, 429s) and /api/analytics (what readers do), side by side
const D = { hours: 24, req: 0, loaded: false, allUsers: false };
async function loadData(hours) {
  if (hours !== D.hours) D.allUsers = false;
  D.hours = hours; D.loaded = true;
  const req = ++D.req, body = $("#d-body");
  for (const b of document.querySelectorAll(".d-range button")) b.classList.toggle("on", +b.dataset.h === hours);
  body.classList.add("loading");
  const [s, b] = await Promise.allSettled([api(`/api/access/summary?hours=${hours}`), api(`/api/analytics?hours=${hours}`)]);
  if (req !== D.req) return;
  body.classList.remove("loading");
  D.s = s; D.b = b;
  if (s.status === "rejected" && b.status === "rejected") D.loaded = false;   // nothing came: try again next time
  drawData();
}
function drawData() {
  const s = D.s, b = D.b;
  let html = "";
  try { html += overview(s.value, b.value); } catch (e) { html += `<p class="err">${esc(e.message)}</p>`; }
  try { html += b.value ? behaviour(b.value) : `<p class="err">行为数据：${esc(b.reason?.message)}</p>`; }
  catch (e) { html += `<p class="err">行为数据格式不对（${esc(e.message)}）</p>`; }
  try { html += s.value ? access(s.value) : `<p class="err">访问记录：${esc(s.reason?.message)}</p>`; }
  catch (e) { html += `<p class="err">访问记录格式不对（${esc(e.message)}）</p>`; }
  $("#d-body").innerHTML = html;
}
for (const b of document.querySelectorAll(".d-range button")) b.onclick = () => loadData(+b.dataset.h);
$("#d-body").addEventListener("click", e => {
  if (e.target.dataset.do === "all-users") { D.allUsers = true; drawData(); }
});

const tile = (v, k, hot) => `<div class="d-tile${hot ? " hot" : ""}"><b>${num(v)}</b><span>${k}</span></div>`;
function overview(s, b) {
  if (!s && !b) return "";
  const views = s ? Object.values(s.users).reduce((a, u) => a + u.views, 0) + s.guests.views : 0;
  const limited = s ? Object.values(s.users).reduce((a, u) => a + u.limited, 0) + s.guests.limited : 0;
  return `<div class="d-tiles">
      ${b ? tile(b.funnel.people, "人来过") : ""}
      ${s ? tile(s.signups?.total, "人新注册", true) + tile(Object.values(s.users).filter(u => u.views).length, "个账号来读") + tile(s.guests.people, "位游客")
          + tile(views, "页浏览") + tile(limited, "次被限速") : ""}
    </div>${s?.since ? `<p class="hint d-since">访问记录从 ${esc(new Date(s.since).toLocaleString())} 开始（更早的没有了），上面的数只算这之后的。</p>` : ""}
    ${s && D.hours >= 168 ? signupBars(s.signups?.days || {}) : ""}`;
}
// sign-ups per Beijing day over the range, oldest on the left
function signupBars(days) {
  const BJ = 8 * 3600e3, nowBj = Date.now() + BJ;
  const todayKey = new Date(nowBj).toISOString().slice(0, 10);
  const startKey = new Date(nowBj - D.hours * 3600e3).toISOString().slice(0, 10);
  const n = Math.round(D.hours / 24), list = [];
  const firstI = days[startKey] ? n : n - 1;  // rolling window can overlap n+1 Beijing calendar days
  for (let i = firstI; i >= 0; i--) {
    const d = new Date(nowBj - i * 86400e3).toISOString().slice(0, 10);
    if (d > todayKey) continue;
    list.push([d, days[d] || 0]);
  }
  const len = list.length, top = Math.max(1, ...list.map(x => x[1]));
  return `<section class="d-sec"><h2>每天注册</h2>
    <div class="d-bars${len > 14 ? " dense" : ""}" role="img" aria-label="每天注册的人数">${list.map(([d, c], i) => `<div class="d-bar" style="--h:${Math.round(100 * c / top)}%" title="${esc(d)}：${c} 人">
      <i></i><em>${c || ""}</em>
      <span>${(len - 1 - i) % Math.ceil(len / 7) === 0 ? esc(`${+d.slice(5, 7)}/${+d.slice(8)}`) : ""}</span></div>`).join("")}</div></section>`;
}
// 行为 (maglens/analytics.py): where people drop off, how long they read, which features they use
function behaviour(b) {
  const f = b.funnel, u = b.uses, t = b.time;
  const share = (a, of) => of ? Math.round(100 * a / of) + "%" : "—";
  const step = (v, k) => `<div class="bh-step"><b>${num(v)}</b><span>${k}</span><i>${share(v, f.people)}</i></div>`;
  const split = (d, names) => {
    const all = Object.values(d || {}).reduce((x, y) => x + y, 0);
    return Object.entries(d || {}).sort((x, y) => y[1] - x[1]).map(([k, v]) => `${esc(names[k] ?? k)} ${share(v, all)}`).join(" · ") || "—";
  };
  const mags = Object.entries(b.mags).sort((x, y) => y[1].readers - x[1].readers);
  const bars = m => {   // where readers stopped: their deepest page, in ten slices of the issue
    const slots = Array(10).fill(0), total = m.pages || Math.max(1, ...m.deepest);
    for (const d of m.deepest) slots[Math.min(9, Math.floor(10 * (d - 1) / total))]++;
    const top = Math.max(1, ...slots);
    return `<span class="bh-bars" title="读者停在哪一段（每格是全本的十分之一）">${slots.map(c =>
      `<i style="height:${Math.round(100 * c / top)}%"></i>`).join("")}</span>`;
  };
  return `<section class="d-sec"><h2>从来到读完</h2>
    <p class="hint">读者和游客在阅读页做了什么。百分比都相对「来了」的人数。</p>
    <div class="bh-funnel">${step(f.people, `人来了（游客 ${num(f.guests)}）`)}${step(f.opened, "打开了一本")}
      ${step(f.read5, "读了 5 页以上")}${step(f.finished, "翻到最后")}${step(f.returned, "隔天又来")}</div>
    <p class="bh-line">每次读 <b>${num(t.median_minutes)}</b> 分钟 · 每页停 <b>${num(t.median_page_seconds)}</b> 秒 ·
      每次 <b>${num(t.median_pages)}</b> 页（中位数，共 ${num(t.sessions)} 次）</p></section>
    <section class="d-sec"><h2>每本读到哪</h2>
    ${mags.length ? `<div class="ac-table">${mags.map(([id, m]) => `<div class="ac-row">
      <a href="/#/m/${encodeURIComponent(id)}" class="ac-name">${esc(magName(m))}</a>
      <span>${num(m.readers)} 人 · 读完 ${share(m.finished, m.readers)} · 一般读到第 ${num(m.median_deepest)}${m.pages ? ` / ${m.pages}` : ""} 页</span>
      ${bars(m)}</div>`).join("")}</div>` : `<div class="empty">还没有数据。</div>`}</section>
    <section class="d-sec"><h2>怎么读的</h2>
    <p class="bh-line">设备：${split(b.settings.device, { phone: "手机", desktop: "电脑" })}</p>
    <p class="bh-line">浏览器：${split(b.settings.browser, { wechat: "微信", xhs: "小红书", safari: "Safari", chrome: "Chrome", edge: "Edge", firefox: "Firefox", other: "其他" })}</p>
    <p class="bh-line">译文模式：${split(b.settings.mode, { zh: "中文", bi: "对照", ja: "原文" })} · 手机点读：${split(b.settings.tap, { sheet: "抽屉", bubble: "气泡" })}</p>
    <p class="bh-line">字号：${split(b.settings.fs, { 0: "小", 1: "中", 2: "大", 3: "特大" })} · 主屏幕 App：${split(b.settings.app, { true: "是", false: "否" })}</p>
    <p class="bh-line">翻页：滑动 ${num(b.turns.swipe)} · 按钮 ${num(b.turns.button)} · 键盘 ${num(b.turns.key)} 次</p>
    <p class="bh-line">用过的人：换模式 ${num(u.mode)} · 点读开关 ${num(u.tap)} · 字号 ${num(u.fs)} · 打开目录 ${num(u.toc_open)}（跳转 ${num(u.toc_jump)}） ·
      书架贴纸 ${num(u.chip)} · 按主题找 ${num(u.topic)} · 读完后「接着看」${num(u.end_next)} · 写了「想看」${num(u.wish)} · 点了「解锁全部」${num(u.unlock)} · 接着去注册 ${num(u.unlock_join)} · 关掉「在浏览器打开」提示 ${num(u.inapp_close)}</p></section>`;
}
// page views per issue and per account, guests added up, the latest 429s
function access(s) {
  const when = t => { const d = t ? new Date(t) : null; return d && !isNaN(d) ? d.toLocaleString() : "—"; };
  const g = s.guests, table = rows => `<div class="ac-table">${rows.join("")}</div>`;
  const mags = Object.entries(s.mags).sort((a, b) => b[1].views - a[1].views);
  const users = Object.entries(s.users).sort((a, b) => b[1].views - a[1].views);
  const TOP = 20, shown = D.allUsers ? users : users.slice(0, TOP);
  return `<section class="d-sec"><h2>看了什么</h2>
    ${mags.length ? table(mags.map(([id, m]) => `<div class="ac-row">
      ${m.open ? `<a href="/#/m/${encodeURIComponent(id)}" class="ac-name">${esc(magName(m))}</a>` : `<span class="ac-name">${esc(magName(m))}</span>`}
      <span>${num(m.views)} 页</span><span>${num(m.readers)} 人</span></div>`)) : `<div class="empty">还没有人看。</div>`}</section>
    <section class="d-sec"><h2>游客</h2>
    <p class="bh-line">点「先随便看看」<b>${num(g.arrived)}</b> 次 · <b>${num(g.people)}</b> 位游客 · <b>${num(g.views)}</b> 页 · ${num(g.ips)} 个 IP${g.limited ? ` · 被限速 ${num(g.limited)} 次` : ""}</p>
    <p class="hint">游客按浏览器区分：清掉 cookie 再来算新的一位。</p></section>
    <section class="d-sec"><h2>账号</h2>
    ${users.length ? table(shown.map(([name, u]) => `<div class="ac-row">
      <span class="ac-name">${esc(name)}</span><span>${num(u.views)} 页</span><span>${num(u.ips)} 个 IP</span>
      <span class="ac-when">${esc(when(u.last_seen))}${u.limited ? ` · 限速 ${num(u.limited)} 次` : ""}</span></div>`))
      + (users.length > shown.length ? `<button type="button" class="u-more" data-do="all-users">显示全部 ${users.length} 个</button>` : "")
      : `<div class="empty">没有账号来看过。</div>`}</section>
    ${s.recent_limited.length ? `<section class="d-sec"><h2>最近被限速</h2>` + table(s.recent_limited.map(e => `<div class="ac-row">
      <span class="ac-name">${esc(String(e.user))}</span>
      <span>${esc(String(e.event).replace("limited:", ""))}</span><span>${esc(String(e.ip))}</span>
      <span class="ac-when">${esc(when(e.time))}</span></div>`)) + `</section>` : ""}`;
}

route();
