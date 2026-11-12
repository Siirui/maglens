// Login form. Kept out of login.html so the Content-Security-Policy can forbid inline scripts.
"use strict";
const $id = id => document.getElementById(id);
const f = $id("f"), err = $id("err");
// already logged in with an account: straight to the shelf (a guest may be here to log in properly)
fetch("/api/me").then(r => r.json()).then(me => { if (me.user && !me.user.guest) location.replace("/"); }).catch(() => {});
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
// sign up with an invite code (login.html?invite=CODE opens this with the code filled in)
let signup = false;
function setMode(on) {
  signup = on; err.textContent = "";
  $id("code-row").hidden = $id("pw-hint").hidden = !on;
  $id("guest").hidden = on || !guestOpen;  // came with an invite: sign up, not 「先随便看看」
  $id("code").required = on;
  $id("pw").autocomplete = on ? "new-password" : "current-password";
  $id("go").textContent = on ? "注册并登录" : "登录";
  $id("mode").textContent = on ? "已经有账号？登录" : "有邀请码？注册";
}
$id("mode").onclick = () => { setMode(!signup); (signup ? $id("code") : $id("name")).focus(); };
const invite = new URLSearchParams(location.search).get("invite");
if (invite) { setMode(true); $id("code").value = invite; }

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
