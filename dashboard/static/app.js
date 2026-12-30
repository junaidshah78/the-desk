/* The Desk dashboard — plain-English UI over the desk API. Vanilla JS + TradingView Lightweight Charts 4.2 */
(() => {
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const LS = {
  get(k, d) { try { const v = localStorage.getItem("desk2:" + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("desk2:" + k, JSON.stringify(v)); } catch {} },
};

const S = {
  sym: LS.get("sym", "NVDA"), tf: LS.get("tf", "15Min"), tab: LS.get("tab", "analysis"),
  tog: LS.get("tog", { ema: true, vwap: true, levels: true, osc: false }),
  status: null, cfg: null, positions: [], trades: [], proposals: [], analysis: null, feed: [], lastFeed: 0, lines: [],
};

// ------------------------------------------------------------------ words
const SETUP = {
  orb_breakout: ["Opening-range breakout", "Price closed above the first 15 minutes' high — buyers broke out of the morning range."],
  orb_breakdown: ["Opening-range breakdown", "Price closed below the first 15 minutes' low — sellers broke the morning range."],
  vwap_reclaim: ["VWAP reclaim", "Price climbed back above the day's average price (VWAP) with the 15-minute trend behind it."],
  vwap_rejection: ["VWAP rejection", "Price fell back below the day's average price (VWAP) and the 15-minute trend is weak."],
  ema_pullback: ["Pullback in a trend", "A strong trend pulled back to its 21-period average and turned again — a classic continuation entry."],
  flag_breakout: ["Flag breakout", "A sharp move, a tight pause, then a break in the same direction."],
  triangle_breakout: ["Triangle breakout", "Price was squeezed into a triangle and broke out of it."],
  double_bottom: ["Double bottom", "Price tested the same low twice, held, and broke the middle peak."],
  double_top: ["Double top", "Price failed at the same high twice and broke the middle low."],
  level_breakout: ["Break above a key level", "Price closed above an important level on strong volume."],
  level_breakdown: ["Break below a key level", "Price closed below an important level on strong volume."],
};
const setupName = (s) => (SETUP[s] || [String(s || "").replace(/_/g, " ")])[0];
const setupWhy = (s) => (SETUP[s] || ["", ""])[1];
const TF = { "5Min": "5m", "15Min": "15m", "30Min": "30m", "1Hour": "1h", "1Day": "Day" };
const HOLD = { "15Min": "30–90 min", "30Min": "1–3 hours", "1Hour": "until the close" };
const BOT = { SCOUT: "#f0b44c", NEWS: "#38c6d9", CHART: "#5b8def", SKEPTIC: "#f0616f", SIZER: "#a07cf5",
  EXECUTOR: "#2fc48d", MANAGER: "#3fd0b0", CLAUDE: "#e08a5f", AI: "#ff7ad9", DESK: "#8e97a8", YOU: "#e7eaf0" };
const STATUS = { pending: ["Waiting for you", "b"], submitted: ["Placed", "g"], skipped: ["Skipped", "r"], watch: ["Watching", "a"],
  expired: ["Expired", ""], rejected: ["You skipped it", ""] };
const trendWord = (s) => s >= 3 ? ["Up", "up"] : s <= -3 ? ["Down", "down"] : ["Sideways", "muted"];

// ------------------------------------------------------------------ helpers
async function api(path, opts = {}) {
  const o = { headers: { "Content-Type": "application/json" }, ...opts };
  if (o.body && typeof o.body !== "string") o.body = JSON.stringify(o.body);
  const r = await fetch(path, o);
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
  return r.json();
}
const money = (v, d = 2) => v == null || isNaN(v) ? "—" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
const sMoney = (v, d = 2) => v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + money(v, d);
const pct = (v, d = 2) => v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(d) + "%";
const num = (v, d = 2) => v == null || isNaN(v) ? "—" : Number(v).toFixed(d);
const cls = (v) => v > 0 ? "up" : v < 0 ? "down" : "muted";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nyT = (ts) => new Date(ts * 1000).toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit" });
function toast(m, k = "") { const t = document.createElement("div"); t.className = "toast " + k; t.textContent = m; $("#toasts").appendChild(t); setTimeout(() => t.remove(), 4200); }

const _off = new Map();
function nyOffset(ts) {
  const k = Math.floor(ts / 86400); if (_off.has(k)) return _off.get(k);
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hourCycle: "h23", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }).formatToParts(new Date(ts * 1000)).map(x => [x.type, x.value]));
  const off = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) / 1000 - Math.floor(ts);
  _off.set(k, off); return off;
}
const sh = (t) => t + nyOffset(t);
const shA = (a) => (a || []).map(x => ({ ...x, time: sh(x.time) }));

// ------------------------------------------------------------------ chart
const C = {};
const chartOpts = (extra = {}) => ({
  autoSize: true,
  layout: { background: { type: "solid", color: "#151921" }, textColor: "#8e97a8", fontFamily: "JetBrains Mono, monospace", fontSize: 11, ...(extra.layout || {}) },
  grid: { vertLines: { color: "rgba(35,42,53,.6)" }, horzLines: { color: "rgba(35,42,53,.6)" } },
  rightPriceScale: { borderVisible: false, minimumWidth: 64 },
  timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 6, ...(extra.timeScale || {}) },
  crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
});

function initCharts() {
  C.main = LightweightCharts.createChart($("#chartMain"), chartOpts());
  C.candle = C.main.addCandlestickSeries({ upColor: "#2fc48d", downColor: "#f0616f", borderVisible: false, wickUpColor: "#2fc48d", wickDownColor: "#f0616f" });
  C.candle.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.2 } });
  C.vol = C.main.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false });
  C.main.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
  const line = (color, w = 1.5, style = 0) => C.main.addLineSeries({ color, lineWidth: w, lineStyle: style, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false });
  C.e9 = line("rgba(240,180,76,.85)", 1); C.e21 = line("#5b8def", 1.3); C.e50 = line("#a07cf5", 1.3); C.vwap = line("#38c6d9", 1.6, 2);
  const sub = { timeScale: { visible: false }, layout: { attributionLogo: false } };
  C.rsiC = LightweightCharts.createChart($("#chartRsi"), chartOpts(sub));
  C.rsi = C.rsiC.addLineSeries({ color: "#a07cf5", lineWidth: 1.3, priceLineVisible: false });
  [70, 30].forEach(v => C.rsi.createPriceLine({ price: v, color: "rgba(142,151,168,.4)", lineWidth: 1, lineStyle: 2, axisLabelVisible: false }));
  C.macdC = LightweightCharts.createChart($("#chartMacd"), chartOpts(sub));
  C.hist = C.macdC.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
  C.macd = C.macdC.addLineSeries({ color: "#5b8def", lineWidth: 1.2, priceLineVisible: false, lastValueVisible: false });
  C.sig = C.macdC.addLineSeries({ color: "#f0b44c", lineWidth: 1.2, priceLineVisible: false, lastValueVisible: false });
  let sync = false; const all = [C.main, C.rsiC, C.macdC];
  all.forEach(src => src.timeScale().subscribeVisibleLogicalRangeChange(r => {
    if (sync || !r) return; sync = true; all.forEach(c => c !== src && c.timeScale().setVisibleLogicalRange(r)); sync = false;
  }));
  C.main.subscribeCrosshairMove(p => {
    const c = p && p.time && p.seriesData.get(C.candle);
    $("#ohlc").innerHTML = c ? `<span>O <b>${num(c.open)}</b></span><span>H <b>${num(c.high)}</b></span><span>L <b>${num(c.low)}</b></span><span>C <b class="${c.close >= c.open ? "up" : "down"}">${num(c.close)}</b></span>` : "";
  });
}

