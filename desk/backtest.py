"""BACKTEST: replay the desk's exact rules over past days and see what would have happened.

    .venv/Scripts/python.exe -m desk backtest --start 2026-07-01 --end 2026-11-19 --cash 100

Phase 1 (slow, parallel, cached on disk): every 5 minutes of every past session, CHART analyses each stock
with the live code (desk/analysis.py), seeing only bars that had closed by then.
Phase 2 (fast): those ideas go through the live SKEPTIC and SIZER code with the desk's state at that moment
(open trades, trades today, loss streak, day P&L). Entries and exits are simulated minute by minute with the
Desk Wallet's pessimistic fill rules and MANAGER's exit rules (breakeven, trailing stop, time stop,
"not working" exit, flat by 15:55).

The same as live: SCOUT -> CHART -> SKEPTIC -> SIZER -> EXECUTOR -> MANAGER rules, thresholds, sessions, limits.
Different, and why:
- NEWS: Benzinga headlines as they were at that moment (Alpaca, data only) + the real Nasdaq earnings calendar.
  Yahoo/Google headlines are not used (no history).
- Time Machine odds: skipped (its script only reads the most recent 60 days, it cannot replay the past).
- SenseNova: skipped (a model may already know what happened next). Judge it on live paper results.
- SCOUT's own picks: approximated as the day's biggest liquid movers from a fixed list (UNIVERSE), refreshed
  every 30 minutes, because Yahoo's movers/trending lists have no history.
- Indicators are computed once over the whole history (only the slowest averages differ, very slightly).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import pickle
import random
import time
import types
from pathlib import Path

import pandas as pd

from . import clock, config

CACHE = config.DATA_DIR / "backtest"
MINUTES = {"5Min": 5, "15Min": 15, "30Min": 30, "1Hour": 60}
# liquid, popular US stocks SCOUT's picks are drawn from in a backtest (the watchlist is always included)
UNIVERSE = [
    "JPM", "BAC", "WFC", "GS", "MS", "C", "V", "MA", "PYPL", "XYZ", "SHOP", "UBER", "ABNB", "DIS", "NKE", "SBUX",
    "MCD", "WMT", "COST", "TGT", "HD", "LOW", "KO", "PEP", "PG", "JNJ", "PFE", "MRK", "LLY", "UNH", "ABBV", "CVS",
    "XOM", "CVX", "OXY", "BA", "CAT", "DE", "GE", "F", "GM", "RIVN", "INTC", "QCOM", "TXN", "ARM", "ORCL", "CRM",
    "ADBE", "NOW", "SNOW", "PANW", "CRWD", "NET", "DDOG", "MDB", "ZS", "DELL", "IBM", "CSCO", "ANET", "MRVL", "LRCX",
    "AMAT", "KLAC", "TSM", "BABA", "PDD", "JD", "NIO", "MSTR", "MARA", "RIOT", "HOOD", "SOFI", "RBLX", "SNAP", "PINS",
    "ROKU", "DKNG", "CVNA", "AFRM", "UPST", "ENPH", "FSLR", "IONQ", "RGTI", "PSX", "NBIS", "INTU", "LULU", "TTD",
]


def _utc(d: dt.date, hh: int = 0) -> dt.datetime:
    return dt.datetime(d.year, d.month, d.day, hh, tzinfo=dt.timezone.utc)


def _key(*parts) -> str:
    return hashlib.md5(json.dumps([str(p) for p in parts]).encode()).hexdigest()[:10]


def _code_version() -> str:
    """Phase-1 results are reused only while the chart code is unchanged."""
    root = Path(__file__).parent
    return _key(*[(root / f).stat().st_mtime for f in ("analysis.py", "patterns.py", "indicators.py")])


# ------------------------------------------------------------------ history (Alpaca SIP, data only)

def load_history(symbols: list[str], start: dt.date, end: dt.date, log=print) -> Path:
    f = CACHE / f"hist_{start}_{end}_{_key(sorted(symbols))}.pkl"
    if f.exists():
        return f
    from . import data
    CACHE.mkdir(parents=True, exist_ok=True)
    e = _utc(end + dt.timedelta(days=1))
    H = {"5Min": {}, "1Day": {}}
    for i in range(0, len(symbols), 20):
        grp = symbols[i:i + 20]
        log(f"  downloading history {i + 1}-{i + len(grp)} of {len(symbols)} stocks...")
        H["5Min"].update(data.history(grp, "5Min", _utc(start - dt.timedelta(days=75)), e))
        H["1Day"].update(data.history(grp, "1Day", _utc(start - dt.timedelta(days=430)), e))
    f.write_bytes(pickle.dumps(H))
    return f


_m1: dict[str, pd.DataFrame] = {}


def minute_bars(sym: str, start: dt.date, end: dt.date) -> pd.DataFrame:
    """1-minute regular-session bars for the whole period, cached on disk (used for fills and exits)."""
    if sym in _m1:
        return _m1[sym]
    f = CACHE / f"m1_{sym}_{start}_{end}.pkl"
    if f.exists():
        _m1[sym] = pickle.loads(f.read_bytes())
        return _m1[sym]
    from . import data
    d = data.history([sym], "1Min", _utc(start), _utc(end + dt.timedelta(days=1))).get(sym)
    d = d if d is not None else pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    f.write_bytes(pickle.dumps(d))
    _m1[sym] = d
    return d


# ------------------------------------------------------------------ replaying the live code in the past

def _install(H: dict) -> dict:
    """Point the desk's data layer and clock at the past. Returns the simulation state {"now": ...}."""
    from . import data
    from . import indicators as ind
    sim = {"now": None}
    resampled: dict[tuple, pd.DataFrame | None] = {}
    enriched: dict[tuple, pd.DataFrame] = {}
    orig_enrich = ind.enrich

    def raw(sym, tf):
        if tf in ("5Min", "1Day"):
            return H[tf].get(sym)
        k = (sym, tf)
        if k not in resampled:
            d = H["5Min"].get(sym)
            resampled[k] = None if d is None else data._resample(d, MINUTES[tf])
        return resampled[k]

    def enrich(df, intraday=True):
        key = df.attrs.get("bt")
        if key and len(df):
            if key not in enriched:
                enriched[key] = orig_enrich(raw(*key), intraday=key[1] != "1Day")
            out = enriched[key].loc[df.index[0]:df.index[-1]].copy()
            if key[1] != "1Day":
                # relative volume depends on how many past sessions are in the window: recompute it on the
                # same window the live desk uses, so the replay sees exactly what the live desk saw
                out["rvol"] = ind.rvol(df)
            return out
        return orig_enrich(df, intraday)

    def bars(sym, tf="5Min", days=None):
        sym = sym.upper()
        d = raw(sym, tf)
        if d is None or d.empty:
            out = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        else:
            now = pd.Timestamp(sim["now"])
            days = days or data.LOOKBACK_DAYS.get(tf, 10)
            lo = (now.normalize() if tf == "1Day" else now) - pd.Timedelta(days=days)
            out = d[(d.index >= lo) & (d.index <= now)].copy(deep=False)
        out.attrs = {"bt": (sym, tf)}
        return out

    def snapshot(syms):
        out = {}
        now = pd.Timestamp(sim["now"])
        for s in syms:
            d5 = bars(s, "5Min", 6)
            d5 = d5[d5.index + pd.Timedelta(minutes=5) <= now]
            if d5.empty:
                continue
            last = float(d5["close"].iloc[-1])
            dd = raw(s.upper(), "1Day")
            prev = dd[dd.index.date < d5.index[-1].date()]["close"] if dd is not None else []
            pc = float(prev.iloc[-1]) if len(prev) else None
            out[s] = {"symbol": s, "price": last, "prev_close": pc, "change_pct": (last / pc - 1) * 100 if pc else None}
        return out

    data.bars = bars
    data.bars_multi = lambda syms, tf="5Min", days=None: {s.upper(): bars(s, tf, days) for s in syms}
    data.snapshot = snapshot
    ind.enrich = enrich
    clock.now = lambda: sim["now"]
    sim["raw"] = raw
    return sim


