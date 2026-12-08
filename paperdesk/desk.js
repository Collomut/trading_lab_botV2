"use strict";

const element = (id) => document.getElementById(id);
const moneyFormat = new Intl.NumberFormat("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const priceFormat = new Intl.NumberFormat("en", { maximumSignificantDigits: 7 });
const money = (value) => value == null ? "—" : moneyFormat.format(value);
const price = (value) => value == null ? "—" : priceFormat.format(value);
const percent = (value) => value == null ? "—" : money(value * 100) + "%";
const HOUR = 3_600_000;
const stamp = (value) => value ? new Date(value).toISOString().slice(0, 16).replace("T", " ") : "—";
const marketLabel = (symbol) => symbol.replace(/USDT$/, "/USDT");
const return24h = (row) => row?.features.return_24h == null ? null : Math.expm1(row.features.return_24h);
let latest = null;
let paused = false;
let controlPending = false;
let statusPending = false;
let candles = [];
let chartHours = 72;
let chartStyle = "candles";
let candleRequest, activityRequest;

function update(id, value) {
  const node = element(id);
  if (node) node.textContent = value;
}

function pnl(id, value) {
  update(id, money(value));
  element(id)?.setAttribute("data-tone", value > 0 ? "gain" : value < 0 ? "loss" : "neutral");
}

function table(id, items, count, empty) {
  const body = element(id);
  if (!body) return;
  const fragment = document.createDocumentFragment();
  for (const values of items) {
    const row = fragment.appendChild(document.createElement("tr"));
    for (const value of values) {
      const cell = row.appendChild(document.createElement("td"));
      if (value instanceof Node) cell.appendChild(value);
      else cell.textContent = value;
    }
  }
  if (!items.length) {
    const cell = fragment.appendChild(document.createElement("tr")).appendChild(document.createElement("td"));
    cell.colSpan = count;
    cell.textContent = empty;
  }
  body.replaceChildren(fragment);
}

function marketLink(symbol) {
  const link = document.createElement("a");
  link.href = "/trade-desk?symbol=" + encodeURIComponent(symbol);
  link.textContent = marketLabel(symbol);
  return link;
}

function populate(select, symbols) {
  if (!select || select.dataset.populated) return;
  for (const symbol of symbols) select.add(new Option(marketLabel(symbol), symbol));
  select.dataset.populated = "true";
  if (select.id === "market-select") {
    const linked = new URLSearchParams(location.search).get("symbol");
    if (symbols.includes(linked)) select.value = linked;
    select.disabled = false;
  }
}

function connection(text, state) {
  update("connection", text);
  element("connection").dataset.state = state;
}

function riskLabel(data) {
  const account = data.account;
  if (account.drawdown_locked) return "New entries are locked by the portfolio drawdown limit.";
  if (account.paused) return "Entries are paused. Open positions are still managed.";
  if (data.equity < account.day_open * .98) return "New entries are paused by the daily loss limit.";
  if (!account.heartbeat || account.feed !== "Current" || Date.now() - account.heartbeat > 180_000) {
    return "New entries require fresh market data.";
  }
  return "Paper entries are enabled.";
}

function pulse(data) {
  const signals = element("pulse");
  if (!signals) return;
  const entryCount = data.signals.filter((row) => row.reason === "Paper buy").length;
  if (!data.signals.length) update("pulse-summary", "Waiting for the latest completed model cycle.");
  else update("pulse-summary", data.signals.length + " markets checked · " + entryCount + " paper " +
    (entryCount === 1 ? "entry" : "entries") + " this candle");
  const cards = data.signals.map((row) => {
    const card = marketLink(row.symbol);
    card.className = "pulse-card";
    const pair = document.createElement("strong");
    pair.textContent = marketLabel(row.symbol);
    const score = document.createElement("span");
    score.className = "pulse-score";
    score.textContent = percent(row.score);
    const reason = document.createElement("span");
    reason.className = "muted";
    reason.textContent = row.reason;
    card.replaceChildren(pair, score, reason);
    return card;
  });
  signals.replaceChildren(...cards);
}

function positions(data) {
  if (!element("positions")) return;
  const multiplier = (1 - data.policy.fee) * (1 - data.policy.slippage);
  const positionPnl = (row) => row.units * (row.mark * multiplier - row.cost);
  update("position-usage", data.positions.length + " / " + data.policy.positions);
  update("position-cost", money(data.positions.reduce((sum, row) => sum + row.units * row.cost, 0)));
  pnl("position-pnl", data.positions.reduce((sum, row) => sum + positionPnl(row), 0));
  table("positions", data.positions.map((row) => [marketLink(row.symbol), stamp(row.started),
    price(row.price), price(row.mark), price(row.stop), price(row.target), money(positionPnl(row))]),
    7, "No open paper positions.");
}

function trades() {
  const filter = element("trade-filter");
  if (!filter || !latest) return;
  const recent = latest.trades.filter((row) => !filter.value || row.symbol === filter.value);
  table("trades", recent.map((row) => [marketLink(row.symbol), stamp(row.closed), price(row.entry),
    price(row.exit), money(row.pnl), row.reason]), 6, "No closed paper trades for this selection.");
  update("trade-count", recent.length + " shown · latest " + Math.min(40, latest.closed_count) +
    " of " + latest.closed_count + " across all markets");
}

function analytics() {
  const canvas = element("curve");
  if (!canvas || !latest) return;
  const days = Number(element("curve-range").value);
  const source = latest.equity_curve;
  const cutoff = Date.now() - days * 24 * HOUR;
  const preceding = days ? source.filter(([time]) => time < cutoff).at(-1) : null;
  const points = days ? source.filter(([time]) => time >= cutoff) : source;
  if (latest.closed_count && preceding) points.unshift([cutoff, preceding[1]]);
  const ready = latest.closed_count && points.length;
  drawChart(canvas, ready ? points : [], "line", {
    empty: latest.closed_count ? "No recorded points in this range" : "No closed paper trades yet",
    price: money, date: (time) => stamp(time).slice(5, 10),
  });
  update("curve-note", ready ? "USDT · " + stamp(points[0][0]) + " to " + stamp(points.at(-1)[0]) + " UTC" : "");
  table("breakdown", latest.breakdown.map((row) => [marketLink(row.symbol), row.trades,
    percent(row.wins / row.trades), money(row.pnl)]), 4, "Performance appears after the first paper trade closes.");
}

function experiments(data) {
  if (!element("research")) return;
  const report = data.research;
  update("evaluation", report.financial_gate_passed ? "Historical checks passed. The strategy is under forward paper evaluation." :
    "Historical results fell short of the real-money criteria. The strategy is running in paper mode.");
  update("tested", "Replay through " + stamp(Date.parse(report.holdout_through)) + " UTC");
  const scenarios = [["Validation", report.validation], [report.holdout_through.slice(0, 4) + " replay", report.holdout],
    ["Higher costs", report.stress], ["Trend baseline", report.baseline]];
  const row = ([label, entry]) => [label, entry.trades, money(entry.net_pnl), money(entry.profit_factor),
    percent(entry.max_drawdown_pct == null ? null : entry.max_drawdown_pct / 100)];
  table("research", scenarios.map(row), 5, "No replay results.");
  table("research-months", Object.entries(report.monthly_independent || {}).sort().reverse().map(row), 5, "No monthly results.");
}

function marketDecision() {
  const select = element("market-select");
  if (!select || !latest) return;
  const symbol = select.value;
  const row = latest.signals.find((item) => item.symbol === symbol);
  update("market-title", marketLabel(symbol) + " · Hourly candles");
  const livePrice = latest.market[symbol];
  update("market-price", livePrice == null ? "No current quote" : price(livePrice) + " USDT · current mark");
  update("market-decision", row?.reason || "Waiting for a model decision.");
  update("market-score", percent(row?.score));
  update("market-change", percent(return24h(row)));
  update("market-position", latest.positions.some((position) => position.symbol === symbol) ? "Open" : "None");
}

function marketChart(message) {
  const canvas = element("market-chart");
  if (!canvas) return;
  const bars = candles.slice(-chartHours);
  const points = chartStyle === "candles" ? bars : bars.map(([time, , , , close]) => [time, close]);
  drawChart(canvas, points, chartStyle, {empty: message || "Waiting for closed hourly candles", price,
    date: (time) => stamp(time).slice(chartHours === 24 ? 11 : 5, chartHours === 24 ? 16 : 10)});
  update("market-range", bars.length ? bars.length + " closed candles · " + stamp(bars[0][0]) +
    " to " + stamp(bars.at(-1)[0] + HOUR) + " UTC" : message || "Waiting for closed hourly candles.");
}

async function read(url, signal) {
  const response = await fetch(url, { cache: "no-store", signal });
  if (response.status === 401) {
    const params = new URLSearchParams({next: location.pathname});
    const symbol = element("market-select")?.value;
    if (symbol) params.set("symbol", symbol);
    location.assign("/login?" + params);
    throw new Error("Session expired");
  }
  if (!response.ok) throw new Error("Dashboard request failed");
  return response.json();
}

async function updateCandles(clear) {
  const select = element("market-select");
  if (!select?.value) return;
  if (clear) {
    candles = [];
    marketChart();
  }
  candleRequest?.abort();
  const request = new AbortController();
  candleRequest = request;
  try {
    const data = await read("/api/candles?" + new URLSearchParams({symbol: select.value}), request.signal);
    if (request.signal.aborted) return;
    candles = data.bars;
    marketChart(candles.length ? "" : "No closed candles available for this market.");
  } catch (error) {
    if (error.name !== "AbortError") {
      candles = [];
      marketChart("Market chart unavailable.");
    }
  }
}

async function updateActivity() {
  const select = element("log-filter");
  if (!select) return;
  activityRequest?.abort();
  const request = new AbortController();
  activityRequest = request;
  try {
    const data = await read("/api/activity?" + new URLSearchParams({symbol: select.value}), request.signal);
    if (request.signal.aborted) return;
    table("events", data.events.map((row) => [stamp(row.time), row.event]), 2, "No operator or safety events recorded.");
    table("decisions", data.decisions.map((row) => [stamp(row.bar + HOUR), marketLink(row.symbol), price(row.mark),
      percent(row.score), row.reason]), 5, "No decisions for this selection.");
  } catch (error) {
    if (error.name !== "AbortError") {
      table("decisions", [], 5, "Could not load the decision log.");
      table("events", [], 2, "Could not load events.");
    }
  }
}

function status(data) {
  latest = data;
  const account = data.account;
  paused = Boolean(account.paused);
  const stale = !account.heartbeat || Date.now() - account.heartbeat > 180_000;
  connection(stale ? "Worker delayed" : account.feed === "Current" ? "Feed current" : account.feed,
    !stale && account.feed === "Current" ? "ready" : "down");
  update("cash", money(account.cash));
  update("equity", money(data.equity));
  pnl("pnl", data.pnl);
  update("open-count", data.positions.length);
  update("closed", data.closed_count);
  update("winrate", percent(data.win_rate));
  update("factor", money(data.profit_factor));
  update("risk", riskLabel(data));
  update("entries", paused ? "Resume entries" : "Pause entries");
  if (element("entries")) element("entries").disabled = controlPending || Boolean(account.drawdown_locked);
  update("heartbeat", account.heartbeat ? stamp(account.heartbeat) + " UTC" : "Awaiting worker");
  update("local", account.backup_at ? stamp(account.backup_at) + " UTC" : "Awaiting snapshot");
  update("offsite", account.backup_error || (account.offsite_at ? stamp(account.offsite_at) + " UTC" :
    data.backup_configured ? "Awaiting first copy" : "Disconnected"));
  if (element("backup")) element("backup").hidden = !account.backup_at;
  update("candle", account.last_bar == null ? "Waiting for a candle" : stamp(account.last_bar + HOUR) + " UTC");
  update("model", data.model);
  update("threshold", percent(data.policy.threshold));
  update("hold", data.policy.hold + " hours");
  update("allocation", percent(data.policy.allocation));
  update("risk-size", percent(data.policy.risk));
  update("position-limit", data.policy.positions);
  update("costs", (2 * (data.policy.fee + data.policy.slippage) * 10000).toFixed(0) + " bps");
  for (const id of ["market-select", "trade-filter", "log-filter"]) populate(element(id), data.markets);
  table("signals", data.signals.map((row) => [marketLink(row.symbol), price(row.mark), percent(row.score),
    percent(return24h(row)), row.reason]), 5, "Waiting for a completed model cycle.");
  pulse(data);
  positions(data);
  trades();
  analytics();
  experiments(data);
  marketDecision();
  updateCandles();
  updateActivity();
}

async function refresh() {
  if (statusPending) return;
  statusPending = true;
  try {
    status(await read("/api/status"));
  } catch {
    connection("Dashboard connection lost", "down");
    if (element("entries")) element("entries").disabled = true;
  } finally {
    statusPending = false;
  }
}

function installTheme() {
  const button = element("theme");
  const root = document.documentElement;
  const apply = (theme) => {
    root.dataset.theme = theme;
    const next = theme === "dark" ? "Light mode" : "Dark mode";
    button.textContent = next;
    button.setAttribute("aria-label", "Switch to " + next.toLowerCase());
  };
  try { apply(localStorage.getItem("trading-lab-theme") === "dark" ? "dark" : "light"); }
  catch { apply("light"); }
  button.addEventListener("click", () => {
    const theme = root.dataset.theme === "dark" ? "light" : "dark";
    apply(theme);
    try { localStorage.setItem("trading-lab-theme", theme); } catch { /* Storage can be disabled. */ }
    marketChart();
    analytics();
  });
}

installTheme();
if (element("connection")) {
  element("entries")?.addEventListener("click", async () => {
    controlPending = true;
    element("entries").disabled = true;
    const message = element("control-message");
    message.hidden = false;
    try {
      const response = await fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paused: !paused }) });
      if (response.status === 401) return location.assign("/login");
      if (!response.ok) throw new Error("Update failed");
      const state = await response.json();
      message.textContent = state.paused ? "Paper entries paused." : "Paper entries resumed.";
    } catch {
      message.textContent = "Entry control could not be updated.";
    } finally {
      controlPending = false;
      await refresh();
    }
  });
  element("market-select")?.addEventListener("change", () => {
    const select = element("market-select");
    history.replaceState(null, "", "/trade-desk?" + new URLSearchParams({symbol: select.value}));
    marketDecision();
    updateCandles(true);
  });
  element("trade-filter")?.addEventListener("change", trades);
  element("log-filter")?.addEventListener("change", updateActivity);
  element("curve-range")?.addEventListener("change", analytics);
  for (const [attribute, value] of [["hours", (choice) => { chartHours = Number(choice); }],
                                    ["chart", (choice) => { chartStyle = choice; }]]) {
    const buttons = document.querySelectorAll("[data-" + attribute + "]");
    for (const button of buttons) button.addEventListener("click", () => {
      value(button.dataset[attribute]);
      for (const option of buttons) option.setAttribute("aria-pressed", option === button);
      marketChart();
    });
  }
  window.addEventListener("resize", () => { analytics(); marketChart(); });
  refresh();
  setInterval(refresh, 20000);
}
