"""Price-action reading: swing pivots, support/resistance zones, market structure,
candlestick patterns and chart patterns. Pure functions over OHLCV frames."""

from __future__ import annotations

import numpy as np
import pandas as pd


# ------------------------------------------------------------------ pivots & levels

def pivots(df: pd.DataFrame, left: int = 3, right: int = 3) -> tuple[list[tuple], list[tuple]]:
    """Confirmed swing highs and lows as (timestamp, price, index)."""
    n, w = len(df), left + right + 1
    if n < w:
        return [], []
    from numpy.lib.stride_tricks import sliding_window_view
    h, l = df["high"].to_numpy(dtype=float), df["low"].to_numpy(dtype=float)
    wh, wl = sliding_window_view(h, w), sliding_window_view(l, w)       # one window per candidate bar
    ch, cl = h[left:n - right], l[left:n - right]
    is_h = (ch == wh.max(axis=1)) & ((wh == ch[:, None]).sum(axis=1) == 1)   # the single highest bar
    is_l = (cl == wl.min(axis=1)) & ((wl == cl[:, None]).sum(axis=1) == 1)   # the single lowest bar
    idx = df.index
    highs = [(idx[i], float(h[i]), int(i)) for i in np.nonzero(is_h)[0] + left]
    lows = [(idx[i], float(l[i]), int(i)) for i in np.nonzero(is_l)[0] + left]
    return highs, lows


def sr_zones(df: pd.DataFrame, atr_value: float, max_zones: int = 8, left: int = 3, right: int = 3) -> list[dict]:
    """Cluster swing points into support/resistance zones. Strength = touches, recency-weighted."""
    if df.empty or not atr_value or np.isnan(atr_value):
        return []
    hs, ls = pivots(df, left, right)
    pts = [(p, i, "H") for _, p, i in hs] + [(p, i, "L") for _, p, i in ls]
    if not pts:
        return []
    pts.sort()
    tol = 0.35 * atr_value
    clusters: list[list] = []
    for p, i, kind in pts:
        if clusters and abs(p - np.mean([x[0] for x in clusters[-1]])) <= tol:
            clusters[-1].append((p, i, kind))
        else:
            clusters.append([(p, i, kind)])
    n = len(df)
    zones = []
    for c in clusters:
        prices = [x[0] for x in c]
        recency = max(x[1] for x in c) / max(n - 1, 1)
        strength = len(c) + recency
        zones.append({
            "price": round(float(np.mean(prices)), 2),
            "low": round(float(min(prices)), 2),
            "high": round(float(max(prices)), 2),
            "touches": len(c),
            "strength": round(strength, 2),
            "kinds": "".join(sorted(set(x[2] for x in c))),
        })
    zones.sort(key=lambda z: -z["strength"])
    return sorted(zones[:max_zones], key=lambda z: z["price"])


def day_levels(df5: pd.DataFrame, or_minutes: int = 15) -> dict:
    """Prior-day high/low/close, today's open, opening range, high/low of day, classic pivots."""
    if df5.empty:
        return {}
    days = sorted(set(df5.index.date))
    today = df5[df5.index.date == days[-1]]
    out: dict = {"session": days[-1].isoformat()}
    if len(days) > 1:
        prev = df5[df5.index.date == days[-2]]
        ph, pl, pc = float(prev["high"].max()), float(prev["low"].min()), float(prev["close"].iloc[-1])
        p = (ph + pl + pc) / 3
        out.update({"pdh": ph, "pdl": pl, "pdc": pc, "pivot": p,
                    "r1": 2 * p - pl, "s1": 2 * p - ph, "r2": p + (ph - pl), "s2": p - (ph - pl)})
    out["open"] = float(today["open"].iloc[0])
    out["hod"] = float(today["high"].max())
    out["lod"] = float(today["low"].min())
    n_or = max(1, or_minutes // 5)
    rng = today.iloc[:n_or]
    if len(rng) >= n_or:
        out["or_high"] = float(rng["high"].max())
        out["or_low"] = float(rng["low"].min())
        out["or_mid"] = (out["or_high"] + out["or_low"]) / 2
    if "pdc" in out:
        out["gap_pct"] = (out["open"] / out["pdc"] - 1) * 100
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in out.items()}


# ------------------------------------------------------------------ structure