def _day_index(H: dict) -> dict:
    """{symbol: {date: today's 5-minute bars}} for fast mover ranking."""
    out = {}
    for s, d in H["5Min"].items():
        if d is not None and len(d):
            out[s] = {k: g for k, g in d.groupby(d.index.date)}
    return out


def _approx_picks(H, by_day, day, now, watch, cfg) -> list[str]:
    """SCOUT's own picks, approximated: today's biggest liquid movers from UNIVERSE at this moment."""
    sc = cfg["scout"]
    rows = []
    for s in UNIVERSE:
        if s in watch:
            continue
        g = by_day.get(s, {}).get(day)
        dd = H["1Day"].get(s)
        if g is None or dd is None:
            continue
        g = g[g.index + pd.Timedelta(minutes=5) <= now]
        prev = dd[dd.index.date < day]
        if g.empty or len(prev) < cfg["chart"].get("min_history_days", 10):
            continue
        price, pc = float(g["close"].iloc[-1]), float(prev["close"].iloc[-1])
        dv = float((prev["close"] * prev["volume"]).iloc[-20:].mean())
        chg = (price / pc - 1) * 100
        if price < sc.get("auto_min_price", 10) or dv < sc.get("min_dollar_volume", 50e6):
            continue
        if not (sc.get("min_move_pct", 3) <= abs(chg) <= sc.get("max_move_pct", 40)):
            continue
        rows.append((min(abs(chg), 20) / 4 + min(dv / 1e9, 3) + 0.5, s))
    rows.sort(reverse=True)
    return [s for _, s in rows[:sc.get("max_auto_picks", 8)]]


