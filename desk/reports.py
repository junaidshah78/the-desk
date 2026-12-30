"""Performance: the day log, win rate, profit factor, expectancy in R, by setup, versus SPY."""

from __future__ import annotations

import datetime as dt

from . import clock, data, store


def stats(trades: list[dict]) -> dict:
    closed = [t for t in trades if t["status"] == "closed" and t["pnl"] is not None]
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] < 0]
    gross_w = sum(t["pnl"] for t in wins)
    gross_l = -sum(t["pnl"] for t in losses)
    rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
    return {
        "trades": len(closed), "wins": len(wins), "losses": len(losses),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
        "net_pnl": round(sum(t["pnl"] for t in closed), 2),
        "gross_win": round(gross_w, 2), "gross_loss": round(gross_l, 2),
        "profit_factor": round(gross_w / gross_l, 2) if gross_l else (None if not gross_w else float("inf")),
        "avg_win": round(gross_w / len(wins), 2) if wins else 0, "avg_loss": round(-gross_l / len(losses), 2) if losses else 0,
        "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0, "best_r": round(max(rs), 2) if rs else 0,
        "worst_r": round(min(rs), 2) if rs else 0,
        "avg_mfe_r": round(sum(t["mfe_r"] or 0 for t in closed) / len(closed), 2) if closed else 0,
        "avg_mae_r": round(sum(t["mae_r"] or 0 for t in closed) / len(closed), 2) if closed else 0,
    }


def by_key(trades: list[dict], key: str) -> dict:
    groups: dict[str, list] = {}
    for t in trades:
        groups.setdefault(t.get(key) or "?", []).append(t)
    return {k: stats(v) for k, v in groups.items()}


def day_report(day: str | None = None) -> dict:
    day = day or clock.today_str()
    trades = store.trades(day=day)
    s = stats(trades)
    props = store.proposals(day=day, limit=500)
    verdicts = {"BUY": 0, "WAIT": 0, "SKIP": 0}
    for p in props:
        if p["verdict"] in verdicts:
            verdicts[p["verdict"]] += 1
    lines = [f"Day log {day}: {s['trades']} closed trades, {s['wins']}W/{s['losses']}L, net {s['net_pnl']:+,.2f} USD, "
             f"expectancy {s['expectancy_r']:+.2f}R."]
    lines.append(f"SKEPTIC ruled BUY {verdicts['BUY']}, WAIT {verdicts['WAIT']}, SKIP {verdicts['SKIP']}"
                 + (" (healthy: refusing far more than approving)." if verdicts["SKIP"] + verdicts["WAIT"] >= 2 * max(1, verdicts["BUY"]) else " (too permissive? tighten the thresholds)."))
    for t in [t for t in trades if t["status"] == "closed"]:
        lines.append(f"  {t['symbol']} {t['side']} {t['qty']} {t['setup']}: {t['entry_price'] or 0:.2f} -> {t['exit_price'] or 0:.2f}"
                     f" {t['pnl'] or 0:+,.2f} ({t['r_multiple'] or 0:+.2f}R, {t['exit_reason']})")
    return {"day": day, "stats": s, "verdicts": verdicts, "text": "\n".join(lines)}


def performance(days: int = 30) -> dict:
    since = (clock.now().date() - dt.timedelta(days=days)).isoformat()
    trades = [t for t in store.trades(limit=5000) if t["day"] >= since]
    closed = sorted([t for t in trades if t["status"] == "closed" and t["pnl"] is not None], key=lambda t: t["exit_ts"] or 0)
    curve, cum = [], 0.0
    for t in closed:
        cum += t["pnl"]
        curve.append({"time": int(t["exit_ts"]), "value": round(cum, 2)})
    eq = store.rows("SELECT ts, equity FROM equity WHERE ts > ? ORDER BY ts",
                    ((clock.now() - dt.timedelta(days=days)).timestamp(),))
    # benchmark: SPY buy-and-hold over the same window
    bench = None
    try:
        spy = data.bars("SPY", "1Day", days + 10)
        spy = spy[spy.index.date >= dt.date.fromisoformat(since)]
        if len(spy) > 1:
            bench = round((spy["close"].iloc[-1] / spy["close"].iloc[0] - 1) * 100, 2)
    except Exception:
        pass
    first_eq = eq[0]["equity"] if eq else None
    last_eq = eq[-1]["equity"] if eq else None
    desk_ret = round((last_eq / first_eq - 1) * 100, 2) if first_eq and last_eq else None
    return {
        "days": days, "overall": stats(trades), "by_setup": by_key([t for t in trades if t["status"] == "closed"], "setup"),
        "by_timeframe": by_key([t for t in trades if t["status"] == "closed"], "timeframe"),
        "by_side": by_key([t for t in trades if t["status"] == "closed"], "side"),
        "pnl_curve": curve, "equity": [{"time": int(r["ts"]), "value": r["equity"]} for r in eq],
        "desk_return_pct": desk_ret, "spy_return_pct": bench,
        "r_distribution": [round(t["r_multiple"], 2) for t in closed if t["r_multiple"] is not None],
    }
