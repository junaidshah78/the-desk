"""SCOUT: flags the tickers that are actually moving. Never judges whether a move is good."""

from __future__ import annotations

import pandas as pd

from . import clock, config, data, store
from . import indicators as ind


def scan(cfg: dict | None = None, symbols: list[str] | None = None, post: bool = True) -> list[dict]:
    cfg = cfg or config.load()
    sc = cfg["scout"]
    syms = [s.upper() for s in (symbols or cfg["watchlist"])]
    proxies = set(cfg.get("market_proxies", []))
    frames = data.bars_multi(syms, "5Min", 25)
    snaps = data.snapshot(syms)
    today = clock.today_str()
    flagged_today = set(store.kv_get(f"scout_flags:{today}", []))
    rows = []
    for s in syms:
        df = data.drop_forming(frames.get(s, pd.DataFrame()), "5Min")
        snap = snaps.get(s)
        if df is None or len(df) < 30 or not snap:
            continue
        d = ind.enrich(df)
        last = d.iloc[-1]
        price = float(last["close"])
        if price < sc["min_price"]:
            continue
        # move over the last hour (12 five-minute bars)
        ref = d["close"].iloc[-13] if len(d) > 13 else d["close"].iloc[0]
        move_1h = (price / ref - 1) * 100
        rv_bar = float(last["rvol"])
        # cumulative relative volume today vs the same time of day on prior sessions
        days = sorted(set(d.index.date))
        cur = d[d.index.date == days[-1]]
        n_bars = len(cur)
        prior = [d[d.index.date == x].iloc[:n_bars]["volume"].sum() for x in days[-11:-1]]
        prior = [p for p in prior if p > 0]
        rv_day = float(cur["volume"].sum() / (sum(prior) / len(prior))) if prior else 1.0
        gap = ((snap["open"] / snap["prev_close"]) - 1) * 100 if snap.get("prev_close") else 0.0
        reasons = []
        if abs(move_1h) >= sc["min_move_pct_1h"]:
            reasons.append(f"{move_1h:+.1f}% in the last hour")
        if rv_day >= sc["min_rvol"]:
            reasons.append(f"{rv_day:.1f}x normal volume so far today")
        if rv_bar >= 2.5:
            reasons.append(f"last 5m bar {rv_bar:.1f}x its usual volume")
        if abs(gap) >= 3:
            reasons.append(f"gapped {gap:+.1f}%")
        bw = d["bb_width"].dropna().iloc[-400:]
        squeeze = len(bw) > 100 and last["bb_width"] <= bw.quantile(0.05)
        if squeeze:
            reasons.append("Bollinger squeeze (coiled)")
        heat = abs(move_1h) / max(sc["min_move_pct_1h"], 0.1) + rv_day / max(sc["min_rvol"], 0.1) + (0.5 if squeeze else 0)
        rows.append({
            "symbol": s, "price": round(price, 2), "change_pct": round(snap.get("change_pct") or 0, 2),
            "move_1h": round(move_1h, 2), "rvol_day": round(rv_day, 2), "rvol_bar": round(rv_bar, 2),
            "gap_pct": round(gap, 2), "squeeze": bool(squeeze), "heat": round(heat, 2), "reasons": reasons,
            "flag": bool(reasons) and s not in proxies and not (len(reasons) == 1 and squeeze),
        })
    rows.sort(key=lambda r: -r["heat"])
    flags = [r for r in rows if r["flag"]]
    # symbols flagged earlier today are re-checked freely; brand-new flags spend the daily budget
    budget = max(0, sc["max_flags_per_day"] - len(flagged_today))
    old = [f for f in flags if f["symbol"] in flagged_today]
    new = [f for f in flags if f["symbol"] not in flagged_today][:budget]
    flags = sorted(old + new, key=lambda r: -r["heat"])[:sc["max_flags_per_scan"]]
    if post:
        for f in flags:
            if f["symbol"] not in flagged_today:
                store.post("SCOUT", f"FLAG: {f['symbol']} {f['price']} — " + ", ".join(f["reasons"]) + ".", f["symbol"],
                           kind="flag", data=f)
                flagged_today.add(f["symbol"])
        store.kv_set(f"scout_flags:{today}", sorted(flagged_today))
    store.kv_set("scout_last", {"ts": clock.now().isoformat(), "rows": rows})
    return flags if post else rows