def _scan_times(day: dt.date, cfg: dict) -> list[pd.Timestamp]:
    out = []
    t = pd.Timestamp(f"{day} 09:35", tz=clock.NY)
    end = pd.Timestamp(f"{day} 16:00", tz=clock.NY)
    while t < end:
        if clock.entries_allowed(cfg, (t + pd.Timedelta(seconds=20)).to_pydatetime()):
            out.append(t + pd.Timedelta(seconds=20))
        t += pd.Timedelta(minutes=5)
    return out


def _light(a: dict) -> dict:
    """The parts of CHART's analysis that SKEPTIC and the report need."""
    keep = {k: a.get(k) for k in ("symbol", "price", "day", "regime", "mtf_bias")}
    keep["timeframes"] = {tf: {k: v for k, v in r.items() if k in (
        "ok", "trend_score", "bias", "strength", "rsi", "adx", "rvol", "atr", "vwap_dist_atr", "above_vwap",
        "candles", "structure", "squeeze")} for tf, r in a["timeframes"].items()}
    return keep


def _phase1_task(args) -> tuple[list[dict], dict]:
    hist_file, days, cfg, use_picks = args
    H = pickle.loads(Path(hist_file).read_bytes())
    sim = _install(H)
    from . import analysis
    by_day = _day_index(H) if use_picks else {}
    proxies = set(cfg.get("market_proxies", []))
    watch = [s for s in cfg["watchlist"] if s not in proxies]
    out, picks_log = [], {}
    for day in days:
        picks, slot = [], None
        for t in _scan_times(day, cfg):
            sim["now"] = t.to_pydatetime()
            if use_picks and (t.hour, t.minute // 30) != slot:
                slot = (t.hour, t.minute // 30)
                picks = _approx_picks(H, by_day, day, t, set(cfg["watchlist"]), cfg)
                picks_log.setdefault(str(day), [])
                picks_log[str(day)] = sorted(set(picks_log[str(day)]) | set(picks))
            regime = analysis.market_regime(cfg, t)
            for order, sym in enumerate(watch + [p for p in picks if p not in watch]):
                if sym not in H["5Min"]:
                    continue
                try:
                    a = analysis.analyze(sym, cfg, regime, as_of=t)
                except Exception:
                    continue
                if a.get("ok") and a.get("best"):
                    out.append({"t": t, "symbol": sym, "order": order, "best": a["best"], "a": _light(a)})
    return out, picks_log


def phase1(start: dt.date, end: dt.date, cfg: dict, use_picks: bool = True, workers: int = 4, log=print) -> dict:
    """Every idea CHART would have produced, with its score (cached on disk)."""
    cfg = json.loads(json.dumps(cfg))
    cfg["chart"]["min_score"] = 0          # keep every idea; each test applies its own bar later
    proxies = cfg.get("market_proxies", ["SPY", "QQQ"])
    symbols = list(dict.fromkeys(cfg["watchlist"] + list(proxies) + (UNIVERSE if use_picks else [])))
    rules = {k: cfg[k] for k in ("chart", "session", "scout", "watchlist")}
    f = CACHE / f"phase1_{start}_{end}_{_key(rules, use_picks, _code_version())}.pkl"
    if f.exists():
        log("Using saved chart replays from an earlier run.")
        return pickle.loads(f.read_bytes())
    log(f"Downloading full-market history for {len(symbols)} stocks (one time, then cached)...")
    hist = load_history(symbols, start, end, log)
    H = pickle.loads(hist.read_bytes())
    spy = H["5Min"].get("SPY")
    days = sorted({d for d in spy.index.date if start <= d <= end}) if spy is not None else []
    del H
    log(f"Replaying {len(days)} trading days with {workers} workers (CHART every 5 minutes, every stock)...")
    n = max(1, min(len(days), workers * 3))
    chunks = [days[i::n] for i in range(n)]
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from concurrent.futures.process import BrokenProcessPool
    # each finished part is saved on its own, so a crash or Ctrl+C resumes where it stopped
    parts = {i: f.with_name(f"{f.stem}_part{i}of{n}.pkl") for i, c in enumerate(chunks) if c}
    t0, cands, picks_log = time.time(), [], {}
    todo = [i for i, pf in parts.items() if not pf.exists()]
    for i, pf in parts.items():
        if pf.exists():
            c, pl = pickle.loads(pf.read_bytes())
            cands += c
            picks_log.update(pl)
    if len(todo) < len(parts):
        log(f"  {len(parts) - len(todo)}/{len(parts)} parts already saved from an earlier run, {len(todo)} to go")
    done = 0
    try:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_phase1_task, (str(hist), chunks[i], cfg, use_picks)): i for i in todo}
            for fu in as_completed(futs):
                c, pl = fu.result()
                parts[futs[fu]].write_bytes(pickle.dumps((c, pl)))
                cands += c
                picks_log.update(pl)
                done += 1
                el = time.time() - t0
                log(f"  {len(parts) - len(todo) + done}/{len(parts)} parts done, {el / 60:.1f} min so far, "
                    f"about {el / done * (len(todo) - done) / 60:.0f} min left")
    except BrokenProcessPool:
        raise SystemExit("\nA worker was killed - the PC most likely ran out of memory (each worker needs about "
                         "1.2 GB).\nFinished parts are saved. Close other programs and run the same command again "
                         "with fewer workers, e.g. --workers 1. It resumes where it stopped.")
    cands.sort(key=lambda c: (c["t"], c["order"]))
    res = {"start": start, "end": end, "days": days, "cands": cands, "picks": picks_log, "use_picks": use_picks}
    f.write_bytes(pickle.dumps(res))
    for pf in parts.values():
        pf.unlink(missing_ok=True)
    return res


