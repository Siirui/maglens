// Login form. Kept out of login.html so the Content-Security-Policy can forbid inline scripts.
"use strict";
const f = document.getElementById("f"), err = document.getElementById("err");
// already logged in with an account: straight to the shelf (a guest may be here to log in properly)
fetch("/api/me").then(r => r.json()).then(me => { if (me.user && !me.user.guest) location.replace("/"); }).catch(() => {});
// guest mode (switched on by the admin): come in without an account, with trial rights
fetch("/api/guest").then(r => r.json()).then(g => { document.getElementById("guest").hidden = !g.enabled; }).catch(() => {});
document.getElementById("guest-go").onclick = async e => {
  err.textContent = ""; e.target.disabled = true;
  try {
    const r = await fetch("/api/guest", { method: "POST", headers: { "X-MagLens": "guest" } });
    if (r.ok) return location.replace("/");
    const detail = (await r.json().catch(() => ({}))).detail;
    err.textContent = typeof detail === "string" ? detail : "进不去（" + r.status + "）";
  } catch { err.textContent = "连不上服务器"; }
  e.target.disabled = false;
};
f.onsubmit = async e => {
  e.preventDefault(); err.textContent = "";
  const btn = f.querySelector("button"); btn.disabled = true;
  try {
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: document.getElementById("name").value, password: document.getElementById("pw").value }) });
    if (r.ok) return location.replace("/");
    const detail = (await r.json().catch(() => ({}))).detail;
    err.textContent = typeof detail === "string" ? detail : "登录失败（" + r.status + "）";
  } catch { err.textContent = "连不上服务器"; }
  btn.disabled = false;
};