def structure(df: pd.DataFrame, left: int = 2, right: int = 2) -> dict:
    """Higher highs / higher lows (uptrend) vs lower highs / lower lows (downtrend)."""
    hs, ls = pivots(df, left, right)
    res = {"trend": "range", "last_high": None, "last_low": None, "hh": False, "hl": False, "lh": False, "ll": False}
    if len(hs) >= 2:
        res["hh"] = hs[-1][1] > hs[-2][1]
        res["lh"] = hs[-1][1] < hs[-2][1]
        res["last_high"] = hs[-1][1]
    if len(ls) >= 2:
        res["hl"] = ls[-1][1] > ls[-2][1]
        res["ll"] = ls[-1][1] < ls[-2][1]
        res["last_low"] = ls[-1][1]
    elif ls:
        res["last_low"] = ls[-1][1]
    if hs and res["last_high"] is None:
        res["last_high"] = hs[-1][1]
    if res["hh"] and res["hl"]:
        res["trend"] = "up"
    elif res["lh"] and res["ll"]:
        res["trend"] = "down"
    elif res["hl"] and res["lh"]:
        res["trend"] = "squeeze"
    return res


# ------------------------------------------------------------------ candlesticks

def candles(df: pd.DataFrame) -> list[dict]:
    """Candlestick patterns on the LAST closed bar (and the 2-3 bars before it)."""
    if len(df) < 4:
        return []
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    i = len(df) - 1
    body = abs(c[i] - o[i])
    rng = max(h[i] - l[i], 1e-9)
    upper = h[i] - max(o[i], c[i])
    lower = min(o[i], c[i]) - l[i]
    pbody = abs(c[i - 1] - o[i - 1])
    bull, bear = c[i] > o[i], c[i] < o[i]
    pbull, pbear = c[i - 1] > o[i - 1], c[i - 1] < o[i - 1]
    avg_body = float(np.mean(np.abs(c[-15:] - o[-15:]))) or 1e-9
    found = []

    def add(name, bias, strength):
        found.append({"pattern": name, "bias": bias, "strength": strength})

    if bull and pbear and c[i] >= o[i - 1] and o[i] <= c[i - 1] and body > pbody:
        add("bullish_engulfing", "bull", 3)
    if bear and pbull and c[i] <= o[i - 1] and o[i] >= c[i - 1] and body > pbody:
        add("bearish_engulfing", "bear", 3)
    if lower >= 2 * body and upper <= 0.35 * rng and body / rng < 0.4:
        add("hammer" if c[i - 1] < c[i - 3] else "hanging_man", "bull" if c[i - 1] < c[i - 3] else "bear", 2)
    if upper >= 2 * body and lower <= 0.35 * rng and body / rng < 0.4:
        add("shooting_star" if c[i - 1] > c[i - 3] else "inverted_hammer", "bear" if c[i - 1] > c[i - 3] else "bull", 2)
    if body / rng < 0.1:
        add("doji", "neutral", 1)
    if h[i] < h[i - 1] and l[i] > l[i - 1]:
        add("inside_bar", "neutral", 1)
    if bull and body > 1.8 * avg_body and upper < 0.2 * rng:
        add("bullish_marubozu", "bull", 2)
    if bear and body > 1.8 * avg_body and lower < 0.2 * rng:
        add("bearish_marubozu", "bear", 2)
    # three-bar patterns
    b2 = abs(c[i - 1] - o[i - 1])
    if c[i - 2] < o[i - 2] and b2 < 0.5 * abs(c[i - 2] - o[i - 2]) and bull and c[i] > (o[i - 2] + c[i - 2]) / 2:
        add("morning_star", "bull", 3)
    if c[i - 2] > o[i - 2] and b2 < 0.5 * abs(c[i - 2] - o[i - 2]) and bear and c[i] < (o[i - 2] + c[i - 2]) / 2:
        add("evening_star", "bear", 3)
    if all(c[k] > o[k] for k in (i - 2, i - 1, i)) and c[i] > c[i - 1] > c[i - 2]:
        add("three_white_soldiers", "bull", 2)
    if all(c[k] < o[k] for k in (i - 2, i - 1, i)) and c[i] < c[i - 1] < c[i - 2]:
        add("three_black_crows", "bear", 2)
    return found


# ------------------------------------------------------------------ chart patterns

def _linfit(y: np.ndarray) -> tuple[float, float]:
    x = np.arange(len(y))
    if len(y) < 2:
        return 0.0, float(y[0]) if len(y) else 0.0
    m, b = np.polyfit(x, y, 1)
    return float(m), float(b)