# ------------------------------------------------------------------ phase 2: the desk's decisions + the wallet

class Sim:
    """The desk's state while replaying: proposals, trades, cash, the day's counters."""

    def __init__(self, cash: float):
        self.cash = cash
        self.start_cash = cash
        self.proposals: list[dict] = []
        self.trades: list[dict] = []
        self.t: pd.Timestamp | None = None
        self.day_start = cash

    def state(self) -> dict:
        day = self.t.date()
        today = [x for x in self.trades if x["day"] == day]
        closed = [x for x in today if x["status"] == "closed"]
        streak = 0
        for x in sorted(closed, key=lambda x: x["exit_t"], reverse=True):
            if x["pnl"] < 0:
                streak += 1
            else:
                break
        live = [x for x in today if x["status"] in ("open", "submitted")]
        return {"trades_today": len([x for x in today if x["status"] in ("open", "closed")]),
                "open_symbols": sorted({x["symbol"] for x in live}), "open_count": len(live),
                "realized_pnl": sum(x["pnl"] for x in closed), "loss_streak": streak}


def _costs(price: float, w: dict) -> float:
    half = max(0.005, price * w.get("spread_bps", 3) / 2 / 1e4)
    return half + price * w.get("slippage_bps", 2) / 1e4


def _px(p: float) -> float:
    return round(float(p), 2) if p >= 1 else round(float(p), 4)


def _hist_news(sym: str, t: pd.Timestamp, cache: dict) -> dict:
    from . import alpaca_data, news
    k = (sym, t.floor("15min"))
    if k not in cache:
        try:
            items = news.prepare(alpaca_data.news([sym], hours=24, as_of=t.to_pydatetime(), limit=30))
        except Exception:
            items = []
        cache[k] = news.brief(sym, items=items)
    return cache[k]


