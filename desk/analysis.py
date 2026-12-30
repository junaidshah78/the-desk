"""CHART: multi-timeframe analysis and trade-setup construction.

For one symbol it reads 5m (trigger), 15m, 30m and 1h (setup/context) bars plus
daily levels, scores the trend on each timeframe, maps support/resistance,
reads candles and chart patterns, then builds concrete setups (long and short)
with a structure-based stop and a target that must clear the next obstacle at
the configured minimum reward:risk. Every setup gets a 0-100 confluence score
with a breakdown, so the Skeptic and you can see exactly why.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import clock, config, data
from . import indicators as ind
from . import patterns as pat

SETUP_TFS = ("15Min", "30Min", "1Hour")
ALL_TFS = ("5Min",) + SETUP_TFS
HORIZON_LABEL = {"15Min": "30-90 min", "30Min": "1-3 hours", "1Hour": "2 hours to the close"}
BASE_QUALITY = {"orb_breakout": 14, "vwap_reclaim": 13, "ema_pullback": 17, "flag_breakout": 18,
                "level_breakout": 16, "triangle_breakout": 17, "double_bottom": 16, "double_top": 16,
                "vwap_rejection": 13, "orb_breakdown": 14, "level_breakdown": 16}


def _f(x, nd=2):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else round(x, nd)


# ------------------------------------------------------------------ per-timeframe read

def read_tf(df: pd.DataFrame, tf: str) -> dict:
    if df is None or len(df) < 30:
        return {"tf": tf, "ok": False}
    last = df.iloc[-1]
    s = 0
    s += 1 if last["close"] > last["ema21"] else -1
    s += 1 if last["ema9"] > last["ema21"] else -1
    s += 1 if last["ema21"] > last["ema50"] else -1
    s += 1 if last["hist"] > 0 else -1
    s += 1 if last["st_dir"] > 0 else -1
    st = pat.structure(df.iloc[-60:])
    atr_v = float(last["atr"])
    ema21_slope = float((df["ema21"].iloc[-1] - df["ema21"].iloc[-6]) / max(atr_v, 1e-9)) if len(df) > 6 else 0.0
    bias = "bull" if s >= 3 else "bear" if s <= -3 else "neutral"
    strength = "strong" if abs(s) == 5 and last["adx"] >= 25 else "moderate" if abs(s) >= 3 else "weak"
    out = {
        "tf": tf, "ok": True, "trend_score": int(s), "bias": bias, "strength": strength,
        "close": _f(last["close"]), "ema9": _f(last["ema9"]), "ema21": _f(last["ema21"]), "ema50": _f(last["ema50"]),
        "ema21_slope_atr": _f(ema21_slope), "rsi": _f(last["rsi"], 1), "macd_hist": _f(last["hist"], 3),
        "adx": _f(last["adx"], 1), "pdi": _f(last["pdi"], 1), "mdi": _f(last["mdi"], 1),
        "atr": _f(atr_v, 3), "rvol": _f(last.get("rvol"), 2), "supertrend": "up" if last["st_dir"] > 0 else "down",
        "bb_width": _f(last["bb_width"], 4), "structure": st, "candles": pat.candles(df),
        "patterns": pat.all_patterns(df, atr_v), "bar_time": df.index[-1].isoformat(),
    }
    if "vwap" in df.columns:
        out["vwap"] = _f(last["vwap"])
        out["above_vwap"] = bool(last["close"] > last["vwap"])
        out["vwap_dist_atr"] = _f((last["close"] - last["vwap"]) / max(atr_v, 1e-9))
    # squeeze: Bollinger width in the lowest 20% of its last 100 bars
    bw = df["bb_width"].dropna().iloc[-100:]
    if len(bw) > 20:
        out["squeeze"] = bool(last["bb_width"] <= bw.quantile(0.2))
    return out


def _days(tf: str, as_of) -> int:
    """Lookback window; for a replay, extend it back to cover the replay date."""
    base = data.LOOKBACK_DAYS.get(tf, 10)
    if as_of is None:
        return base
    return base + max(0, (pd.Timestamp(clock.now()) - as_of).days + 1)


def _cut(df: pd.DataFrame, tf: str, as_of) -> pd.DataFrame:
    """Bars that had CLOSED by as_of (replay), or drop the forming bar (live)."""
    if as_of is None:
        return data.drop_forming(df, tf)
    if tf == "1Day":
        return df[df.index.date < as_of.date()]
    m = data.TF_MINUTES[tf]
    return df[df.index + pd.Timedelta(minutes=m) <= as_of]


def market_regime(cfg: dict | None = None, as_of=None) -> dict:
    cfg = cfg or config.load()
    proxies = cfg.get("market_proxies", ["SPY", "QQQ"])
    reads = {}
    tot = 0.0
    n = 0
    for tf in ("15Min", "1Hour"):
        frames = data.bars_multi(proxies, tf, _days(tf, as_of))
        for s, df in frames.items():
            df = _cut(df, tf, as_of)
            if len(df) < 30:
                continue
            r = read_tf(ind.enrich(df), tf)
            reads[f"{s}:{tf}"] = {"trend_score": r["trend_score"], "bias": r["bias"], "rsi": r["rsi"],
                                  "above_vwap": r.get("above_vwap")}
            tot += r["trend_score"] * (1.5 if tf == "1Hour" else 1.0)
            n += 1.5 if tf == "1Hour" else 1.0
    score = tot / (5 * n) if n else 0.0
    regime = "risk_on" if score >= 0.35 else "risk_off" if score <= -0.35 else "mixed"
    snap = data.snapshot(proxies)
    return {"regime": regime, "score": round(score, 2), "reads": reads,
            "proxies": {s: {"price": v["price"], "change_pct": _f(v["change_pct"])} for s, v in snap.items()}}


# ------------------------------------------------------------------ levels

def collect_levels(frames: dict[str, pd.DataFrame], day: dict) -> list[dict]:
    lv = []
    for tf in ("15Min", "1Hour"):
        df = frames.get(tf)
        if df is None or len(df) < 30:
            continue
        for z in pat.sr_zones(df.iloc[-300:], float(df["atr"].iloc[-1])):
            lv.append({"price": z["price"], "low": z["low"], "high": z["high"], "strength": z["strength"],
                       "touches": z["touches"], "source": f"zone_{tf}"})
    names = {"pdh": "prior-day high", "pdl": "prior-day low", "pdc": "prior close", "hod": "high of day",
             "lod": "low of day", "or_high": "opening-range high", "or_low": "opening-range low",
             "r1": "pivot R1", "s1": "pivot S1", "r2": "pivot R2", "s2": "pivot S2"}
    base_strength = {"pdh": 3, "pdl": 3, "pdc": 2, "hod": 2.5, "lod": 2.5, "or_high": 2, "or_low": 2,
                     "r1": 1.5, "s1": 1.5, "r2": 1.5, "s2": 1.5}
    for k, label in names.items():
        if day.get(k) is not None:
            p = float(day[k])
            lv.append({"price": round(p, 2), "low": p, "high": p, "strength": base_strength[k], "touches": 1,
                       "source": label})
    return sorted(lv, key=lambda x: x["price"])


# ------------------------------------------------------------------ setups

def _target(side: int, entry: float, stop: float, levels: list[dict], atr_ref: float, min_rr: float,
            measured: float | None = None, default_r: float = 2.5) -> tuple[float | None, float, str]:
    risk = abs(entry - stop)
    if risk <= 0:
        return None, 0.0, "zero risk"
    beyond = [l for l in levels if (l["price"] - entry) * side > 0.3 * risk and l["strength"] >= 2]
    beyond.sort(key=lambda l: (l["price"] - entry) * side)
    default = entry + side * max(min_rr, default_r) * risk
    if measured and (measured - entry) * side >= min_rr * risk:
        default = measured if (measured - entry) * side <= 4 * risk else entry + side * 4 * risk
    if not beyond:
        return round(default, 2), round(abs(default - entry) / risk, 2), "no obstacle before target"
    obstacle = beyond[0]
    room = abs(obstacle["price"] - entry) / risk
    if room >= min_rr:
        tgt = obstacle["price"] - side * 0.05 * atr_ref          # take profit just in front of the obstacle
        if abs(tgt - entry) / risk < min_rr:
            tgt = entry + side * min_rr * risk
        note = f"in front of {obstacle['source']} {obstacle['price']}"
        if abs(tgt - entry) > abs(default - entry):              # obstacle is far: aim for the default instead
            tgt, note = default, f"next obstacle {obstacle['source']} {obstacle['price']} is further out"
        return round(tgt, 2), round(abs(tgt - entry) / risk, 2), note
    return None, round(room, 2), f"{obstacle['source']} at {obstacle['price']} only {room:.1f}R away"


def _build(name, side, tf, entry, stop, frames, reads, levels, cfg, reasons, measured=None, pattern_bonus=0):
    c = cfg["chart"]
    atr5 = float(frames["5Min"]["atr"].iloc[-1])
    atr_tf = float(frames[tf]["atr"].iloc[-1]) if tf in frames else atr5
    entry = float(entry)
    stop = float(stop)
    # stop sanity: at least min_stop_atr x ATR(5m) away, on the right side
    min_dist = c["min_stop_atr"] * atr5
    if (entry - stop) * side < min_dist:
        stop = entry - side * min_dist
    stop = round(stop, 2)
    risk = abs(entry - stop)
    stop_pct = risk / entry * 100
    rej = None
    if stop_pct > c["max_stop_pct"]:
        rej = f"stop {stop_pct:.2f}% away is wider than the {c['max_stop_pct']}% limit"
    target, rr, tnote = _target(side, entry, stop, levels, atr_tf, c["min_reward_risk"], measured,
                                c.get("default_target_r", 2.5))
    if target is None and not rej:
        rej = f"no room: {tnote}"
    score, breakdown = score_setup(name, side, tf, reads, rr if target else 0, cfg, pattern_bonus)
    return {
        "setup": name, "side": "long" if side > 0 else "short", "timeframe": tf, "horizon": HORIZON_LABEL[tf],
        "entry": round(entry, 2), "stop": stop, "target": target, "risk_per_share": round(risk, 2),
        "stop_pct": round(stop_pct, 2), "rr": rr, "target_note": tnote, "score": score, "breakdown": breakdown,
        "reasons": reasons, "rejected": rej,
    }


def score_setup(name: str, side: int, tf: str, reads: dict, rr: float, cfg: dict, pattern_bonus: int = 0) -> tuple[int, dict]:
    want = "bull" if side > 0 else "bear"
    b = {}
    # 1. higher-timeframe alignment (30)
    w = {"15Min": 8, "30Min": 10, "1Hour": 12}
    al = 0.0
    for t, wt in w.items():
        r = reads.get(t, {})
        if r.get("ok"):
            al += wt * max(0.0, side * r["trend_score"]) / 5
    b["htf_alignment"] = round(al, 1)
    # 2. setup quality (20)
    b["setup_quality"] = min(20, BASE_QUALITY.get(name, 12) + pattern_bonus)
    # 3. volume (15)
    rv = reads["5Min"].get("rvol") or 1.0
    rv_tf = reads.get(tf, {}).get("rvol") or 1.0
    rvx = max(rv, rv_tf)
    b["volume"] = 15 if rvx >= 2 else 11 if rvx >= 1.5 else 7 if rvx >= 1.2 else 4 if rvx >= 1.0 else 0
    # 4. room / reward:risk (15)
    b["reward_risk"] = 15 if rr >= 3 else 12 if rr >= 2.5 else 9 if rr >= 2 else 4 if rr >= 1.5 else 0
    # 5. momentum (10)
    r5 = reads["5Min"]
    rsi = r5.get("rsi") or 50
    if side > 0:
        m = 6 if 50 <= rsi <= 70 else 3 if 70 < rsi <= 78 or 45 <= rsi < 50 else 0
        m += 2 if (r5.get("macd_hist") or 0) > 0 else 0
        m += 2 if r5.get("above_vwap") else 0
    else:
        m = 6 if 30 <= rsi <= 50 else 3 if 22 <= rsi < 30 or 50 < rsi <= 55 else 0
        m += 2 if (r5.get("macd_hist") or 0) < 0 else 0
        m += 2 if r5.get("above_vwap") is False else 0
    b["momentum"] = m
    # 6. candle confirmation (10)
    cs = r5.get("candles", []) + reads.get(tf, {}).get("candles", [])
    cscore = sum(cc["strength"] for cc in cs if cc["bias"] == want) * 3
    if any(cc["bias"] not in (want, "neutral") for cc in cs):
        cscore -= 4
    b["candle"] = max(0, min(10, cscore))
    total = sum(b.values())
    return int(round(min(100, max(0, total)))), b


def find_setups(frames: dict[str, pd.DataFrame], reads: dict, day: dict, levels: list[dict], cfg: dict) -> list[dict]:
    out = []
    f5 = frames["5Min"]
    if len(f5) < 30:
        return out
    last5 = f5.iloc[-1]
    atr5 = float(last5["atr"])
    buf = cfg["chart"]["entry_buffer_pct"] / 100
    today = f5[f5.index.date == f5.index[-1].date()]
    t_now = f5.index[-1]

    # --- 1. opening-range breakout / breakdown (5m close beyond the 15-minute range, first break in last 3 bars)
    if day.get("or_high") and len(today) >= 4:
        after = today.iloc[3:]
        above = after[after["close"] > day["or_high"]]
        below = after[after["close"] < day["or_low"]]
        if len(above) and above.index[0] >= after.index[max(0, len(after) - 3)]:
            e = float(last5["close"]) * (1 + buf)
            out.append(_build("orb_breakout", 1, "15Min", e, day["or_mid"], frames, reads, levels, cfg,
                              [f"first 5m close above the opening range {day['or_high']:.2f}",
                               f"range {day['or_low']:.2f}-{day['or_high']:.2f}, stop at its midpoint"]))
        if len(below) and below.index[0] >= after.index[max(0, len(after) - 3)]:
            e = float(last5["close"]) * (1 - buf)
            out.append(_build("orb_breakdown", -1, "15Min", e, day["or_mid"], frames, reads, levels, cfg,
                              [f"first 5m close below the opening range {day['or_low']:.2f}"]))

    # --- 2. VWAP reclaim / rejection on 5m, with the 15m trend behind it
    if "vwap" in f5.columns and len(today) >= 6:
        p = today.iloc[-4:-1]
        r15 = reads.get("15Min", {})
        if (p["close"] < p["vwap"]).sum() >= 2 and last5["close"] > last5["vwap"] and last5["close"] > last5["open"] \
                and r15.get("trend_score", 0) >= 1:
            stop = float(today["low"].iloc[-4:].min()) - 0.1 * atr5
            out.append(_build("vwap_reclaim", 1, "15Min", float(last5["close"]) * (1 + buf), stop, frames, reads,
                              levels, cfg, [f"reclaimed VWAP {last5['vwap']:.2f} on a green 5m close",
                                            "15m trend supportive"]))
        if (p["close"] > p["vwap"]).sum() >= 2 and last5["close"] < last5["vwap"] and last5["close"] < last5["open"] \
                and r15.get("trend_score", 0) <= -1:
            stop = float(today["high"].iloc[-4:].max()) + 0.1 * atr5
            out.append(_build("vwap_rejection", -1, "15Min", float(last5["close"]) * (1 - buf), stop, frames, reads,
                              levels, cfg, [f"lost VWAP {last5['vwap']:.2f} on a red 5m close", "15m trend weak"]))

    # --- 3. EMA pullback in a trend (15m and 30m)
    for tf in ("15Min", "30Min"):
        df = frames.get(tf)
        r = reads.get(tf, {})
        if df is None or len(df) < 50 or not r.get("ok"):
            continue
        lb = df.iloc[-1]
        atr_tf = float(lb["atr"])
        hz = "1Hour" if tf == "30Min" and reads.get("1Hour", {}).get("strength") == "strong" else tf
        if r["trend_score"] >= 4 and (r.get("adx") or 0) >= 20:
            touched = df["low"].iloc[-2:].min() <= lb["ema21"] + 0.15 * atr_tf
            if touched and lb["close"] > lb["ema9"] and lb["close"] > lb["open"]:
                stop = min(float(df["low"].iloc[-3:].min()), float(lb["ema50"])) - 0.2 * atr_tf
                out.append(_build("ema_pullback", 1, hz, float(lb["close"]) * (1 + buf), stop, frames, reads, levels,
                                  cfg, [f"{tf} uptrend (score {r['trend_score']}, ADX {r['adx']})",
                                        f"pulled back to the 21 EMA {lb['ema21']:.2f} and closed back above the 9 EMA"]))
        if r["trend_score"] <= -4 and (r.get("adx") or 0) >= 20:
            touched = df["high"].iloc[-2:].max() >= lb["ema21"] - 0.15 * atr_tf
            if touched and lb["close"] < lb["ema9"] and lb["close"] < lb["open"]:
                stop = max(float(df["high"].iloc[-3:].max()), float(lb["ema50"])) + 0.2 * atr_tf
                out.append(_build("ema_pullback", -1, hz, float(lb["close"]) * (1 - buf), stop, frames, reads, levels,
                                  cfg, [f"{tf} downtrend (score {r['trend_score']}, ADX {r['adx']})",
                                        f"rallied into the 21 EMA {lb['ema21']:.2f} and closed back below the 9 EMA"]))

    # --- 4. flag / triangle / double bottom-top breakouts on 15m, 30m, 1h
    for tf in SETUP_TFS:
        df = frames.get(tf)
        r = reads.get(tf, {})
        if df is None or not r.get("ok"):
            continue
        lb = df.iloc[-1]
        atr_tf = float(lb["atr"])
        for p in r.get("patterns", []):
            name = p["pattern"]
            if name in ("bull_flag", "ascending_triangle", "double_bottom") and lb["close"] > p.get("trigger", 1e12) \
                    and df["close"].iloc[-2] <= p["trigger"] * 1.003:
                setup = {"bull_flag": "flag_breakout", "ascending_triangle": "triangle_breakout"}.get(name, "double_bottom")
                out.append(_build(setup, 1, tf, float(lb["close"]) * (1 + buf), p["invalid"] - 0.1 * atr_tf, frames,
                                  reads, levels, cfg, [f"{tf} {name.replace('_', ' ')} broke out above {p['trigger']:.2f}"],
                                  measured=p.get("measured_target"), pattern_bonus=2))
            if name in ("bear_flag", "descending_triangle", "double_top") and lb["close"] < p.get("trigger", -1) \
                    and df["close"].iloc[-2] >= p["trigger"] * 0.997:
                setup = {"bear_flag": "flag_breakout", "descending_triangle": "triangle_breakout"}.get(name, "double_top")
                out.append(_build(setup, -1, tf, float(lb["close"]) * (1 - buf), p["invalid"] + 0.1 * atr_tf, frames,
                                  reads, levels, cfg, [f"{tf} {name.replace('_', ' ')} broke down below {p['trigger']:.2f}"],
                                  measured=p.get("measured_target"), pattern_bonus=2))

    # --- 5. key-level breakout / breakdown on 15m or 30m with volume (PDH/PDL or strong zone)
    for tf in ("15Min", "30Min"):
        df = frames.get(tf)
        if df is None or len(df) < 30:
            continue
        lb, prev = df.iloc[-1], df.iloc[-2]
        atr_tf = float(lb["atr"])
        rv = float(lb.get("rvol", 1) or 1)
        for l in levels:
            if l["strength"] < 2.5 or rv < 1.2:
                continue
            if prev["close"] <= l["high"] < lb["close"] and lb["close"] - l["high"] < 0.8 * atr_tf:
                out.append(_build("level_breakout", 1, "30Min" if tf == "15Min" else "1Hour",
                                  float(lb["close"]) * (1 + buf), l["low"] - 0.25 * atr_tf, frames, reads, levels, cfg,
                                  [f"{tf} closed above {l['source']} {l['price']:.2f} on {rv:.1f}x volume"]))
            if prev["close"] >= l["low"] > lb["close"] and l["low"] - lb["close"] < 0.8 * atr_tf:
                out.append(_build("level_breakdown", -1, "30Min" if tf == "15Min" else "1Hour",
                                  float(lb["close"]) * (1 - buf), l["high"] + 0.25 * atr_tf, frames, reads, levels, cfg,
                                  [f"{tf} closed below {l['source']} {l['price']:.2f} on {rv:.1f}x volume"]))

    # de-duplicate: keep the best-scoring setup per (setup, side)
    best: dict[tuple, dict] = {}
    for s in out:
        k = (s["setup"], s["side"])
        if k not in best or s["score"] > best[k]["score"]:
            best[k] = s
    return sorted(best.values(), key=lambda s: (s["rejected"] is not None, -s["score"]))


# ------------------------------------------------------------------ main entry

def analyze(symbol: str, cfg: dict | None = None, regime: dict | None = None, live_only: bool = True,
            as_of=None) -> dict:
    """as_of: a tz-aware New York timestamp to replay the analysis at that moment (backtests, reviews)."""
    cfg = cfg or config.load()
    symbol = symbol.upper()
    frames: dict[str, pd.DataFrame] = {}
    for tf in ALL_TFS:
        df = data.bars(symbol, tf, _days(tf, as_of))
        if live_only or as_of is not None:
            df = _cut(df, tf, as_of)
        frames[tf] = ind.enrich(df) if len(df) >= 5 else df
    f5 = frames["5Min"]
    if f5 is None or len(f5) < 30:
        return {"symbol": symbol, "ok": False, "error": "not enough 5-minute bars", "source": data.source()}
    reads = {tf: read_tf(frames[tf], tf) for tf in ALL_TFS}
    daily = data.bars(symbol, "1Day", _days("1Day", as_of))
    if as_of is not None:
        daily = _cut(daily, "1Day", as_of)
    day = pat.day_levels(f5)
    if len(daily) >= 20:
        dd = ind.enrich(daily, intraday=False)
        day["daily_trend_score"] = read_tf(dd, "1Day")["trend_score"] if len(dd) >= 30 else None
        day["atr_daily"] = _f(dd["atr"].iloc[-1])
        day["high_20d"] = _f(daily["high"].iloc[-21:-1].max())
        day["low_20d"] = _f(daily["low"].iloc[-21:-1].min())
    levels = collect_levels(frames, day)
    setups = find_setups(frames, reads, day, levels, cfg)
    # new listings (IPOs): no prior levels, no normal daily range, wild swings -> CHART will not trade them
    min_days = cfg["chart"].get("min_history_days", 10)
    if len(daily) < min_days:
        for s in setups:
            s["rejected"] = s["rejected"] or f"only {len(daily)} days of trading history (new listing, needs {min_days})"
    regime = regime if regime is not None else market_regime(cfg, as_of)
    # market alignment adjustment
    for s in setups:
        side = 1 if s["side"] == "long" else -1
        adj = 0
        if regime["regime"] == "risk_on":
            adj = 5 if side > 0 else -10
        elif regime["regime"] == "risk_off":
            adj = 5 if side < 0 else -10
        s["breakdown"]["market"] = adj
        s["score"] = int(max(0, min(100, s["score"] + adj)))
    setups.sort(key=lambda s: (s["rejected"] is not None, -s["score"]))
    valid = [s for s in setups if not s["rejected"]]
    best = valid[0] if valid and valid[0]["score"] >= cfg["chart"]["min_score"] else None
    price = float(f5["close"].iloc[-1])
    res = {
        "symbol": symbol, "ok": True, "source": data.source(), "as_of": f5.index[-1].isoformat(),
        "analyzed_at": clock.now().isoformat(), "price": round(price, 2), "timeframes": reads,
        "day": day, "levels": levels, "regime": regime, "setups": setups, "best": best,
        "mtf_bias": mtf_bias(reads),
    }
    res["summary"] = summarize(res)
    return res


def mtf_bias(reads: dict) -> dict:
    wts = {"5Min": 0.5, "15Min": 1.0, "30Min": 1.25, "1Hour": 1.5}
    tot = sum(wts[t] * reads[t]["trend_score"] for t in wts if reads.get(t, {}).get("ok"))
    n = sum(wts[t] * 5 for t in wts if reads.get(t, {}).get("ok"))
    v = tot / n if n else 0
    return {"score": round(v, 2), "bias": "bull" if v >= 0.3 else "bear" if v <= -0.3 else "neutral",
            # a brand-new listing has too few hourly bars for a 1-hour read: then nothing is "aligned"
            "aligned": bool(reads.get("1Hour", {}).get("ok")) and all(
                reads[t]["bias"] == reads["1Hour"]["bias"] for t in SETUP_TFS if reads.get(t, {}).get("ok"))}


def summarize(a: dict) -> str:
    r = a["timeframes"]
    parts = [f"{a['symbol']} {a['price']}: MTF bias {a['mtf_bias']['bias']} ({a['mtf_bias']['score']:+.2f})."]
    parts.append(" | ".join(f"{t.replace('Min', 'm').replace('1Hour', '1h')} {r[t]['trend_score']:+d}"
                            for t in ALL_TFS if r.get(t, {}).get("ok")))
    b = a.get("best")
    if b:
        parts.append(f"BEST: {b['side'].upper()} {b['setup']} ({b['timeframe']}) entry {b['entry']} stop {b['stop']} "
                     f"target {b['target']} = {b['rr']}R, score {b['score']}.")
    else:
        rej = [s for s in a["setups"] if s["rejected"]]
        weak = [s for s in a["setups"] if not s["rejected"]]
        if weak:
            parts.append(f"No setup over the bar: best {weak[0]['setup']} scores {weak[0]['score']}.")
        elif rej:
            parts.append(f"No setup: {rej[0]['setup']} rejected ({rej[0]['rejected']}).")
        else:
            parts.append("No setup.")
    return " ".join(parts)


# ------------------------------------------------------------------ chart payload for the dashboard

def chart_payload(symbol: str, tf: str = "5Min", days: int | None = None) -> dict:
    symbol = symbol.upper()
    df = data.bars(symbol, tf, days)
    if df.empty:
        return {"symbol": symbol, "tf": tf, "candles": []}
    intraday = tf != "1Day"
    d = ind.enrich(df, intraday=intraday)
    tsec = d.index.tz_convert("UTC").as_unit("s").asi8
    if not intraday:
        tsec = tsec  # daily: business day timestamps fine

    def series(col):
        if col not in d.columns:
            return []
        v = d[col]
        return [{"time": int(t), "value": round(float(x), 4)} for t, x in zip(tsec, v) if not (x is None or np.isnan(x))]

    candles = [{"time": int(t), "open": round(float(o), 4), "high": round(float(h), 4), "low": round(float(l), 4),
                "close": round(float(c), 4)} for t, o, h, l, c in zip(tsec, d["open"], d["high"], d["low"], d["close"])]
    vol = [{"time": int(t), "value": float(v), "color": "rgba(38,166,154,0.45)" if c >= o else "rgba(239,83,80,0.45)"}
           for t, v, o, c in zip(tsec, d["volume"], d["open"], d["close"])]
    hist = [{"time": int(t), "value": round(float(h), 4), "color": "#26a69a" if h >= 0 else "#ef5350"}
            for t, h in zip(tsec, d["hist"]) if not np.isnan(h)]
    return {
        "symbol": symbol, "tf": tf, "candles": candles, "volume": vol,
        "ema9": series("ema9"), "ema21": series("ema21"), "ema50": series("ema50"), "vwap": series("vwap"),
        "vwap_up": series("vwap_up"), "vwap_lo": series("vwap_lo"), "bb_up": series("bb_up"), "bb_lo": series("bb_lo"),
        "rsi": series("rsi"), "macd": series("macd"), "signal": series("signal"), "hist": hist,
    }
