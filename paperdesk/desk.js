"use strict";

const element = (id) => document.getElementById(id);
const update = (id, value) => { element(id).textContent = value; };
const numeric = new Intl.NumberFormat("en", { maximumFractionDigits: 2, minimumFractionDigits: 2 });
const price = new Intl.NumberFormat("en", { maximumSignificantDigits: 7 });
const number = (value) => value == null ? "—" : numeric.format(value);
const percent = (value) => value == null ? "—" : number(100 * value) + "%";
const stamp = (value) => value ? new Date(value).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "—";
let paused = false;
let latest = null;
let requestPending = false;

function table(id, items, count, empty) {
  const body = element(id);
  const fragment = document.createDocumentFragment();
  for (const values of items) {
    const row = fragment.appendChild(document.createElement("tr"));
    for (const text of values) row.appendChild(document.createElement("td")).textContent = text;
  }
  if (!items.length) {
    const cell = fragment.appendChild(document.createElement("tr")).appendChild(document.createElement("td"));
    cell.colSpan = count;
    cell.textContent = empty;
  }
  body.replaceChildren(fragment);
}

function chart(points) {
  const canvas = element("curve");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const values = points.map((point) => point[1]);
  const min = Math.min(...values), max = Math.max(...values);
  const pad = 18;
  const range = Math.max(max - min, 1);
  const offset = max === min ? (height - 2 * pad) / 2 : 0;
  ctx.strokeStyle = "#2e4543";
  for (let i = 0; i < 5; i++) {
    const y = pad + i * (height - pad * 2) / 4;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke();
  }
  ctx.beginPath();
  ctx.strokeStyle = "#beed9b";
  ctx.lineWidth = 2;
  points.forEach((point, index) => {
    const x = points.length > 1 ? 6 + index * (width - 12) / (points.length - 1) : 6;
    const y = height - pad - offset - (point[1] - min) / range * (height - pad * 2);
    if (index) ctx.lineTo(x, y);
    else ctx.moveTo(x, y);
    if (points.length === 1) ctx.lineTo(width - 6, y);
  });
  ctx.stroke();
  update("curveNote", points.length > 1 ? number(min) + " – " + number(max) + " USDT" : "No closed trades");
}

function status(data) {
  latest = data;
  const account = data.account;
  paused = Boolean(account.paused);
  const stale = !account.heartbeat || Date.now() - account.heartbeat > 180000;
  update("feed", stale ? "Worker delayed" : account.feed);
  element("feed").className = "feed " + (!stale && account.feed === "Current" ? "good" : "bad");
  update("intro", data.model + " · " + data.symbols + " markets · Last worker check " + stamp(account.heartbeat));
  update("equity", number(data.equity));
  update("pnl", number(data.pnl));
  element("pnl").className = data.pnl > 0 ? "good" : data.pnl < 0 ? "bad" : "";
  update("closed", data.closed_count);
  update("winrate", data.win_rate == null ? "Win rate pending" : percent(data.win_rate) + " winners");
  update("factor", number(data.profit_factor));
  update("entries", paused ? "Resume entries" : "Pause entries");
  element("entries").disabled = Boolean(account.drawdown_locked);
  update("risk", account.drawdown_locked ? "Drawdown locked" : paused ? "Paused" :
    data.equity < account.day_open * .98 ? "Daily limit reached" : "Paper entries enabled");
  update("local", stamp(account.backup_at));
  update("offsite", account.backup_error || (account.offsite_at ? stamp(account.offsite_at) :
    data.backup_configured ? "Awaiting first copy" : "Disconnected"));
  element("backup").hidden = !account.backup_at;
  update("candle", account.last_bar ? stamp(account.last_bar + 3600000) : "");
  table("signals", data.signals.map((row) => [row.symbol, price.format(row.mark), percent(row.score),
    percent(row.features.return_24h == null ? null : Math.expm1(row.features.return_24h)), row.reason]),
    5, "Waiting for current market data");
  table("positions", data.positions.map((row) => [row.symbol, price.format(row.price),
    price.format(row.stop), price.format(row.target)]), 4, "No open positions");
  table("trades", data.trades.map((row) => [row.symbol, stamp(row.closed), number(row.pnl), row.reason]),
    4, "No closed trades");
  const report = data.research;
  update("evaluation", report.financial_gate_passed ? "Historical gate passed. Forward paper evaluation is in progress." :
    "Historical gate failed. This strategy is running as a paper experiment.");
  const scenarios = [["Validation", report.validation], ["2026 replay", report.holdout],
    ["Higher costs", report.stress], ["Trend baseline", report.baseline]];
  table("research", scenarios.map(([label, row]) => [label, row.trades, number(row.net_pnl),
    number(row.profit_factor)]), 4, "No results");
  update("tested", "Replay through " + stamp(Date.parse(report.holdout_through)) +
    " · Score threshold " + percent(report.threshold));
  chart(data.equity_curve);
}

async function refresh() {
  if (requestPending) return;
  requestPending = true;
  try {
    const response = await fetch("/api/status", { cache: "no-store" });
    if (response.status === 401) return location.assign("/login");
    if (!response.ok) throw new Error("Dashboard update failed");
    status(await response.json());
  } catch {
    update("feed", "Dashboard connection lost");
    element("entries").disabled = true;
  } finally {
    requestPending = false;
  }
}

element("entries").addEventListener("click", async () => {
  element("entries").disabled = true;
  const message = element("message");
  message.hidden = false;
  try {
    const response = await fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paused: !paused }) });
    if (response.status === 401) return location.assign("/login");
    if (!response.ok) throw new Error("Update failed");
    const state = await response.json();
    message.textContent = state.paused ? "Paper entries paused. Open positions are still managed." : "Paper entries resumed.";
  } catch {
    message.textContent = "Entry control could not be updated.";
  }
  await refresh();
});

window.addEventListener("resize", () => { if (latest) chart(latest.equity_curve); });
refresh();
setInterval(refresh, 20000);