def _manage_minutes(tr: dict, m1: pd.DataFrame, until: pd.Timestamp, cfg: dict) -> None:
    """Walk one trade through 1-minute bars up to `until`: fills (wallet rules), then MANAGER's rules."""
    w, mg = cfg.get("wallet", {}), cfg["management"]
    side = 1 if tr["side"] == "long" else -1
    bars = m1[(m1.index >= tr["cursor"]) & (m1.index + pd.Timedelta(minutes=1) <= until)]
    flat_at = pd.Timestamp(f"{tr['day']} {cfg['session'].get('flat_by', '15:55')}", tz=clock.NY)
    for ts, b in bars.iterrows():
        tr["cursor"] = ts + pd.Timedelta(minutes=1)
        end = ts + pd.Timedelta(minutes=1)
        lo, hi, op, cl = float(b["low"]), float(b["high"]), float(b["open"]), float(b["close"])
        if tr["status"] == "submitted":
            if ts >= tr["first_bar"]:
                lp = tr["planned_entry"]
                if side > 0 and lo <= lp - 0.01:
                    tr.update(status="open", entry_price=min(lp, op), entry_t=end, stop_active=ts, target_active=end)
                elif side < 0 and hi >= lp + 0.01:
                    tr.update(status="open", entry_price=max(lp, op), entry_t=end, stop_active=ts, target_active=end)
            if tr["status"] == "submitted":
                age = (end - tr["submitted_t"]).total_seconds() / 60
                if age > mg["entry_timeout_minutes"] or not clock.entries_allowed(cfg, end.to_pydatetime()):
                    tr.update(status="cancelled", exit_reason="entry not filled in time")
                    return
                continue
        if tr["status"] != "open":
            return
        # protective stop first (also in the bar the entry filled), then the target from the next bar
        sp = tr["stop"]
        hit_stop = ts >= tr["stop_active"] and ((side > 0 and lo <= sp) or (side < 0 and hi >= sp))
        if hit_stop:
            px = (min(sp, op) - _costs(sp, w)) if side > 0 else (max(sp, op) + _costs(sp, w))
            moved = abs(tr["stop"] - tr["initial_stop"]) > 1e-6
            _close(tr, px, end, "trailing stop" if moved else "stop loss")
            return
        tp = tr["target"]
        if ts >= tr["target_active"] and ((side > 0 and hi >= tp + 0.01) or (side < 0 and lo <= tp - 0.01)):
            _close(tr, max(tp, op) if side > 0 else min(tp, op), end, "target hit")
            return
        # MANAGER at the end of the minute
        risk = abs(tr["planned_entry"] - tr["initial_stop"]) or 1e-9
        r_now = (cl - tr["entry_price"]) * side / risk
        tr["mfe_r"] = max(tr["mfe_r"], r_now)
        tr["mae_r"] = min(tr["mae_r"], r_now)
        mkt = cl - _costs(cl, w) if side > 0 else cl + _costs(cl, w)
        if end >= flat_at:
            _close(tr, mkt, end, "flat by the close")
            return
        held = (end - tr["entry_t"]).total_seconds() / 60
        max_hold = mg["max_hold_minutes"].get(tr["timeframe"], 120)
        if held >= max_hold:
            _close(tr, mkt, end, f"time stop ({tr['timeframe']} horizon)")
            return
        if held >= mg["stale_after_fraction"] * max_hold and r_now < mg["stale_min_r"] and tr["mfe_r"] < 1.0:
            _close(tr, mkt, end, "not working")
            return
        new = None
        if r_now >= mg["breakeven_at_r"] and (tr["stop"] - tr["entry_price"]) * side < 0:
            new = tr["entry_price"] + side * 0.01
        if r_now >= mg["trail_start_r"] and tr.get("atr5"):
            trail = cl - side * mg["trail_atr_mult"] * tr["atr5"]
            base = new if new is not None else tr["stop"]
            if (trail - base) * side > 0.02:
                new = trail
        if new is not None and (new - tr["stop"]) * side > 0.009:
            tr["stop"] = round(new, 2)
            tr["stop_active"] = end              # a moved stop only counts from the next bar


def _close(tr: dict, px: float, t: pd.Timestamp, reason: str) -> None:
    side = 1 if tr["side"] == "long" else -1
    px = _px(px)
    risk = abs(tr["planned_entry"] - tr["initial_stop"]) or 1e-9
    tr.update(status="closed", exit_price=px, exit_t=t, exit_reason=reason,
              pnl=(px - tr["entry_price"]) * side * tr["qty"], r=(px - tr["entry_price"]) * side / risk)