async function loadChart(fit = true) {
  const sym = S.sym, tf = S.tf;
  let d; try { d = await api(`/api/bars?symbol=${sym}&tf=${tf}`); } catch (e) { toast("Chart: " + e.message, "err"); return; }
  if (sym !== S.sym || tf !== S.tf || !d.candles.length) return;
  const T = S.tog;
  C.candle.setData(shA(d.candles)); C.vol.setData(shA(d.volume));
  C.e9.setData(T.ema ? shA(d.ema9) : []); C.e21.setData(T.ema ? shA(d.ema21) : []); C.e50.setData(T.ema ? shA(d.ema50) : []);
  C.vwap.setData(T.vwap ? shA(d.vwap) : []);
  C.rsi.setData(shA(d.rsi)); C.hist.setData(shA(d.hist)); C.macd.setData(shA(d.macd)); C.sig.setData(shA(d.signal));
  $("#symPrice").textContent = num(d.candles[d.candles.length - 1].close);
  overlays(d.candles);
  if (fit) { const n = d.candles.length; C.main.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - (tf === "5Min" ? 150 : 120)), to: n + 4 }); }
}

function overlays(candles) {
  S.lines.forEach(l => { try { C.candle.removePriceLine(l); } catch {} }); S.lines = [];
  const add = (price, color, title, style = 2, w = 1) => S.lines.push(C.candle.createPriceLine({ price, color, lineWidth: w, lineStyle: style, axisLabelVisible: true, title }));
  const a = S.analysis;
  if (S.tog.levels && a && a.ok && a.symbol === S.sym) {
    const px = a.price, kept = [];
    a.levels.filter(l => l.strength >= 2.5 && Math.abs(l.price - px) / px < 0.03).sort((x, y) => y.strength - x.strength)
      .forEach(l => { if (kept.length < 6 && !kept.some(k => Math.abs(k.price - l.price) / px < 0.003)) kept.push(l); });
    kept.forEach(l => add(l.price, l.price >= px ? "rgba(240,97,111,.5)" : "rgba(47,196,141,.5)", l.price >= px ? "resistance" : "support"));
  }
  const p = S.positions.find(x => x.symbol === S.sym && x.trade_id);
  if (p) { add(p.avg_entry, "#5b8def", "entry", 0, 2); if (p.stop) add(p.stop, "#f0616f", "stop", 0, 2); if (p.target) add(p.target, "#2fc48d", "target", 0, 2); }
  const pr = S.proposals.find(x => x.symbol === S.sym && x.status === "pending");
  if (pr && !p) { add(pr.entry, "rgba(91,141,239,.9)", "planned entry", 1); add(pr.stop, "rgba(240,97,111,.9)", "stop", 1); add(pr.target, "rgba(47,196,141,.9)", "target", 1); }
  const mk = [];
  if (candles.length) {
    const first = candles[0].time, last = candles[candles.length - 1].time;
    const snap = (t) => { let lo = 0, hi = candles.length - 1; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (candles[m].time <= t) lo = m; else hi = m - 1; } return sh(candles[lo].time); };
    S.trades.filter(t => t.symbol === S.sym && t.entry_ts).forEach(t => {
      const L = t.side === "long";
      if (t.entry_ts >= first && t.entry_ts <= last + 3600) mk.push({ time: snap(t.entry_ts), position: L ? "belowBar" : "aboveBar", color: "#5b8def", shape: L ? "arrowUp" : "arrowDown", text: L ? "buy" : "short" });
      if (t.exit_ts && t.exit_ts >= first && t.exit_ts <= last + 3600) mk.push({ time: snap(t.exit_ts), position: L ? "aboveBar" : "belowBar", color: (t.pnl || 0) >= 0 ? "#2fc48d" : "#f0616f", shape: "circle", text: `exit ${num(t.r_multiple, 1)}R` });
    });
  }
  C.candle.setMarkers(mk.sort((a, b) => a.time - b.time));
}

// ------------------------------------------------------------------ top bar + status line
async function refreshStatus() {
  let s; try { s = await api("/api/status"); } catch { $("#statusTxt").textContent = "Can't reach the desk server. Is it running?"; return; }
  S.status = s;
  const ph = s.phase, mtc = s.minutes_to_close;
  const left = mtc != null ? ` · closes in ${mtc >= 60 ? Math.floor(mtc / 60) + "h " : ""}${Math.round(mtc % 60)}m` : "";
  const marketWord = { closed: "Market closed", premarket: "Pre-market", opening_range: "Market open", prime: "Market open", lunch: "Market open",
    afternoon: "Market open", no_new_entries: "Market open", flatten: "Market closing" }[ph] || ph;
  $("#marketTxt").textContent = marketWord + left;
  $("#market").className = "market " + (["prime", "lunch", "afternoon", "opening_range", "no_new_entries"].includes(ph) ? "open" : ph === "premarket" || ph === "flatten" ? "warn" : "");

  const a = s.account;
  if (a) {
    $("#kEquity").textContent = money(a.equity, 0);
    $("#kDay").innerHTML = `<span class="${cls(a.day_pnl)}">${sMoney(a.day_pnl)}</span>`;
  }
  $$("#modeSwitch button").forEach(b => b.classList.toggle("on", b.dataset.mode === s.mode));
  $("#btnResume").classList.toggle("hidden", !s.halted);
  $("#btnKill").classList.toggle("hidden", !!s.halted);

  // alert bar only for real problems
  let msg = "", bad = false;
  if (s.halted) { msg = "The desk is stopped. No new trades until you press “Resume desk”."; bad = true; }
  else if (s.broker_error) { msg = "Wallet error: " + s.broker_error; bad = true; }
  else if (s.engine && s.engine.error) msg = "Engine hiccup: " + s.engine.error + " (it retries every 30 seconds).";
  $("#alert").textContent = msg; $("#alert").classList.toggle("hidden", !msg); $("#alert").classList.toggle("bad", bad);

  // plain-English status line
  const e = s.engine || {}, sum = e.last_scan_summary, n = S.cfg ? S.cfg.watchlist.length : "";
  let txt;
  if (s.halted) txt = "<b>Stopped.</b> The desk is not looking for trades.";
  else if (e.scanning) txt = "<b>Checking the watchlist now…</b> SCOUT → NEWS → CHART → SKEPTIC → SIZER";
  else if (ph === "closed") txt = "<b>Market closed.</b> The desk wakes up at 8:30 am ET for the pre-market brief.";
  else if (ph === "premarket") txt = "<b>Pre-market.</b> Reading news and key levels. Trading starts at 9:45 am ET.";
  else if (ph === "opening_range") txt = "<b>Market just opened.</b> Letting the first 15 minutes set the range — no trades before 9:45.";
  else if (ph === "no_new_entries") txt = "<b>No new trades after 3:30.</b> Managing open trades until 3:55.";
  else if (ph === "flatten") txt = "<b>Closing all desk trades</b> before the bell.";
  else {
    txt = `<b>Watching ${n} stocks</b>, checking every 5 minutes${ph === "lunch" ? " (lunch hour: pickier, smaller trades)" : ""}.`;
    if (sum && e.last_scan) txt += ` Last check ${new Date(e.last_scan).toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit" })}: `
      + `${sum.flags} moving, ${sum.ideas} idea${sum.ideas === 1 ? "" : "s"}, ${sum.pending + sum.placed} passed every check.`;
  }
  txt += s.mode === "auto" ? " · <b>The desk places paper trades itself.</b>" : " · You approve every trade.";
  const ai = s.ai || {};
  if (ai.enabled) txt += ai.configured ? ` · Final call: <b style="color:#ff7ad9">${esc(ai.provider)}</b>`
    : ` · <span style="color:var(--amber)">${s.mode === "auto" ? "Auto trades paused: " : ""}add SENSENOVA_API_KEY and SENSENOVA_MODEL to .env for the AI final call</span>`;
  $("#statusTxt").innerHTML = txt;
  $("#pulse").className = "pulse " + (e.scanning ? "busy" : e.running && !s.halted && ph !== "closed" ? "live" : "");

  const rg = s.regime;
  if (rg) {
    const w = { risk_on: ["Bullish", "up"], risk_off: ["Bearish", "down"], mixed: ["Mixed", "muted"] }[rg.regime] || ["—", ""];
    $("#moodWord").innerHTML = `<span class="${w[1]}">${w[0]}</span>`;
    $("#moodSub").innerHTML = Object.entries(rg.proxies || {}).map(([k, v]) => `<div><span>${k}</span><span class="mono ${cls(v.change_pct)}">${pct(v.change_pct)}</span></div>`).join("")
      + `<div class="faint" style="margin-top:4px">${rg.regime === "risk_off" ? "Longs need extra proof today." : rg.regime === "risk_on" ? "Shorts need extra proof today." : "No strong direction."}</div>`;
  }
}

