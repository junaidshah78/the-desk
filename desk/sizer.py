"""SIZER: sets the share count under hard limits. Never picks trades.
Fractional shares (risk.fractional, on by default in the Desk Wallet) let small accounts size every trade
correctly: with $100 and 0.5% risk, a trade risks $0.50, which is usually a fraction of one share."""

from __future__ import annotations

import math

from . import config


def size(setup: dict, account: dict | None, skeptic: dict, cfg: dict | None = None, phase: str = "prime") -> dict:
    cfg = cfg or config.load()
    r = cfg["risk"]
    st = skeptic.get("state", {})
    notes = []
    if not account:
        return {"qty": 0, "reason": "the wallet could not be read", "risk_usd": 0, "notional": 0}
    eq = float(account["equity"])
    bp = float(account.get("buying_power") or eq)
    if st.get("open_count", 0) >= r["max_open_positions"]:
        return {"qty": 0, "reason": f"{st['open_count']} of {r['max_open_positions']} trades open: the answer is zero",
                "risk_usd": 0, "notional": 0}
    if st.get("trades_today", 0) >= r["max_trades_per_day"]:
        return {"qty": 0, "reason": "daily trade limit reached: the answer is zero", "risk_usd": 0, "notional": 0}
    rps = abs(setup["entry"] - setup["stop"])
    if rps <= 0:
        return {"qty": 0, "reason": "zero risk per share", "risk_usd": 0, "notional": 0}
    risk_budget = eq * r["risk_per_trade_pct"] / 100
    # conviction scaling: full size only for the best setups
    sc = skeptic.get("score", 0)
    mult = 1.0 if sc >= 85 else 0.75 if sc >= 75 else 0.5
    if phase == "lunch":
        mult *= 0.5
        notes.append("half size at lunch")
    if st.get("loss_streak", 0) >= 2:
        mult *= 0.5
        notes.append("half size after two losses")
    risk_usd = risk_budget * mult
    frac = r.get("fractional", True)
    step = 1e-4 if frac else 1.0

    def down(x):                                 # round DOWN to the share step: never risk more than allowed
        return math.floor(x / step + 1e-9) * step
    qty = down(risk_usd / rps)
    cap_notional = eq * r["max_position_pct"] / 100
    if qty * setup["entry"] > cap_notional:
        qty = down(cap_notional / setup["entry"])
        notes.append(f"capped at {r['max_position_pct']}% of equity")
    if qty * setup["entry"] > bp * 0.95:
        qty = down(bp * 0.95 / setup["entry"])
        notes.append("capped by buying power")
    qty = round(qty, 4)
    if qty <= 0 or (not frac and qty < r.get("min_shares", 1)):
        return {"qty": 0, "reason": "position would be under one share (turn on fractional shares)", "risk_usd": 0, "notional": 0}
    if qty * setup["entry"] < r.get("min_notional", 1.0):
        return {"qty": 0, "reason": f"position would be under ${r.get('min_notional', 1.0):g}", "risk_usd": 0, "notional": 0}
    actual_risk = qty * rps
    slots = f"{st.get('open_count', 0) + 1} of {r['max_open_positions']}"
    return {
        "qty": qty if frac else int(qty), "risk_usd": round(actual_risk, 2), "risk_pct": round(actual_risk / eq * 100, 3),
        "notional": round(qty * setup["entry"], 2), "notional_pct": round(qty * setup["entry"] / eq * 100, 2),
        "conviction_mult": mult, "slots_after": slots,
        "reward_usd": round(qty * abs(setup["target"] - setup["entry"]), 2),
        "reason": f"{qty:g} sh, risking ${actual_risk:,.2f} ({actual_risk / eq * 100:.2f}% of equity). Open trades after this one: {slots}."
                  + (" " + "; ".join(notes) if notes else ""),
    }