def simulate(p1: dict, cfg: dict, cash: float, log=print) -> dict:
    """Run the desk's live SKEPTIC/SIZER/EXECUTOR/MANAGER rules over CHART's replayed ideas."""
    from . import analysis, sizer, skeptic, yahoo
    sim = Sim(cash)
    start, end = p1["start"], p1["end"]
    w = cfg.get("wallet", {})
    news_cache: dict = {}
    # point SKEPTIC's clock, state and memory at the simulation
    clock.now = lambda: sim.t.to_pydatetime()
    skeptic.state_today = sim.state
    skeptic.time = types.SimpleNamespace(time=lambda: sim.t.timestamp())
    skeptic.store = types.SimpleNamespace(rows=lambda sql, args: [
        p for p in sim.proposals if p["symbol"] == args[0] and p["side"] == args[1] and p["ts"] > args[2]
        and p["status"] not in ("rejected", "expired", "skipped")])
    quotes = yahoo.quotes(sorted({c["symbol"] for c in p1["cands"]}))   # only used for the liquidity check
    yahoo.quotes = lambda syms, ttl=20: {s: quotes.get(s, {}) for s in syms}
    by_t: dict[pd.Timestamp, list[dict]] = {}
    for c in p1["cands"]:
        by_t.setdefault(c["t"], []).append(c)
    counts = {"ideas": 0, "skeptic_buy": 0, "skeptic_wait": 0, "skeptic_skip": 0, "sized_zero": 0,
              "not_chasing": 0, "placed": 0}
    min_score = cfg["chart"]["min_score"]
    for day in p1["days"]:
        sim.day_start = sim.cash
        times = sorted(t for t in by_t if t.date() == day)
        flat = pd.Timestamp(f"{day} 16:00", tz=clock.NY)
        for t in times + [flat]:
            # 1) let the market run up to this moment for every live trade
            for tr in sim.trades:
                if tr["status"] in ("submitted", "open"):
                    _manage_minutes(tr, minute_bars(tr["symbol"], start, end), t, cfg)
            if t == flat:
                break
            sim.t = t
            # 2) the scan: each idea through dedupe -> NEWS -> SKEPTIC -> SIZER -> EXECUTOR
            for c in by_t[t]:
                best, a, sym = c["best"], c["a"], c["symbol"]
                if best["score"] < min_score:
                    continue
                if any(p["symbol"] == sym and p["side"] == best["side"] and p["setup"] == best["setup"]
                       and p["ts"] > t.timestamp() - 1800 for p in sim.proposals):
                    continue
                counts["ideas"] += 1
                nb = _hist_news(sym, t, news_cache)
                acct = _account(sim, t, w, start, end)
                sk = skeptic.review(best, a, nb, cfg, acct)
                sz = {"qty": 0}
                if sk["verdict"] == "BUY":
                    sz = sizer.size(best, acct, sk, cfg, clock.phase(cfg))
                counts[{"BUY": "skeptic_buy", "WAIT": "skeptic_wait", "SKIP": "skeptic_skip"}[sk["verdict"]]] += 1
                status = "pending" if sk["verdict"] == "BUY" and sz["qty"] > 0 else "skipped" if sk["verdict"] == "SKIP" else "watch"
                prop = {"ts": t.timestamp(), "symbol": sym, "side": best["side"], "setup": best["setup"], "status": status}
                sim.proposals.append(prop)
                if sk["verdict"] == "BUY" and sz["qty"] <= 0:
                    counts["sized_zero"] += 1
                if status != "pending":
                    continue
                # EXECUTOR: never chase more than 0.3R past the planned entry
                m1 = minute_bars(sym, start, end)
                last = m1[m1.index + pd.Timedelta(minutes=1) <= t]
                if last.empty or last.index[-1].date() != day:
                    prop["status"] = "expired"
                    continue
                price = float(last["close"].iloc[-1])
                side = 1 if best["side"] == "long" else -1
                risk = abs(best["entry"] - best["stop"])
                if (price - best["entry"]) * side > 0.3 * risk or (price - best["stop"]) * side <= 0:
                    prop["status"] = "expired"
                    counts["not_chasing"] += 1
                    continue
                prop["status"] = "submitted"
                counts["placed"] += 1
                tr = {"day": day, "month": t.strftime("%Y-%m"), "symbol": sym, "side": best["side"], "setup": best["setup"],
                      "timeframe": best["timeframe"], "chart_score": best["score"], "skeptic_score": sk["score"],
                      "qty": sz["qty"], "planned_entry": best["entry"], "stop": best["stop"], "initial_stop": best["stop"],
                      "target": best["target"], "rr": best.get("rr"), "submitted_t": t, "status": "submitted",
                      "cursor": t.floor("min"), "first_bar": t.floor("min") + pd.Timedelta(minutes=1),
                      "mfe_r": 0.0, "mae_r": 0.0, "pnl": 0.0, "r": 0.0, "equity_at_entry": acct["equity"],
                      "atr5": (a["timeframes"].get("5Min") or {}).get("atr")}
                cst = _costs(price, w)
                if (side > 0 and price + cst <= best["entry"]) or (side < 0 and price - cst >= best["entry"]):
                    tr.update(status="open", entry_price=_px(price + side * cst), entry_t=t,
                              stop_active=t.floor("min"), target_active=t.floor("min") + pd.Timedelta(minutes=1))
                sim.trades.append(tr)
        for tr in sim.trades:                        # book the day's closed trades into the cash
            if tr["status"] == "closed" and not tr.get("booked"):
                sim.cash += tr["pnl"]
                tr["booked"] = True
    done = [t for t in sim.trades if t["status"] == "closed"]
    return {"trades": done, "counts": counts, "end_cash": sim.cash, "start_cash": cash}