// ------------------------------------------------------------------ watchlist
async function refreshWatch() {
  let rows; try { rows = await api("/api/watchlist"); } catch { return; }
  const inTrade = new Set(S.positions.filter(p => p.trade_id).map(p => p.symbol));
  const row = r => `<div class="w-row ${r.symbol === S.sym ? "sel" : ""}" data-sym="${r.symbol}" title="${esc(r.auto ? (r.name || "") + " — " + (r.why || "") : "")}">
      <span class="s">${r.symbol}${r.flag ? '<i class="d flag"></i>' : ""}${inTrade.has(r.symbol) ? '<i class="d pos"></i>' : ""}</span>
      <span class="p mono">${num(r.price)}</span><span class="c mono ${cls(r.change_pct)}">${pct(r.change_pct)}</span></div>`;
  const core = rows.filter(r => !r.auto), auto = rows.filter(r => r.auto);
  $("#watchList").innerHTML = core.map(row).join("") + (auto.length
    ? `<div class="w-sec">Picked by SCOUT today <span class="faint">(news / movers)</span></div>` + auto.map(row).join("") : "");
  const me = rows.find(r => r.symbol === S.sym);
  if (me) { $("#symChg").textContent = pct(me.change_pct); $("#symChg").className = "mono " + cls(me.change_pct); }
}

function pick(sym) {
  sym = String(sym || "").toUpperCase().trim(); if (!sym) return;
  S.sym = sym; LS.set("sym", sym); $("#symInput").value = sym; S.analysis = null;
  $$(".w-row").forEach(r => r.classList.toggle("sel", r.dataset.sym === sym));
  loadChart(true); analyze(); showTab("analysis");
}

