"""SKEPTIC: argues against every trade, then rules BUY, WAIT or SKIP.

It is measured on what it correctly refuses. It starts from CHART's score and
takes points off for every reason the trade could fail; some reasons are hard
blocks that force a SKIP no matter how good the chart looks.
"""

from __future__ import annotations

import time

from . import clock, config, data, store

GENERIC_RISKS = [
    "Breakouts fail often on intraday charts: a quick reversal back inside the level would trap this entry.",
    "The stop sits inside a few ATRs of normal noise; one sweep of the level can take it out before the move.",
    "A broad-market reversal in SPY/QQQ would drag this name with it regardless of its own chart.",
]


def state_today() -> dict:
    day = clock.today_str()
    trades = store.trades(day=day)
    closed = [t for t in trades if t["status"] == "closed"]
    streak = 0
    for t in sorted(closed, key=lambda x: x["exit_ts"] or 0, reverse=True):
        if (t["pnl"] or 0) < 0:
            streak += 1
        else:
            break
    entered = [t for t in trades if t["status"] in ("open", "closed")]
    return {
        "trades_today": len(entered),
        "open_symbols": sorted({t["symbol"] for t in trades if t["status"] in ("open", "submitted")}),
        "open_count": len([t for t in trades if t["status"] in ("open", "submitted")]),
        "realized_pnl": sum(t["pnl"] or 0 for t in closed),
        "loss_streak": streak,
    }