def _account(sim: Sim, t: pd.Timestamp, w: dict, start, end) -> dict:
    open_pl, gross = 0.0, 0.0
    for tr in sim.trades:
        if tr["status"] == "closed" and not tr.get("booked"):
            open_pl += tr["pnl"]                     # closed today, booked into cash at the end of the day
        if tr["status"] == "open":
            m1 = minute_bars(tr["symbol"], start, end)
            last = m1[m1.index + pd.Timedelta(minutes=1) <= t]
            px = float(last["close"].iloc[-1]) if len(last) else tr["entry_price"]
            side = 1 if tr["side"] == "long" else -1
            open_pl += (px - tr["entry_price"]) * side * tr["qty"]
            gross += abs(px * tr["qty"])
    equity = sim.cash + open_pl
    return {"equity": equity, "day_pnl": equity - sim.day_start,
            "buying_power": max(0.0, equity * w.get("leverage", 2) - gross)}


# ------------------------------------------------------------------ the report

def _stats(trades: list[dict]) -> dict:
    n = len(trades)
    if not n:
        return {"trades": 0, "wins": 0, "win_rate": 0, "pnl": 0.0, "total_r": 0.0, "avg_r": 0.0, "profit_factor": None}
    wins = [t for t in trades if t["pnl"] > 0]
    gw = sum(t["pnl"] for t in wins)
    gl = -sum(t["pnl"] for t in trades if t["pnl"] < 0)
    return {"trades": n, "wins": len(wins), "win_rate": round(len(wins) / n * 100, 1), "pnl": round(sum(t["pnl"] for t in trades), 2),
            "total_r": round(sum(t["r"] for t in trades), 2), "avg_r": round(sum(t["r"] for t in trades) / n, 3),
            "profit_factor": round(gw / gl, 2) if gl > 0 else None}


def random_months(trades: list[dict], per_month: int = 10, draws: int = 10000, seed: int = 7) -> dict:
    """Pick `per_month` random trades from each month's trades, add them up; repeat many times."""
    rng = random.Random(seed)
    by_m: dict[str, list[dict]] = {}
    for t in trades:
        by_m.setdefault(t["month"], []).append(t)
    totals_pnl, totals_r = [], []
    for _ in range(draws):
        p = r = 0.0
        for m, ts in by_m.items():
            pick = rng.sample(ts, min(per_month, len(ts)))
            p += sum(x["pnl"] for x in pick)
            r += sum(x["r"] for x in pick)
        totals_pnl.append(p)
        totals_r.append(r)
    totals_pnl.sort()
    totals_r.sort()
    q = lambda xs, f: xs[min(len(xs) - 1, int(f * len(xs)))]
    example = {m: rng.sample(ts, min(per_month, len(ts))) for m, ts in sorted(by_m.items())}
    return {"per_month": per_month, "draws": draws, "months": {m: len(ts) for m, ts in sorted(by_m.items())},
            "pnl": {"avg": round(sum(totals_pnl) / draws, 2), "worst_10pct": round(q(totals_pnl, 0.1), 2),
                    "median": round(q(totals_pnl, 0.5), 2), "best_10pct": round(q(totals_pnl, 0.9), 2),
                    "chance_profit_pct": round(sum(1 for x in totals_pnl if x > 0) / draws * 100, 1)},
            "r": {"avg": round(sum(totals_r) / draws, 2), "worst_10pct": round(q(totals_r, 0.1), 2),
                  "best_10pct": round(q(totals_r, 0.9), 2)},
            "example": {m: [{"day": str(x["day"]), "symbol": x["symbol"], "side": x["side"], "pnl": round(x["pnl"], 2),
                             "r": round(x["r"], 2)} for x in xs] for m, xs in example.items()}}


def spy_return(start: dt.date, end: dt.date) -> float | None:
    try:
        f = next(CACHE.glob(f"hist_{start}_{end}_*.pkl"))
        d = pickle.loads(f.read_bytes())["1Day"]["SPY"]
        before = d[d.index.date < start]["close"]
        last = d[d.index.date <= end]["close"]
        return round((float(last.iloc[-1]) / float(before.iloc[-1]) - 1) * 100, 2)
    except Exception:
        return None


