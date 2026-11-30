// Login form. Kept out of login.html so the Content-Security-Policy can forbid inline scripts.
"use strict";
const $id = id => document.getElementById(id);
const f = $id("f"), err = $id("err");
// already logged in with an account: straight to the shelf. Not a guest (here to log in properly, or to
// sign up), and not someone who came to sign up while on an account that is handed around (the public
// trial: same rule as the server's handed_around): they are getting one of their own.
// me.signup: there is an invite code that can still be used, so the way to sign up is shown.
fetch("/api/me").then(r => r.json()).then(me => {
  const u = me.user, handedAround = u && u.role !== "admin" && !u.guest && !u.own && (u.mags != null || !!u.trial);
  if (u && !u.guest && !(signup && handedAround)) return location.replace("/");
  signupOpen = !!me.signup; $id("mode").hidden = !(signupOpen || signup);
}).catch(() => {});
// guest mode (switched on by the admin): come in without an account, with trial rights
let guestOpen = false;
fetch("/api/guest").then(r => r.json()).then(g => { guestOpen = g.enabled; $id("guest").hidden = !guestOpen || signup; }).catch(() => {});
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
if (hash.has("signup") || hash.has("invite")) {
  setMode(true);
  $id("code").value = hash.get("invite") || "";
  ($id("code").value ? $id("name") : $id("code")).focus();
}

f.onsubmit = async e => {
  e.preventDefault(); err.textContent = "";
  const btn = $id("go"); btn.disabled = true;
  const body = { name: $id("name").value.trim(), password: $id("pw").value };
  try {
    const r = signup
      ? await fetch("/api/register", { method: "POST", headers: { "Content-Type": "application/json", "X-MagLens": "register" },
          body: JSON.stringify({ ...body, code: $id("code").value }) })
      : await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (r.ok) return location.replace("/");
    const detail = (await r.json().catch(() => ({}))).detail;
    err.textContent = typeof detail === "string" ? detail : (signup ? "注册失败（" : "登录失败（") + r.status + "）";
  } catch { err.textContent = "连不上服务器"; }
  btn.disabled = false;
};