def review(setup: dict, analysis: dict, news: dict, cfg: dict | None = None, account: dict | None = None) -> dict:
    cfg = cfg or config.load()
    sk, risk = cfg["skeptic"], cfg["risk"]
    side = 1 if setup["side"] == "long" else -1
    tfs = analysis["timeframes"]
    r5, r15, r1h = tfs["5Min"], tfs.get("15Min", {}), tfs.get("1Hour", {})
    st = state_today()
    against: list[tuple[int, str]] = []   # (penalty, reason)
    hard: list[str] = []

    # ---- hard blocks
    if setup.get("rejected"):
        hard.append(f"CHART rejected it: {setup['rejected']}")
    if not clock.entries_allowed(cfg):
        hard.append(f"outside the entry window (phase: {clock.phase(cfg)})")
    if side < 0 and not risk.get("allow_short", False):
        hard.append("short selling is turned off in the config")
    if news.get("earnings_upcoming") and sk.get("earnings_block_days", 1) > 0:
        hard.append("earnings are coming up: a report can gap straight through any stop")
    if analysis["symbol"] in st["open_symbols"]:
        hard.append(f"already have a position or working order in {analysis['symbol']}")
    if st["open_count"] >= risk["max_open_positions"]:
        hard.append(f"{st['open_count']} of {risk['max_open_positions']} trade slots already in use")
    if st["trades_today"] >= risk["max_trades_per_day"]:
        hard.append(f"daily trade limit reached ({st['trades_today']}/{risk['max_trades_per_day']})")
    if st["loss_streak"] >= risk["max_consecutive_losses"]:
        hard.append(f"{st['loss_streak']} losses in a row: the desk stands down for the day")
    eq = (account or {}).get("equity")
    day_pnl = (account or {}).get("day_pnl", st["realized_pnl"])
    if eq and day_pnl is not None and day_pnl <= -abs(risk["max_daily_loss_pct"]) / 100 * eq:
        hard.append(f"daily loss limit hit ({day_pnl:,.0f} vs -{risk['max_daily_loss_pct']}% of equity)")
    recent = store.rows("SELECT id, ts, score, status FROM proposals WHERE symbol=? AND side=? AND ts > ? AND status NOT IN ('rejected','expired','skipped')",
                        (analysis["symbol"], setup["side"], time.time() - 30 * 60))
    # a WAIT ("watch") idea was never traded: it only blocks a repeat that is no stronger than itself
    recent = [r for r in recent if r["status"] != "watch" or (r["score"] or 0) >= (setup.get("score") or 0)]
    if recent:
        hard.append("the same idea was already proposed in the last 30 minutes")

    # ---- catalyst / participation
    rv = max(r5.get("rvol") or 1, r15.get("rvol") or 1)
    if not news.get("catalyst"):
        if sk.get("require_catalyst_or_rvol", True) and rv < 1.2:
            hard.append("no news catalyst and no unusual volume: nobody is pushing this move")
        else:
            against.append((8, f"no clear news catalyst; the move rests on volume alone ({rv:.1f}x)"))
    if news.get("offering") and side > 0:
        against.append((15, f"a share offering is in the news ({(news.get('offering_headline') or '')[:80]}): new supply caps rallies"))
    tone = news.get("tone_score", 0)
    if tone * side < -1:
        against.append((10, f"the news tone is {news.get('tone')} against a {setup['side']}"))

    # ---- extension: half the move already gone?
    vd = r5.get("vwap_dist_atr")
    if vd is not None and vd * side > sk["max_extension_atr"]:
        against.append((15, f"price is {abs(vd):.1f} ATR from VWAP: much of the move is already gone, chasing"))
    day = analysis.get("day", {})
    if day.get("atr_daily") and day.get("open"):
        run = (analysis["price"] - day["open"]) * side
        if run > 1.2 * day["atr_daily"]:
            against.append((10, f"already ran {run / day['atr_daily']:.1f}x the daily ATR from the open"))

    # ---- momentum exhaustion
    rsi5 = r5.get("rsi") or 50
    if (side > 0 and rsi5 > 78) or (side < 0 and rsi5 < 22):
        against.append((10, f"5m RSI {rsi5:.0f}: stretched, prone to a pullback right after entry"))
    rsi15 = r15.get("rsi") or 50
    if (side > 0 and rsi15 > 75) or (side < 0 and rsi15 < 25):
        against.append((5, f"15m RSI {rsi15:.0f} is extended too"))

    # ---- trend conflict
    if r1h.get("ok") and r1h["trend_score"] * side <= -3:
        against.append((15, f"fighting the 1-hour trend (score {r1h['trend_score']:+d})"))
    elif r1h.get("ok") and r1h["trend_score"] * side < 0:
        against.append((6, f"1-hour trend leans the other way (score {r1h['trend_score']:+d})"))
    dts = day.get("daily_trend_score")
    if dts is not None and dts * side <= -3:
        against.append((5, f"the daily chart is in a {'down' if side > 0 else 'up'}trend"))
    reg = analysis.get("regime", {})
    if (reg.get("regime") == "risk_off" and side > 0) or (reg.get("regime") == "risk_on" and side < 0):
        against.append((8, f"market regime is {reg['regime']} (SPY/QQQ score {reg.get('score')})"))

    # ---- candle against us
    opp = [c["pattern"] for c in r5.get("candles", []) if c["bias"] == ("bear" if side > 0 else "bull")]
    if opp:
        against.append((8, f"the trigger bar printed a {opp[0].replace('_', ' ')}"))

    # ---- time of day
    ph = clock.phase(cfg)
    if ph == "lunch":
        against.append((cfg["session"]["lunch_score_penalty"], "lunch hour: thin volume, fake breakouts"))
    mins_left = clock.minutes_to_close()
    need = {"15Min": 45, "30Min": 90, "1Hour": 150}.get(setup["timeframe"], 60)
    if mins_left < need:
        against.append((10, f"only {mins_left:.0f} minutes to the close; a {setup['timeframe']} setup needs about {need}"))

    # ---- structure of the trade itself
    if setup.get("rr", 0) < 2.5:
        against.append((3, f"reward:risk is only {setup.get('rr')}R"))
    if abs(day.get("gap_pct") or 0) > 8:
        against.append((5, f"gapped {day['gap_pct']:+.1f}%: wide swings, stops get run"))
    # liquidity: thin stocks slip on every fill (free quote spreads are unreliable, so use traded dollar volume)
    try:
        from . import yahoo
        q = yahoo.quotes([analysis["symbol"]]).get(analysis["symbol"]) or {}
        dv = (q.get("averageDailyVolume3Month") or 0) * (q.get("regularMarketPrice") or analysis["price"])
        if 0 < dv < sk.get("min_dollar_volume", 20_000_000):
            against.append((10, f"thin stock: only ${dv / 1e6:.0f}M traded a day, fills will slip"))
    except Exception:
        pass

    against.sort(key=lambda x: -x[0])
    penalty = sum(p for p, _ in against)
    score = max(0, setup["score"] - penalty)
    reasons = [r for _, r in against]
    for g in GENERIC_RISKS:
        if len(reasons) >= 3:
            break
        reasons.append(g)
    if hard:
        verdict = "SKIP"
    elif score >= sk["buy_threshold"]:
        verdict = "BUY"
    elif score >= sk["wait_threshold"]:
        verdict = "WAIT"
    else:
        verdict = "SKIP"
    return {
        "verdict": verdict, "score": int(score), "chart_score": setup["score"], "penalty": penalty,
        "hard_blocks": hard, "reasons_against": reasons[:6], "top3": (hard + reasons)[:3], "state": st,
    }