def run(start: dt.date, end: dt.date, cash: float = 100.0, thresholds=(70, 65, 60, 50), per_month: int = 10,
        use_picks: bool = True, workers: int = 4, log=print) -> dict:
    base = config.load()
    p1 = phase1(start, end, base, use_picks, workers, log)
    log(f"CHART produced {len(p1['cands'])} candidate moments. Running the desk's decisions...")
    out = {"start": str(start), "end": str(end), "cash": cash, "days": len(p1["days"]), "use_picks": use_picks,
           "spy_return_pct": spy_return(start, end), "variants": {}}
    for th in thresholds:
        cfg = json.loads(json.dumps(base))
        cfg["skeptic"]["buy_threshold"] = th
        cfg["skeptic"]["wait_threshold"] = min(cfg["skeptic"]["wait_threshold"], th)
        res = simulate(p1, cfg, cash, log)
        tr = res["trades"]
        months = {}
        for t in tr:
            months.setdefault(t["month"], []).append(t)
        by = lambda k: {v: _stats([t for t in tr if t[k] == v]) for v in sorted({t[k] for t in tr})}
        out["variants"][str(th)] = {
            "label": f"SKEPTIC bar {th}" + (" (current setting)" if th == base["skeptic"]["buy_threshold"] else ""),
            "overall": _stats(tr), "months": {m: _stats(v) for m, v in sorted(months.items())},
            "end_cash": round(res["end_cash"], 2), "return_pct": round((res["end_cash"] / cash - 1) * 100, 2),
            "funnel": res["counts"], "by_setup": by("setup"), "by_timeframe": by("timeframe"), "by_side": by("side"),
            "by_exit": {k: len([t for t in tr if t["exit_reason"].split(" (")[0] == k])
                        for k in sorted({t["exit_reason"].split(" (")[0] for t in tr})},
            "random": random_months(tr, per_month) if tr else None,
            "trades": [{k: (str(v) if isinstance(v, (pd.Timestamp, dt.date)) else v) for k, v in t.items()
                        if k in ("day", "symbol", "side", "setup", "timeframe", "chart_score", "skeptic_score", "qty",
                                 "entry_price", "exit_price", "exit_reason", "pnl", "r", "mfe_r", "entry_t", "exit_t")}
                       for t in tr],
        }
        v = out["variants"][str(th)]["overall"]
        log(f"  bar {th}: {v['trades']} trades, win rate {v['win_rate']}%, total {v['total_r']:+.2f}R, ${v['pnl']:+.2f}")
    f = CACHE / f"report_{start}_{end}_{int(time.time())}.json"
    f.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    out["file"] = str(f)
    return out


def summary(r: dict) -> str:
    """Plain-English report of a backtest run."""
    L = ["", f"BACKTEST {r['start']} to {r['end']}: {r['days']} trading days, start ${r['cash']:,.2f}"
         + (" (watchlist + approximated SCOUT picks)" if r["use_picks"] else " (watchlist only)"),
         f"Just holding SPY over the same period: {r['spy_return_pct']:+.2f}%" if r.get("spy_return_pct") is not None else ""]
    for th, v in r["variants"].items():
        o = v["overall"]
        L.append("")
        L.append(f"=== {v['label']} ===")
        L.append(f"Trades {o['trades']} | won {o['wins']} ({o['win_rate']}%) | total {o['total_r']:+.2f}R | "
                 f"avg {o['avg_r']:+.3f}R per trade | profit factor {o['profit_factor']} | "
                 f"${r['cash']:,.2f} -> ${v['end_cash']:,.2f} ({v['return_pct']:+.2f}%)")
        for m, s in v["months"].items():
            L.append(f"  {m}: {s['trades']:3d} trades, won {s['win_rate']:5.1f}%, {s['total_r']:+7.2f}R, ${s['pnl']:+.2f}")
        rnd = v.get("random")
        if rnd:
            p = rnd["pnl"]
            L.append(f"  {rnd['per_month']} random trades per month, {rnd['draws']:,} tries: average ${p['avg']:+.2f}, "
                     f"bad case ${p['worst_10pct']:+.2f}, good case ${p['best_10pct']:+.2f}, profitable {p['chance_profit_pct']}% of the time")
        L.append("  by setup: " + "; ".join(f"{k} {s['trades']}t {s['total_r']:+.1f}R" for k, s in v["by_setup"].items()))
        L.append("  by side: " + "; ".join(f"{k} {s['trades']}t {s['total_r']:+.1f}R" for k, s in v["by_side"].items()))
        L.append("  exits: " + ", ".join(f"{k} {n}" for k, n in v["by_exit"].items()))
    L.append("")
    L.append(f"Full report: {r.get('file')}")
    return "\n".join(x for x in L if x is not None)