// ------------------------------------------------------------------ analysis (plain English)
async function analyze() {
  const sym = S.sym;
  $("#tab-analysis").innerHTML = `<div class="empty">Reading ${sym} on the 5-minute, 15-minute, 30-minute and 1-hour charts…</div>`;
  let a; try { a = await api(`/api/analysis?symbol=${sym}`); } catch (e) { $("#tab-analysis").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  if (sym !== S.sym) return;
  S.analysis = a; renderAnalysis(a); loadChart(false);
  try { const n = await api(`/api/news?symbol=${sym}`); if (sym === S.sym) renderNews(n); } catch {}
}

function noTradeReason(a) {
  const min = S.cfg ? S.cfg.chart.min_score : 65;
  const valid = a.setups.filter(s => !s.rejected), rej = a.setups.filter(s => s.rejected);
  if (valid.length) return `The best idea (${setupName(valid[0].setup).toLowerCase()}) only scores ${valid[0].score}/100 — the desk needs ${min}.`;
  if (rej.length) {
    const r = rej[0].rejected;
    if (/no room/.test(r)) return `A ${setupName(rej[0].setup).toLowerCase()} showed up, but there's a level too close to make it worth the risk.`;
    if (/wider/.test(r)) return `A ${setupName(rej[0].setup).toLowerCase()} showed up, but the stop would be too far away.`;
    return `A ${setupName(rej[0].setup).toLowerCase()} showed up but was rejected: ${r}.`;
  }
  return "No pattern has triggered on the latest finished candles. The desk waits — no trade is a position too.";
}

function renderAnalysis(a) {
  if (!a.ok) { $("#tab-analysis").innerHTML = `<div class="empty">${esc(a.error)}</div>`; return; }
  const b = a.best, tfs = a.timeframes, r5 = tfs["5Min"] || {};
  const bias = a.mtf_bias.bias === "bull" ? ["leaning up", "up"] : a.mtf_bias.bias === "bear" ? ["leaning down", "down"] : ["no clear direction", "muted"];
  let verdict;
  if (b) {
    const L = b.side === "long", risk = Math.abs(b.entry - b.stop);
    verdict = `<div class="verdict ${b.side}">
      <div class="k">Trade idea · score ${b.score}/100</div>
      <div class="h">${L ? "Buy" : "Short"} ${a.symbol} — ${setupName(b.setup)}</div>
      <div class="p">${esc(setupWhy(b.setup))} Planned hold: ${HOLD[b.timeframe] || b.horizon}.</div>
      <div class="nums"><div><span>Entry</span><b>${num(b.entry)}</b></div><div><span>Stop (exit if wrong)</span><b class="down">${num(b.stop)}</b></div>
        <div><span>Target (take profit)</span><b class="up">${num(b.target)}</b></div><div><span>Reward vs risk</span><b>${num(b.rr, 1)}×</b></div>
        <div><span>Risk per share</span><b>${num(risk)}</b></div></div>
      <div class="p">The desk still has to pass SKEPTIC's checks (news, earnings, extension, odds) before it reaches you.</div></div>`;
  } else {
    verdict = `<div class="verdict"><div class="k">Verdict</div><div class="h">No trade right now</div><div class="p">${esc(noTradeReason(a))}</div></div>`;
  }
  const trends = ["5Min", "15Min", "30Min", "1Hour"].filter(t => tfs[t] && tfs[t].ok).map(t => {
    const [w, c] = trendWord(tfs[t].trend_score);
    return `<div class="trend"><div class="t">${TF[t]} chart</div><div class="v ${c}">${w === "Up" ? "▲" : w === "Down" ? "▼" : "◆"} ${w}${Math.abs(tfs[t].trend_score) === 5 ? " (strong)" : ""}</div></div>`;
  }).join("");
  const px = a.price, strong = a.levels.filter(l => l.strength >= 2.5);
  const above = strong.filter(l => l.price > px * 1.001).sort((x, y) => x.price - y.price).slice(0, 3);
  const below = strong.filter(l => l.price < px * 0.999).sort((x, y) => y.price - x.price).slice(0, 3);
  const lvRow = (l) => `<div class="lv"><span>${esc(l.source.replace(/zone_(\w+)/, (m, t) => `level from the ${TF[t] || t} chart`))}</span><span class="mono">${num(l.price)} <span class="faint">${pct((l.price / px - 1) * 100)}</span></span></div>`;
  const rsi = r5.rsi;
  const rsiW = rsi == null ? "—" : rsi > 70 ? "stretched up (overbought)" : rsi < 30 ? "stretched down (oversold)" : "normal";
  const rv = Math.max(r5.rvol || 0, (tfs["15Min"] || {}).rvol || 0);
  const pats = Object.values(tfs).filter(t => t.ok).flatMap(t => [...t.candles, ...t.patterns].map(p => ({ ...p, tf: t.tf })))
    .filter(p => p.bias !== "neutral").slice(0, 8)
    .map(p => `<span class="chip ${p.bias === "bull" ? "g" : "r"}">${p.pattern.replace(/_/g, " ")} · ${TF[p.tf]}</span>`).join("");
  const d = a.day;
  $("#tab-analysis").innerHTML = `${verdict}
    <div class="sec"><h5>Trend on each chart — overall ${a.symbol} is <span class="${bias[1]}">${bias[0]}</span></h5><div class="trend-row">${trends}</div></div>
    <div class="two">
      <div class="sec"><h5>Resistance above (where sellers showed up)</h5>${above.length ? above.map(lvRow).join("") : '<div class="muted">Nothing close above.</div>'}</div>
      <div class="sec"><h5>Support below (where buyers showed up)</h5>${below.length ? below.map(lvRow).join("") : '<div class="muted">Nothing close below.</div>'}</div>
    </div>
    <div class="two">
      <div class="sec"><h5>Right now</h5>
        <div class="lv"><span>Price vs the day's average (VWAP)</span><span>${r5.vwap != null ? (r5.above_vwap ? '<span class="up">above</span>' : '<span class="down">below</span>') + ` <span class="mono faint">${num(r5.vwap)}</span>` : "—"}</span></div>
        <div class="lv"><span>Momentum (RSI)</span><span>${rsiW} <span class="mono faint">${num(rsi, 0)}</span></span></div>
        <div class="lv"><span>Volume vs normal</span><span class="${rv >= 1.5 ? "up" : ""}">${rv ? num(rv, 1) + "×" : "—"}${rv >= 1.5 ? " — busy" : rv && rv < 0.8 ? " — quiet" : ""}</span></div>
        <div class="lv"><span>Today's range</span><span class="mono">${num(d.lod)} – ${num(d.hod)}</span></div>
        ${d.gap_pct != null ? `<div class="lv"><span>Opened vs yesterday</span><span class="mono ${cls(d.gap_pct)}">${pct(d.gap_pct)}</span></div>` : ""}
      </div>
      <div class="sec"><h5>Patterns spotted</h5><div class="chips">${pats || '<span class="muted">None worth noting.</span>'}</div></div>
    </div>
    <div class="sec" id="newsSec"><h5>News</h5><div class="muted">Loading…</div></div>
    <details class="more"><summary>Technical details (for the curious)</summary>${techDetails(a)}</details>
    <div class="faint" style="font-size:11.5px;margin-top:10px">Based on finished candles up to ${new Date(a.as_of).toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit" })} ET · data: ${a.source}</div>`;
}

function techDetails(a) {
  const rows = Object.values(a.timeframes).filter(t => t.ok).map(t => `<tr><td>${TF[t.tf]}</td><td class="r ${cls(t.trend_score)}">${t.trend_score > 0 ? "+" : ""}${t.trend_score}</td>
    <td class="r">${num(t.rsi, 0)}</td><td class="r">${num(t.adx, 0)}</td><td class="r">${num(t.ema9)}</td><td class="r">${num(t.ema21)}</td><td class="r">${num(t.ema50)}</td><td>${t.structure.trend}</td></tr>`).join("");
  const bd = a.best ? Object.entries(a.best.breakdown).map(([k, v]) => {
    const max = { htf_alignment: 30, setup_quality: 20, volume: 15, reward_risk: 15, momentum: 10, candle: 10, market: 5 }[k] || 10;
    return `<div class="bd"><span class="muted">${k.replace(/_/g, " ")}</span><div class="bar"><span style="width:${Math.max(0, Math.min(100, v / max * 100))}%"></span></div><span class="mono">${v}</span></div>`;
  }).join("") : "";
  const setups = a.setups.map(s => `<tr><td>${s.side}</td><td>${setupName(s.setup)}</td><td>${TF[s.timeframe]}</td><td class="r">${num(s.entry)}</td><td class="r">${num(s.stop)}</td>
    <td class="r">${num(s.target)}</td><td class="r">${s.score}</td><td class="muted">${esc(s.rejected || "ok")}</td></tr>`).join("");
  return `<table class="t" style="margin-top:10px"><thead><tr><th>Chart</th><th class="r">Trend (−5…+5)</th><th class="r">RSI</th><th class="r">ADX</th><th class="r">EMA9</th><th class="r">EMA21</th><th class="r">EMA50</th><th>Structure</th></tr></thead><tbody>${rows}</tbody></table>
    ${bd ? `<h5 style="margin:16px 0 6px;color:var(--muted)">How the score was built</h5>${bd}` : ""}
    ${setups ? `<h5 style="margin:16px 0 6px;color:var(--muted)">Every setup considered</h5><table class="t"><thead><tr><th>Side</th><th>Setup</th><th>TF</th><th class="r">Entry</th><th class="r">Stop</th><th class="r">Target</th><th class="r">Score</th><th>Result</th></tr></thead><tbody>${setups}</tbody></table>` : ""}`;
}

function renderNews(n) {
  const el = $("#newsSec"); if (!el) return;
  const flags = [n.catalyst ? '<span class="chip g">has a clear reason</span>' : '<span class="chip">no clear reason</span>',
    n.earnings_upcoming ? '<span class="chip r">earnings coming — desk won\'t trade it</span>' : "",
    n.offering ? '<span class="chip r">share offering</span>' : ""].join(" ");
  el.innerHTML = `<h5>News &nbsp;${flags}</h5>` + (n.headlines.length ? n.headlines.slice(0, 6).map(h => `<div class="news-i"><a href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.headline)}</a>
    <div class="m">${new Date(h.time).toLocaleString("en-US", { timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} · ${esc(h.source)}</div></div>`).join("") : '<div class="muted">No headlines in the last 24 hours.</div>');
}

// ------------------------------------------------------------------ approvals + ideas
async function refreshProposals() {
  try { S.proposals = await api("/api/proposals"); } catch { return; }
  const pend = S.proposals.filter(p => p.status === "pending"), now = Date.now() / 1000;
  $("#nAppr").textContent = pend.length || ""; $("#nAppr").classList.toggle("hot", pend.length > 0);
  $("#nIdeas").textContent = S.proposals.length || "";
  $("#approvalList").innerHTML = pend.length ? pend.map(p => {
    const L = p.side === "long", risk = p.qty * Math.abs(p.entry - p.stop), reward = p.qty * Math.abs(p.target - p.entry);
    const left = p.expires_ts ? Math.max(0, Math.round(p.expires_ts - now)) : null;
    const against = (p.skeptic && p.skeptic.reasons_against || [])[0];
    const rs = p.research;
    return `<div class="ap">
      <div class="h"><b>${L ? "Buy" : "Short"} ${p.qty} <span class="sy" data-sym="${p.symbol}" style="cursor:pointer">${p.symbol}</span></b><span class="chip b">score ${Math.round(p.score)}</span></div>
      <div class="sub">${setupName(p.setup)} · hold ${HOLD[p.timeframe] || ""}</div>
      <div class="nums"><div><span>Entry</span><b>${num(p.entry)}</b></div><div><span>Stop</span><b class="down">${num(p.stop)}</b></div><div><span>Target</span><b class="up">${num(p.target)}</b></div></div>
      <div class="rr">Risk <b class="down">${money(risk, 0)}</b> to make <b class="up">${money(reward, 0)}</b> <span class="faint">(${num(reward / Math.max(risk, 1e-9), 1)}×)</span></div>
      ${against ? `<div class="against"><b>Skeptic's worry:</b> ${esc(against)}</div>` : ""}
      ${rs ? `<div class="against"><b style="color:#ff7ad9">${esc(rs.by || "AI")}:</b> ${rs.verdict === "BUY" ? "TAKE" : esc(rs.verdict)}${rs.confidence ? ` (${rs.confidence}%)` : ""} — ${esc(rs.notes || "")}</div>` : ""}
      <div class="row"><button class="btn ok" data-approve="${p.id}">Approve</button><button class="btn no" data-reject="${p.id}">Skip</button>
        ${left != null ? `<span class="timer mono">${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left</span>` : ""}</div></div>`;
  }).join("") : `<div class="empty">Nothing needs you right now.<br><span class="faint">Trades that pass every check show up here.</span></div>`;

  $("#tab-ideas").innerHTML = S.proposals.length ? `<p class="muted" style="margin:0 0 12px">Every idea CHART found today and what SKEPTIC decided. Skipping most of them is normal — that's the safeguard working.</p>
    <table class="t"><thead><tr><th>Time</th><th>Stock</th><th>Idea</th><th class="r">Score</th><th>Bots</th><th>AI final call</th><th>Result</th><th>Why</th></tr></thead><tbody>` +
    S.proposals.map(p => { const st = STATUS[p.status] || [p.status, ""];
      return `<tr class="click" data-sym="${p.symbol}"><td class="mono">${nyT(p.ts)}</td><td><b>${p.symbol}</b></td><td>${p.side === "long" ? "Buy" : "Short"} · ${setupName(p.setup)}</td>
      <td class="r">${Math.round(p.score)}</td><td><span class="chip ${p.verdict === "BUY" ? "g" : p.verdict === "WAIT" ? "a" : "r"}">${p.verdict === "BUY" ? "passed" : p.verdict.toLowerCase()}</span></td>
      <td>${p.research ? `<span class="chip ${p.research.verdict === "BUY" ? "g" : p.research.verdict === "WAIT" ? "a" : "r"}">${p.research.verdict === "BUY" ? "TAKE" : p.research.verdict}${p.research.confidence ? " " + p.research.confidence + "%" : ""}</span>` : '<span class="faint">—</span>'}</td>
      <td><span class="chip ${st[1]}">${st[0]}</span></td><td class="muted" style="max-width:380px">${esc(shortWhy(p))}</td></tr>`; }).join("") + `</tbody></table>`
    : `<div class="empty">No ideas yet today. The desk checks the watchlist every 5 minutes from 9:45 am ET.</div>`;
}
function shortWhy(p) {
  const sk = p.skeptic || {};
  if (p.research && p.research.notes && p.research.by && p.research.by !== "you") return p.research.notes.length > 150 ? p.research.notes.slice(0, 150) + "…" : p.research.notes;
  if (p.status === "pending" || p.status === "submitted") return p.reason || "";
  const first = (sk.hard_blocks && sk.hard_blocks[0]) || (sk.reasons_against && sk.reasons_against[0]) || p.reason || "";
  return first.length > 150 ? first.slice(0, 150) + "…" : first;
}

// ------------------------------------------------------------------ my trades
async function refreshPositions() { try { S.positions = await api("/api/positions"); } catch { S.positions = []; } renderTrades(); }
async function refreshTrades() { try { S.trades = await api("/api/trades?limit=500"); } catch {} renderTrades(); }

function renderTrades() {
  const desk = S.positions.filter(p => p.trade_id), other = S.positions.filter(p => !p.trade_id);
  $("#kOpen").textContent = desk.length;
  $("#nTrades").textContent = desk.length || "";
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
  const closed = S.trades.filter(t => t.status === "closed" && t.day === today);
  const working = S.trades.filter(t => t.status === "submitted");
  let h = `<div class="sec"><h5>Open desk trades</h5>`;
  h += desk.length ? `<table class="t"><thead><tr><th>Stock</th><th>Side</th><th class="r">Shares</th><th class="r">Entry</th><th class="r">Now</th><th class="r">Profit / loss</th><th>Stop ← price → target</th><th>Time in trade</th><th></th></tr></thead><tbody>` +
    desk.map(p => {
      const lo = Math.min(p.stop, p.target), hi = Math.max(p.stop, p.target), span = hi - lo || 1;
      const at = (v) => Math.max(0, Math.min(100, (v - lo) / span * 100));
      const mins = p.entry_ts ? Math.round((Date.now() / 1000 - p.entry_ts) / 60) : null;
      const maxH = S.cfg ? S.cfg.management.max_hold_minutes[p.timeframe] : null;
      return `<tr><td><b class="sy" data-sym="${p.symbol}" style="cursor:pointer">${p.symbol}</b></td><td>${p.side === "long" ? "Long" : "Short"}</td><td class="r">${Math.abs(p.qty)}</td>
        <td class="r">${num(p.avg_entry)}</td><td class="r">${num(p.price)}</td>
        <td class="r ${cls(p.unrealized_pl)}">${sMoney(p.unrealized_pl)} <span class="faint">${p.r_now != null ? (p.r_now >= 0 ? "+" : "") + p.r_now.toFixed(1) + "R" : ""}</span></td>
        <td><div class="prog"><span class="e" style="left:${at(p.avg_entry)}%"></span><span class="m" style="left:${at(p.price)}%"></span></div>
          <div class="prog-l"><span>${num(p.stop < p.target ? p.stop : p.target)}</span><span>${num(p.stop < p.target ? p.target : p.stop)}</span></div></td>
        <td class="muted">${mins != null ? mins + " min" : "—"}${maxH ? ` <span class="faint">/ ${maxH}</span>` : ""}</td>
        <td><button class="btn sm stop" data-close="${p.symbol}">Close now</button></td></tr>`;
    }).join("") + `</tbody></table>` : `<div class="muted">No open desk trades.</div>`;
  h += `</div>`;
  if (working.length) h += `<div class="sec"><h5>Orders waiting to fill</h5>${working.map(t => `<div class="lv"><span><b>${t.symbol}</b> ${t.side} ${t.qty} @ ${num(t.planned_entry)}</span><span class="muted">cancelled automatically if not filled within 10 min</span></div>`).join("")}</div>`;
  h += `<div class="sec"><h5>Closed today</h5>` + (closed.length ? `<table class="t"><thead><tr><th>Stock</th><th>Side</th><th class="r">Entry</th><th class="r">Exit</th><th class="r">Profit / loss</th><th class="r" title="R = profit measured in units of the amount risked">R</th><th>Why it closed</th></tr></thead><tbody>` +
    closed.map(t => `<tr><td><b>${t.symbol}</b></td><td>${t.side}</td><td class="r">${num(t.entry_price)}</td><td class="r">${num(t.exit_price)}</td>
      <td class="r ${cls(t.pnl)}">${sMoney(t.pnl)}</td><td class="r ${cls(t.r_multiple)}">${t.r_multiple != null ? (t.r_multiple >= 0 ? "+" : "") + t.r_multiple.toFixed(2) : "—"}</td><td class="muted">${esc(t.exit_reason || "")}</td></tr>`).join("") + `</tbody></table>`
    : `<div class="muted">Nothing closed yet today.</div>`) + `</div>`;
  if (other.length) h += `<div class="sec"><h5>Other positions in the account <span class="faint" style="font-weight:400">— not opened by the desk, never touched by it</span></h5>` +
    other.map(p => `<div class="lv"><span><b>${p.symbol}</b> <span class="muted">${p.qty}</span></span><span class="mono ${cls(p.unrealized_pl)}">${sMoney(p.unrealized_pl)}</span></div>`).join("") + `</div>`;
  const wasOpen = !!($("#tab-trades details.more") || {}).open;
  h += `<details class="more" ${wasOpen ? "open" : ""}><summary>Full trade history</summary>${historyTable()}</details>`;
  $("#tab-trades").innerHTML = h;
}
function historyTable() {
  const ts = S.trades.filter(t => t.status === "closed");
  if (!ts.length) return `<div class="muted" style="padding:10px 0">No closed trades yet.</div>`;
  return `<table class="t" style="margin-top:8px"><thead><tr><th>Day</th><th>Stock</th><th>Idea</th><th class="r">P/L</th><th class="r">R</th><th>Why it closed</th></tr></thead><tbody>` +
    ts.map(t => `<tr><td class="mono">${t.day}</td><td><b>${t.symbol}</b></td><td>${t.side} · ${setupName(t.setup)}</td><td class="r ${cls(t.pnl)}">${sMoney(t.pnl)}</td>
      <td class="r ${cls(t.r_multiple)}">${num(t.r_multiple)}</td><td class="muted">${esc(t.exit_reason || "")}</td></tr>`).join("") + `</tbody></table>`;
}

// ------------------------------------------------------------------ performance
let perfC = null;
async function renderPerformance() {
  let p; try { p = await api("/api/performance?days=30"); } catch (e) { $("#tab-performance").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  const o = p.overall;
  const tile = (l, v, s = "", c = "") => `<div class="tile"><div class="l">${l}</div><div class="v ${c}">${v}</div>${s ? `<div class="s">${s}</div>` : ""}</div>`;
  const vsSpy = p.desk_return_pct != null && p.spy_return_pct != null ? p.desk_return_pct - p.spy_return_pct : null;
  const rows = Object.entries(p.by_setup).sort((a, b) => b[1].net_pnl - a[1].net_pnl).map(([k, s]) => `<tr><td>${setupName(k)}</td><td class="r">${s.trades}</td><td class="r">${s.win_rate}%</td>
    <td class="r ${cls(s.net_pnl)}">${sMoney(s.net_pnl)}</td><td class="r ${cls(s.expectancy_r)}">${s.expectancy_r >= 0 ? "+" : ""}${s.expectancy_r.toFixed(2)}R</td></tr>`).join("");
  $("#tab-performance").innerHTML = `
    <div class="tiles">
      ${tile("Profit, last 30 days", sMoney(o.net_pnl, 0), `${o.trades} trades`, cls(o.net_pnl))}
      ${tile("Winning trades", o.win_rate + "%", `${o.wins} won · ${o.losses} lost`)}
      ${tile("Average result", (o.expectancy_r >= 0 ? "+" : "") + o.expectancy_r.toFixed(2) + "R", "per trade, in units of risk", cls(o.expectancy_r))}
      ${tile("Profit factor", o.profit_factor ?? "—", "money won ÷ money lost")}
      ${tile("Desk vs just holding SPY", vsSpy != null ? pct(vsSpy) : "—", `desk ${p.desk_return_pct != null ? pct(p.desk_return_pct) : "—"} · SPY ${p.spy_return_pct != null ? pct(p.spy_return_pct) : "—"}`, cls(vsSpy))}
    </div>
    <div class="sec"><h5>Running profit from closed trades</h5>${p.pnl_curve.length ? '<div id="perfChart" class="perf-chart"></div>' : '<div class="muted">The curve appears after the first closed trade.</div>'}</div>
    <div class="sec"><h5>Which setups make money</h5>${rows ? `<table class="t"><thead><tr><th>Setup</th><th class="r">Trades</th><th class="r">Win rate</th><th class="r">Profit</th><th class="r">Avg result</th></tr></thead><tbody>${rows}</tbody></table>` : '<div class="muted">No closed trades yet.</div>'}</div>
    <p class="faint" style="font-size:12px">The goal for the one-month paper test: beat just holding SPY. If the desk can't do that on paper, real money won't fix it.</p>`;
  if (p.pnl_curve.length) {
    perfC = LightweightCharts.createChart($("#perfChart"), chartOpts());
    const s = perfC.addAreaSeries({ lineColor: "#5b8def", topColor: "rgba(91,141,239,.3)", bottomColor: "rgba(91,141,239,0)", lineWidth: 2 });
    const m = new Map(); p.pnl_curve.forEach(x => m.set(sh(x.time), x.value));
    s.setData([...m].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value })));
    perfC.timeScale().fitContent();
  }
}

// ------------------------------------------------------------------ settings
async function renderSettings() {
  let c; try { c = await api("/api/config"); } catch { return; }
  S.cfg = c;
  const get = (p) => p.split(".").reduce((o, k) => o?.[k], c);
  const f = (path, label, help = "", type = "number") => {
    const v = get(path);
    const input = type === "bool"
      ? `<select data-path="${path}" data-type="bool"><option value="true" ${v ? "selected" : ""}>Yes</option><option value="false" ${!v ? "selected" : ""}>No</option></select>`
      : `<input data-path="${path}" data-type="${type}" type="${type === "number" ? "number" : "text"}" step="any" value="${esc(Array.isArray(v) ? v.join(", ") : v)}">`;
    return `<div class="field"><label>${label}</label>${input}${help ? `<small>${help}</small>` : ""}</div>`;
  };
  $("#tab-settings").innerHTML = `<div class="set-grid">
    <div class="set"><h5>Desk Wallet (paper money)</h5>
      <div id="walletBox" class="muted" style="font-size:13px;margin-bottom:8px">Loading…</div>
      ${f("wallet.spread_bps", "Spread cost (in 0.01% steps)", "3 = 0.03% per round trip. Higher = tougher, more realistic fills")}
      ${f("wallet.slippage_bps", "Extra slippage per fill (in 0.01% steps)")}
      ${f("wallet.leverage", "Buying power (× balance)", "2 = positions can add up to twice the balance")}
      ${f("wallet.allow_short", "Allow short selling", "", "bool")}
      <div class="field"><label>Start over with ($)</label><input id="resetCash" type="number" step="any" min="1" value="${esc(get("wallet.start_cash") ?? 100000)}"><small>Only works when no trades are open</small></div>
      <button class="btn" id="btnReset">Reset wallet</button></div>
    <div class="set"><h5>How much to risk</h5>
      ${f("risk.risk_per_trade_pct", "Risk per trade (% of account)", "0.5% of $100k = $500 lost if the stop hits")}
      ${f("risk.max_open_positions", "Most trades open at once")}
      ${f("risk.max_trades_per_day", "Most trades per day")}
      ${f("risk.max_daily_loss_pct", "Stop for the day after losing (%)")}
      ${f("risk.max_consecutive_losses", "Stop for the day after this many losses in a row")}
      ${f("risk.allow_short", "Allow short trades (betting on a drop)", "", "bool")}</div>
    <div class="set"><h5>How picky the desk is</h5>
      ${f("chart.min_score", "Minimum chart score (0–100)", "Higher = fewer, better ideas")}
      ${f("skeptic.buy_threshold", "Score needed after SKEPTIC's checks", "Higher = SKEPTIC refuses more")}
      ${f("chart.min_reward_risk", "Minimum reward vs risk", "2 = aim to make at least twice what you risk")}
      ${f("chart.max_stop_pct", "Widest stop allowed (% from entry)")}
      ${f("skeptic.use_timemachine", "Run 3,000 simulated replays before approving", "", "bool")}</div>
    <div class="set"><h5>Managing open trades</h5>
      ${f("management.breakeven_at_r", "Move stop to entry after gaining (× risk)")}
      ${f("management.trail_start_r", "Start trailing the stop after (× risk)")}
      ${f("management.entry_timeout_minutes", "Cancel an unfilled entry after (minutes)")}
      ${f("management.max_hold_minutes.15Min", "Longest hold for 15m setups (minutes)")}
      ${f("management.max_hold_minutes.30Min", "Longest hold for 30m setups (minutes)")}
      ${f("management.max_hold_minutes.1Hour", "Longest hold for 1h setups (minutes)")}</div>
    <div class="set"><h5>Trading hours (New York time)</h5>
      ${f("session.no_entries_before", "First trade allowed at", "", "text")}
      ${f("session.no_entries_after", "Last new trade at", "", "text")}
      ${f("session.flat_by", "Close everything at", "", "text")}</div>
    <div class="set"><h5>Which stocks</h5>
      ${f("watchlist", "Always watch (comma separated)", "SPY and QQQ are used to read the market mood", "list")}
      ${f("scout.auto_pick", "Let SCOUT pick extra stocks from news & movers", "", "bool")}
      ${f("scout.max_auto_picks", "Most extra stocks per day")}
      ${f("scout.auto_min_price", "Lowest price for picked stocks ($)")}</div>
    <div class="set"><h5>AI final decision (SenseNova)</h5>
      ${f("ai.enabled", "Ask the AI for the final call", "", "bool")}
      ${f("ai.required_for_auto", "Auto mode only trades when the AI says TAKE", "", "bool")}
      <p class="muted" style="font-size:12.5px;margin:6px 0 0">${S.status && S.status.ai && S.status.ai.configured ? "Connected: " + esc(S.status.ai.provider) + " · " + esc(S.status.ai.model) : "Not connected yet: put SENSENOVA_API_KEY and SENSENOVA_MODEL in the .env file."}</p></div>
    <div class="set"><h5>Safety & data</h5><p class="muted" style="font-size:13px;margin:0">Paper money only: every order goes to the Desk Wallet, a simulated account.
      No real broker is connected, so nothing here can touch real money. Prices and news come free from Yahoo Finance, Nasdaq and Google News.</p></div>
  </div><div style="margin-top:14px"><button class="btn primary" id="btnSave">Save changes</button></div>`;
  try {
    const w = await api("/api/wallet"), a = w.account;
    const since = a.since ? new Date(a.since * 1000).toLocaleDateString() : "";
    $("#walletBox").innerHTML = `Balance <b class="mono">${money(a.equity)}</b> · started with ${money(a.start_cash, 0)}${since ? " on " + since : ""}<br>
      Total <span class="${cls(a.total_pnl)}">${sMoney(a.total_pnl)} (${a.total_pnl_pct >= 0 ? "+" : ""}${a.total_pnl_pct.toFixed(2)}%)</span> · today
      <span class="${cls(a.day_pnl)}">${sMoney(a.day_pnl)}</span> · ${w.fills.length} fill${w.fills.length === 1 ? "" : "s"}`;
  } catch (e) { $("#walletBox").textContent = "Could not read the wallet: " + e.message; }
}
async function resetWallet() {
  const cash = Number($("#resetCash").value);
  if (!(cash >= 1)) { toast("Enter a starting balance of at least $1", "err"); return; }
  if (!confirm(`Start the wallet over with ${money(cash, 0)}? Past trades stay in the history.`)) return;
  try { await api("/api/wallet/reset", { method: "POST", body: { start_cash: cash } }); toast(`Wallet reset to ${money(cash, 0)}`, "ok"); renderSettings(); refreshStatus(); }
  catch (e) { toast(e.message, "err"); }
}
async function saveSettings() {
  const c = JSON.parse(JSON.stringify(S.cfg));
  $$("#tab-settings [data-path]").forEach(el => {
    const path = el.dataset.path.split("."), t = el.dataset.type; let v = el.value;
    if (t === "number") v = Number(v); else if (t === "bool") v = v === "true"; else if (t === "list") v = v.split(",").map(x => x.trim().toUpperCase()).filter(Boolean);
    let o = c; path.slice(0, -1).forEach(k => o = o[k] = o[k] || {}); o[path[path.length - 1]] = v;
  });
  try { await api("/api/config", { method: "PUT", body: c }); toast("Saved", "ok"); renderSettings(); refreshWatch(); } catch (e) { toast(e.message, "err"); }
}

// ------------------------------------------------------------------ chat
const important = (m) => !(m.kind === "system" || /No setup|Scan done|Dashboard online|Engine (started|stopped)/.test(m.text));
async function refreshFeed() {
  let rows; try { rows = await api(`/api/feed?since=${S.lastFeed}&limit=250`); } catch { return; }
  if (!rows.length) return;
  S.lastFeed = rows[rows.length - 1].id; S.feed.push(...rows); if (S.feed.length > 500) S.feed = S.feed.slice(-500);
  renderFeed();
  if (rows.some(r => ["approval", "fill", "exit", "order"].includes(r.kind))) { refreshProposals(); refreshPositions(); refreshTrades(); }
}
function renderFeed() {
  const el = $("#feedList"), atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  const all = $("#chatAll").checked;
  const list = S.feed.filter(m => all || important(m));
  el.innerHTML = list.length ? list.map(m => `<div class="msg ${m.kind === "error" ? "err" : m.kind === "system" ? "sys" : ""}">
      <div class="h"><span class="who" style="color:${BOT[m.bot] || "#8e97a8"}">${m.bot}</span>${m.symbol ? `<span class="sy" data-sym="${m.symbol}">${m.symbol}</span>` : ""}<span class="tm">${nyT(m.ts)}</span></div>
      <div class="b">${esc(m.text)}</div></div>`).join("")
    : `<div class="empty">Quiet so far. The bots post here as they work.</div>`;
  if (atBottom || !S._fed) { el.scrollTop = el.scrollHeight; S._fed = true; }
}

// ------------------------------------------------------------------ tabs / events
function showTab(name) {
  S.tab = name; LS.set("tab", name);
  $$("#tabs button").forEach(b => b.classList.toggle("on", b.dataset.tab === name));
  $$(".tab").forEach(t => t.classList.toggle("on", t.id === "tab-" + name));
  if (name === "performance") renderPerformance();
  if (name === "settings") renderSettings();
  if (name === "trades") renderTrades();
}

function bind() {
  $("#symInput").addEventListener("keydown", e => { if (e.key === "Enter") pick(e.target.value); });
  $("#tfSeg").addEventListener("click", e => { const b = e.target.closest("button"); if (!b) return;
    S.tf = b.dataset.tf; LS.set("tf", S.tf); $$("#tfSeg button").forEach(x => x.classList.toggle("on", x === b)); loadChart(true); });
  $$("#toggles input").forEach(i => {
    i.checked = !!S.tog[i.dataset.k];
    i.onchange = () => { S.tog[i.dataset.k] = i.checked; LS.set("tog", S.tog); $("#oscWrap").classList.toggle("hidden", !S.tog.osc); loadChart(false); };
  });
  $("#oscWrap").classList.toggle("hidden", !S.tog.osc);
  $("#tabs").addEventListener("click", e => { const b = e.target.closest("button"); if (b) showTab(b.dataset.tab); });
  $("#chatAll").onchange = renderFeed;
  document.body.addEventListener("click", async e => {
    const s = e.target.closest("[data-sym]");
    if (s && !e.target.closest("button")) { e.preventDefault(); pick(s.dataset.sym); return; }
    const ap = e.target.closest("[data-approve]");
    if (ap) { ap.disabled = true;
      try { const r = await api(`/api/proposals/${ap.dataset.approve}/approve`, { method: "POST" }); toast(`Order placed in the Desk Wallet — trade #${r.trade_id}`, "ok"); }
      catch (err) { toast(err.message, "err"); }
      refreshProposals(); refreshPositions(); refreshTrades(); return; }
    const rj = e.target.closest("[data-reject]");
    if (rj) { try { await api(`/api/proposals/${rj.dataset.reject}/reject`, { method: "POST", body: {} }); toast("Skipped"); } catch (err) { toast(err.message, "err"); } refreshProposals(); return; }
    const cl = e.target.closest("[data-close]");
    if (cl) { if (!confirm(`Close ${cl.dataset.close} now at the market price?`)) return;
      try { await api(`/api/close/${cl.dataset.close}`, { method: "POST" }); toast(`Closing ${cl.dataset.close}`, "ok"); } catch (err) { toast(err.message, "err"); }
      refreshPositions(); return; }
    if (e.target.id === "btnSave") saveSettings();
    if (e.target.id === "btnReset") resetWallet();
  });
  $("#modeSwitch").addEventListener("click", async e => {
    const b = e.target.closest("button"); if (!b || b.classList.contains("on")) return;
    if (b.dataset.mode === "auto" && !confirm("Let the desk place PAPER trades by itself whenever every check passes?\n\nYou can switch back any time.")) return;
    try { await api("/api/mode", { method: "POST", body: { mode: b.dataset.mode } }); toast(b.dataset.mode === "auto" ? "The desk now trades itself (paper)" : "You approve every trade", "ok"); refreshStatus(); }
    catch (err) { toast(err.message, "err"); }
  });
  $("#btnScan").onclick = async () => { try { const r = await api("/api/scan", { method: "POST" }); toast(r.started ? "Checking the watchlist now…" : r.reason); refreshStatus(); } catch (e) { toast(e.message, "err"); } };
  $("#btnKill").onclick = async () => {
    if (!confirm("Stop everything?\n\n• Cancel the desk's waiting orders\n• Close the desk's open trades at market\n• No new trades until you press Resume\n\nPositions you opened yourself are not touched.")) return;
    try { await api("/api/kill", { method: "POST" }); toast("Desk stopped", "err"); } catch (e) { toast(e.message, "err"); }
    refreshStatus(); refreshPositions();
  };
  $("#btnResume").onclick = async () => { await api("/api/resume", { method: "POST" }); toast("Desk resumed", "ok"); refreshStatus(); };
  $("#btnEditWatch").onclick = () => { showTab("settings"); };
  $("#feedForm").onsubmit = async e => { e.preventDefault(); const t = $("#feedInput").value.trim(); if (!t) return;
    $("#feedInput").value = ""; await api("/api/feed", { method: "POST", body: { text: t, symbol: S.sym } }); refreshFeed(); };
}

// ------------------------------------------------------------------ boot
function measureTop() { document.documentElement.style.setProperty("--topH", $(".top").offsetHeight + "px"); }

async function boot() {
  measureTop(); window.addEventListener("resize", measureTop);
  initCharts(); bind();
  $$("#tfSeg button").forEach(b => b.classList.toggle("on", b.dataset.tf === S.tf));
  $("#symInput").value = S.sym;
  const tick = () => { $("#nyClock").textContent = new Date().toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit", second: "2-digit" }) + " ET"; };
  tick(); setInterval(tick, 1000);
  try { S.cfg = await api("/api/config"); } catch {}
  await refreshStatus();
  await Promise.all([refreshPositions(), refreshProposals(), refreshTrades()]);
  showTab(S.tab);
  refreshWatch(); refreshFeed();
  await loadChart(true); analyze();
  setInterval(refreshStatus, 5000); setInterval(refreshFeed, 3000); setInterval(refreshPositions, 5000);
  setInterval(refreshProposals, 5000); setInterval(refreshWatch, 15000); setInterval(refreshTrades, 15000);
  setInterval(() => loadChart(false), 30000);
}
boot();
})();
