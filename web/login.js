// Login form. Kept out of login.html so the Content-Security-Policy can forbid inline scripts.
"use strict";
const $id = id => document.getElementById(id);
const f = $id("f"), err = $id("err");
// already logged in with an account: straight to the shelf (or back to the admin page, #next=admin). Not a
// guest (here to log in properly, or to sign up), and not someone who came to sign up while on an account
// that is handed around (the public trial: the server marks it "shared"): they are getting one of their own.
// me.signup: there is an invite code that can still be used, so the way to sign up is shown.
fetch("/api/me").then(r => r.json()).then(me => {
  const u = me.user, handedAround = !!(u && u.shared);
  if (startedSetup) {   // a set-your-password link works whoever is logged in here: say whose place it takes
    if (setupToken && u && !u.guest) $id("setup-hint").textContent += `（这台设备现在登录的是 ${u.name}，设好后会换成新账号。）`;
    return;
  }
  if (u && !u.guest && !(signup && handedAround)) return location.replace(home());
  signupOpen = !!me.signup; $id("mode").hidden = !(signupOpen || signup);
}).catch(() => {});
// guest mode (switched on by the admin): come in without an account, with trial rights
let guestOpen = false;
fetch("/api/guest").then(r => r.json()).then(g => { guestOpen = g.enabled; $id("guest").hidden = !guestOpen || signup || startedSetup; }).catch(() => {});
$id("guest-go").onclick = async e => {
  err.textContent = ""; e.target.disabled = true;
  try {
    const r = await fetch("/api/guest", { method: "POST", headers: { "X-MagLens": "guest" } });
    if (r.ok) return location.replace("/");
    const detail = (await r.json().catch(() => ({}))).detail;
    err.textContent = typeof detail === "string" ? detail : "进不去（" + r.status + "）";
  } catch { err.textContent = "连不上服务器"; }
  e.target.disabled = false;
};
// Sign up with an invite code. login.html#signup opens the form this way (the guests' 解锁全部 links here);
// login.html#invite=CODE also fills the code in. In the part after "#", so the code is not sent to the
// server with the page request and does not end up in its logs.
let signup = false, signupOpen = false;
function setMode(on) {
  signup = on; err.textContent = "";
  $id("code-row").hidden = $id("pw-hint").hidden = !on;
  $id("guest").hidden = on || !guestOpen;  // here to sign up: not 「先随便看看」
  $id("code").required = on;
  $id("pw").autocomplete = on ? "new-password" : "current-password";
  $id("go").textContent = on ? "注册并登录" : "登录";
  $id("mode").textContent = on ? "已经有账号？登录" : "有邀请码？注册";
  $id("mode").hidden = !(on || signupOpen);
  document.title = on ? "MagLens 注册" : "MagLens 登录";
}
$id("mode").onclick = () => { setMode(!signup); (signup ? $id("code") : $id("name")).focus(); };
const hash = new URLSearchParams(location.hash.slice(1));
// sent here from an admin page while logged out (server: /login.html#next=admin): go back there afterwards
const home = () => hash.get("next") === "admin" ? "/admin.html" : "/";
// login.html#setup=<token>: the one-time link the admin sends for a new account or a reset. Its owner sets the
// password here (nobody else ever sees it). The token is after "#", so it never goes to the server in a page
// request or into a log; it goes in the POST body, with the header that says it comes from this page.
let setupToken = hash.get("setup") || "";
const startedSetup = !!setupToken;
const SETUP_HEADERS = { "Content-Type": "application/json", "X-MagLens": "setup" };
if (setupToken) {
  $id("setup-hint").hidden = false; $id("mode").hidden = true;
  $id("name").readOnly = true; $id("name").required = false; $id("name").placeholder = "…";
  $id("pw").autocomplete = "new-password";
  $id("go").textContent = "设好密码，登录"; $id("go").disabled = true;
  document.title = "MagLens 设置密码";
  fetch("/api/setup/check", { method: "POST", headers: SETUP_HEADERS, body: JSON.stringify({ token: setupToken }) })
    .then(async r => {
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "这个链接打不开（" + r.status + "）");
      $id("name").value = j.name; $id("go").disabled = false; $id("pw").focus();
    })
    .catch(e => { leaveSetup(); err.textContent = (e.message || "连不上服务器") + "。设过密码的话，直接登录就行。"; });
}
// a link that can't be used (used already, expired, replaced): back to the plain login form, which still works
function leaveSetup() {
  setupToken = "";
  $id("setup-hint").hidden = true; $id("mode").hidden = !signupOpen;
  $id("name").readOnly = false; $id("name").required = true; $id("name").placeholder = "";
  $id("pw").autocomplete = "current-password";
  $id("go").textContent = "登录"; $id("go").disabled = false;
  document.title = "MagLens 登录";
  $id("name").focus();
}
if (!setupToken && (hash.has("signup") || hash.has("invite"))) {
  setMode(true);
  $id("code").value = hash.get("invite") || "";
  ($id("code").value ? $id("name") : $id("code")).focus();
}

f.onsubmit = async e => {
  e.preventDefault(); err.textContent = "";
  const btn = $id("go"); btn.disabled = true;
  if (setupToken) {
    try {
      const r = await fetch("/api/setup", { method: "POST", headers: SETUP_HEADERS,
        body: JSON.stringify({ token: setupToken, password: $id("pw").value }) });
      if (r.ok) return location.replace("/");   // (replace: the link doesn't stay in this tab's history)
      const detail = (await r.json().catch(() => ({}))).detail;
      err.textContent = typeof detail === "string" ? detail : "没设成（" + r.status + "）";
    } catch { err.textContent = "连不上服务器"; }
    btn.disabled = false;
    return;
  }
  const body = { name: $id("name").value.trim(), password: $id("pw").value };
  try {
    const r = signup
      ? await fetch("/api/register", { method: "POST", headers: { "Content-Type": "application/json", "X-MagLens": "register" },
          body: JSON.stringify({ ...body, code: $id("code").value }) })
      : await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (r.ok) return location.replace(signup ? "/" : home());
    const detail = (await r.json().catch(() => ({}))).detail;
    err.textContent = typeof detail === "string" ? detail : (signup ? "注册失败（" : "登录失败（") + r.status + "）";
  } catch { err.textContent = "连不上服务器"; }
  btn.disabled = false;
};
