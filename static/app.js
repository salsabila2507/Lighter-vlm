/* LIGHTEROPS dashboard */
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  token: localStorage.getItem("xyzd_token") || "",
  address: localStorage.getItem("xyzd_addr") || "",
  markets: [],
  pollTimer: null,
};

const fmtUsd = (v) => {
  const n = Number(v || 0);
  if (Math.abs(n) >= 1000) return "$" + n.toLocaleString(undefined, { maximumFractionDigits: 0 });
  return "$" + n.toFixed(Math.abs(n) < 1 ? 4 : 2);
};
const fmtNum = (v) => {
  const n = Number(v || 0);
  return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
};

/* ── HTTP ─────────────────────────────────────────────── */
async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers["Authorization"] = "Bearer " + state.token;
  const res = await fetch(path, { ...opts, headers });
  let body = null;
  try { body = await res.json(); } catch (_) {}
  if (!res.ok) {
    const detail = body && body.detail ? (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)) : res.statusText;
    throw new Error(detail);
  }
  return body;
}

/* ── toast / msg ──────────────────────────────────────── */
let toastTimer = null;
function toast(text, isErr) {
  const el = $("toast");
  el.textContent = text;
  el.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3500);
}
function setMsg(id, text, isErr) {
  const el = $(id);
  el.textContent = text || "";
  el.className = "msg" + (isErr ? " err" : text ? " ok" : "");
}

/* ── wallet ───────────────────────────────────────────── */
async function connectWallet() {
  if (!window.ethereum) {
    toast("No wallet detected (MetaMask etc). Install an injected wallet.", true);
    return;
  }
  try {
    const accounts = await window.ethereum.request({ method: "eth_requestAccounts" });
    const address = accounts[0];
    const nonce = await api("/v1/auth/nonce", { method: "POST", body: JSON.stringify({ address }) });
    const sig = await window.ethereum.request({
      method: "personal_sign",
      params: [nonce.message, address],
    });
    const login = await api("/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ address, signature: sig }),
    });
    state.token = login.token;
    state.address = address;
    localStorage.setItem("xyzd_token", login.token);
    localStorage.setItem("xyzd_addr", address);
    applyAuth();
    toast("Signed in");
    await Promise.all([loadMarkets(), refreshAll()]);
  } catch (e) {
    toast("Wallet sign-in failed: " + e.message, true);
  }
}

function logout() {
  state.token = "";
  state.address = "";
  localStorage.removeItem("xyzd_token");
  localStorage.removeItem("xyzd_addr");
  applyAuth();
}

function applyAuth() {
  const authed = !!state.token;
  $("btnWallet").classList.toggle("hidden", authed);
  $("btnLogout").classList.toggle("hidden", !authed);
  $("setup").classList.toggle("hidden", !authed);
  $("walletAddr").textContent = state.address ? state.address.slice(0, 6) + "…" + state.address.slice(-4) : "";
  $("connStatus").textContent = authed ? "CONNECTED" : "DISCONNECTED";
  $("connStatus").className = "conn-badge " + (authed ? "ok" : "");
  if (authed && state.pollTimer === null) startPolling();
  if (!authed && state.pollTimer !== null) stopPolling();
}

/* ── data loading ─────────────────────────────────────── */
async function loadMarkets() {
  try {
    const m = await api("/v1/markets");
    state.markets = m;
    const sel = $("selMarket");
    sel.innerHTML = "";
    for (const mk of m) {
      const opt = document.createElement("option");
      opt.value = mk.market_index;
      opt.textContent = mk.symbol + "  (idx " + mk.market_index + ")";
      sel.appendChild(opt);
    }
    if (!sel.value) sel.value = m[0] ? m[0].market_index : "";
  } catch (e) {
    setMsg("sessionMsg", "Failed to load markets: " + e.message, true);
  }
}

async function refreshAll() {
  if (!state.token) return;
  try {
    const [sessions, overall] = await Promise.all([
      api("/v1/sessions"),
      api("/v1/metrics/overall"),
    ]);
    renderSessions(sessions);
    renderOverall(overall);
  } catch (e) {
    if (String(e.message).includes("401") || String(e.message).includes("expired")) {
      logout();
      toast("Session expired — sign in again", true);
    }
  }
}

function renderOverall(o) {
  const pnl = Number(o.net_pnl || 0);
  const kpi = $("kpiPnl");
  kpi.textContent = fmtUsd(pnl);
  kpi.className = "kpi-v " + (pnl > 0 ? "pos" : pnl < 0 ? "neg" : "");
  $("kpiVolume").textContent = fmtUsd(o.volume);
  $("kpiCpm").textContent = fmtNum(o.cpm);
  $("kpiFills").textContent = fmtNum(o.fills);
  const box = $("assetBreakdown");
  box.innerHTML = "";
  const assets = o.assets || [];
  if (!assets.length) { box.innerHTML = '<div class="asset-row"><span class="dim">No activity yet</span></div>'; return; }
  for (const a of assets) {
    const row = document.createElement("div");
    row.className = "asset-row";
    const left = document.createElement("span");
    left.textContent = a.symbol + " · " + a.fills + " fills";
    const right = document.createElement("b");
    right.textContent = fmtUsd(a.volume);
    row.appendChild(left);
    row.appendChild(right);
    box.appendChild(row);
  }
}