def flag(df: pd.DataFrame, atr_value: float, pole_bars: int = 8, flag_bars: int = 6) -> dict | None:
    """Bull or bear flag: a strong impulse, then a tight, shallow counter-drift."""
    if len(df) < pole_bars + flag_bars + 2 or not atr_value:
        return None
    pole = df.iloc[-(pole_bars + flag_bars):-flag_bars]
    fl = df.iloc[-flag_bars:]
    move = pole["close"].iloc[-1] - pole["open"].iloc[0]
    fl_range = fl["high"].max() - fl["low"].min()
    slope, _ = _linfit(fl["close"].to_numpy())
    if abs(move) < 2.5 * atr_value or fl_range > 0.6 * abs(move):
        return None
    if move > 0 and slope <= 0.15 * atr_value and fl["low"].min() > pole["low"].min() + 0.4 * move:
        return {"pattern": "bull_flag", "bias": "bull", "trigger": float(fl["high"].max()),
                "invalid": float(fl["low"].min()), "pole": float(move), "measured_target": float(fl["high"].max() + abs(move))}
    if move < 0 and slope >= -0.15 * atr_value and fl["high"].max() < pole["high"].max() + 0.4 * move:
        return {"pattern": "bear_flag", "bias": "bear", "trigger": float(fl["low"].min()),
                "invalid": float(fl["high"].max()), "pole": float(move), "measured_target": float(fl["low"].min() - abs(move))}
    return None


def triangle(df: pd.DataFrame, atr_value: float, lookback: int = 30) -> dict | None:
    """Ascending (flat top, rising lows) or descending (flat bottom, falling highs) triangle."""
    if len(df) < lookback or not atr_value:
        return None
    w = df.iloc[-lookback:]
    hs, ls = pivots(w, 2, 2)
    if len(hs) < 2 or len(ls) < 2:
        return None
    hp = np.array([p for _, p, _ in hs[-3:]])
    lp = np.array([p for _, p, _ in ls[-3:]])
    flat_top = hp.max() - hp.min() <= 0.4 * atr_value
    flat_bot = lp.max() - lp.min() <= 0.4 * atr_value
    rising_lows = all(np.diff(lp) > 0)
    falling_highs = all(np.diff(hp) < 0)
    if flat_top and rising_lows:
        top = float(hp.mean())
        return {"pattern": "ascending_triangle", "bias": "bull", "trigger": top, "invalid": float(lp[-1]),
                "measured_target": top + float(hp.mean() - lp[0])}
    if flat_bot and falling_highs:
        bot = float(lp.mean())
        return {"pattern": "descending_triangle", "bias": "bear", "trigger": bot, "invalid": float(hp[-1]),
                "measured_target": bot - float(hp[0] - lp.mean())}
    if falling_highs and rising_lows:
        return {"pattern": "symmetrical_triangle", "bias": "neutral", "trigger_up": float(hp[-1]),
                "trigger_down": float(lp[-1])}
    return None


def double_top_bottom(df: pd.DataFrame, atr_value: float, lookback: int = 60) -> dict | None:
    if len(df) < 20 or not atr_value:
        return None
    w = df.iloc[-lookback:]
    hs, ls = pivots(w, 3, 3)
    last = float(w["close"].iloc[-1])
    if len(ls) >= 2:
        (t1, p1, i1), (t2, p2, i2) = ls[-2], ls[-1]
        if abs(p1 - p2) <= 0.4 * atr_value and i2 - i1 >= 5:
            neck = float(w["high"].iloc[i1:i2 + 1].max())
            if neck - max(p1, p2) > 1.0 * atr_value:
                return {"pattern": "double_bottom", "bias": "bull", "trigger": neck, "invalid": min(p1, p2),
                        "measured_target": neck + (neck - min(p1, p2)), "confirmed": last > neck}
    if len(hs) >= 2:
        (t1, p1, i1), (t2, p2, i2) = hs[-2], hs[-1]
        if abs(p1 - p2) <= 0.4 * atr_value and i2 - i1 >= 5:
            neck = float(w["low"].iloc[i1:i2 + 1].min())
            if min(p1, p2) - neck > 1.0 * atr_value:
                return {"pattern": "double_top", "bias": "bear", "trigger": neck, "invalid": max(p1, p2),
                        "measured_target": neck - (max(p1, p2) - neck), "confirmed": last < neck}
    return None


def range_box(df: pd.DataFrame, atr_value: float, bars: int = 12) -> dict | None:
    """Tight consolidation box (compression) — the coil before a breakout."""
    if len(df) < bars + 1 or not atr_value:
        return None
    w = df.iloc[-bars - 1:-1]
    hi, lo = float(w["high"].max()), float(w["low"].min())
    if hi - lo <= 2.0 * atr_value:
        last = df.iloc[-1]
        state = "inside"
        if last["close"] > hi:
            state = "broke_up"
        elif last["close"] < lo:
            state = "broke_down"
        return {"pattern": "range_box", "bias": "neutral", "high": hi, "low": lo, "state": state}
    return None


def all_patterns(df: pd.DataFrame, atr_value: float) -> list[dict]:
    out = []
    for fn in (flag, triangle, double_top_bottom, range_box):
        try:
            r = fn(df, atr_value)
        except Exception:
            r = None
        if r:
            out.append(r)
    return out