function quoteChips(q) {
  const bid = q && q.bid, ask = q && q.ask;
  const b = bid ? fmtNum(bid.price) : "—";
  const a = ask ? fmtNum(ask.price) : "—";
  return '<span class="quote-chip">' + b + " / " + a + "</span>";
}

function renderSessions(list) {
  const tbody = document.querySelector("#sessionTable tbody");
  tbody.innerHTML = "";
  if (!list.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 11;
    td.className = "dim";
    td.textContent = "No sessions yet — create one above.";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }
  for (const s of list) {
    const m = s.metrics || {};
    const tr = document.createElement("tr");
    tr.innerHTML = [
      cell(s.symbol),
      cell(s.preset),
      cell(s.mode === "live" ? "LIVE" : "demo"),
      cell('<span class="status ' + esc(s.status) + '">' + esc(s.status.replace("_", " ")) + "</span>"),
      cell(quoteChips(m.quotes)),
      cell(posCell(m.position)),
      cellNum(m.fill_count),
      cellNum(fmtUsd(m.volume)),
      cellNum(pnlCell(m.net_pnl)),
      cellNum(fmtNum(m.cpm)),
      cell(actions(s)),
    ].join("");
    tbody.appendChild(tr);
  }
}

function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
const cell = (inner) => "<td>" + inner + "</td>";
const cellNum = (inner) => '<td class="num">' + inner + "</td>";

function posCell(p) {
  const n = Number(p || 0);
  if (n === 0) return "0";
  return '<span class="pos ' + (n > 0 ? "long" : "short") + '">' + (n > 0 ? "+" : "") + n.toFixed(4) + "</span>";
}
function pnlCell(v) {
  const n = Number(v || 0);
  const cls = n > 0 ? ' style="color:var(--green)"' : n < 0 ? ' style="color:var(--red)"' : "";
  return '<span' + cls + ">" + fmtUsd(n) + "</span>";
}

function actions(s) {
  const running = s.status === "RUNNING" || s.status === "STARTING" || s.status === "RISK_PAUSED";
  const btn = running
    ? '<button class="btn btn-danger btn-sm" data-stop="' + esc(s.id) + '">Stop</button>'
    : '<button class="btn btn-primary btn-sm" data-start="' + esc(s.id) + '">Start</button>';
  return btn;
}

/* ── actions ──────────────────────────────────────────── */
async function saveCredential(e) {
  e.preventDefault();
  const body = {
    account_index: Number($("credAccount").value),
    api_key_index: Number($("credKeyIndex").value),
    api_private_key: $("credKey").value.trim(),
  };
  try {
    await api("/v1/lighter/credentials", { method: "POST", body: JSON.stringify(body) });
    $("credKey").value = "";
    setMsg("credMsg", "Credential saved and validated against Lighter.", false);
  } catch (err) {
    setMsg("credMsg", err.message, true);
  }
}

async function createSession(e) {
  e.preventDefault();
  const body = {
    account_index: Number($("inpAccount").value),
    market_index: Number($("selMarket").value),
    capital: "2000",
    max_position: "1",
    mode: $("selMode").value,
    config: {
      preset: $("selPreset").value,
      max_notional: String(Number($("inpSize").value)),
      max_session_loss: String(Number($("inpStop").value)),
    },
  };
  try {
    const s = await api("/v1/sessions", { method: "POST", body: JSON.stringify(body) });
    toast("Session created");
    await refreshAll();
    void s;
  } catch (err) {
    setMsg("sessionMsg", err.message, true);
  }
}

async function startSession(id) {
  try {
    await api("/v1/sessions/" + encodeURIComponent(id) + "/start", { method: "POST", body: "{}" });
    toast("Session starting…");
    await refreshAll();
  } catch (err) {
    toast("Start failed: " + err.message, true);
  }
}

async function stopSession(id) {
  try {
    await api("/v1/sessions/" + encodeURIComponent(id) + "/stop", { method: "POST", body: "{}" });
    toast("Session stopped");
    await refreshAll();
  } catch (err) {
    toast("Stop failed: " + err.message, true);
  }
}

/* ── polling ──────────────────────────────────────────── */
function startPolling() {
  state.pollTimer = setInterval(refreshAll, 5000);
}
function stopPolling() {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
}

/* ── events ───────────────────────────────────────────── */
document.addEventListener("click", (e) => {
  const start = e.target.closest("[data-start]");
  const stop = e.target.closest("[data-stop]");
  if (start) startSession(start.dataset.start);
  else if (stop) stopSession(stop.dataset.stop);
});
$("btnWallet").addEventListener("click", connectWallet);
$("btnLogout").addEventListener("click", logout);
$("credForm").addEventListener("submit", saveCredential);
$("sessionForm").addEventListener("submit", createSession);

window.addEventListener("ethereum#initialized", () => { if (state.token) refreshAll(); });
window.addEventListener("load", () => {
  if (window.ethereum) window.ethereum.on("accountsChanged", () => { if (state.token) refreshAll(); });
});

applyAuth();
if (state.token) {
  loadMarkets().then(refreshAll);
}
