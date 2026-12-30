"""EXECUTOR: places approved trades in the Desk Wallet (simulated paper account) as bracket orders
(entry + stop-loss + take-profit), and nothing else."""

from __future__ import annotations

import json
import time

from . import wallet, clock, config, data, store


def submit(pid: int, approved_by: str = "you") -> dict:
    cfg = config.load()
    p = store.get_proposal(pid)
    if not p:
        raise ValueError(f"no proposal #{pid}")
    if p["status"] not in ("pending", "approved"):
        raise ValueError(f"proposal #{pid} is {p['status']}, not pending")
    if not p["qty"] or p["qty"] <= 0:
        raise ValueError(f"proposal #{pid} has no size (SIZER said zero)")
    if p["verdict"] != "BUY" and approved_by == "auto":
        raise ValueError("auto mode only executes SKEPTIC BUY verdicts")
    if not clock.entries_allowed(cfg):
        raise ValueError(f"entries are not allowed now (phase: {clock.phase(cfg)})")
    if p.get("expires_ts") and time.time() > p["expires_ts"]:
        store.update_proposal(pid, status="expired")
        raise ValueError(f"proposal #{pid} expired: the setup is stale, the desk will look again")

    side = 1 if p["side"] == "long" else -1
    risk = abs(p["entry"] - p["stop"])
    # re-check price: never chase more than 0.3R past the planned entry
    snap = data.snapshot([p["symbol"]]).get(p["symbol"])
    if snap:
        drift = (snap["price"] - p["entry"]) * side
        if drift > 0.3 * risk:
            store.update_proposal(pid, status="expired", reason=f"price ran {drift / risk:.2f}R past the entry")
            store.post("EXECUTOR", f"{p['symbol']}: not chasing. Price {snap['price']:.2f} is {drift / risk:.2f}R past the planned "
                       f"entry {p['entry']}. Proposal #{pid} cancelled.", p["symbol"])
            raise ValueError("price ran away from the entry; not chasing")
        if (snap["price"] - p["stop"]) * side <= 0:
            store.update_proposal(pid, status="expired", reason="price already through the stop")
            raise ValueError("price is already through the stop")

    order = wallet.submit_bracket(p["symbol"], p["side"], float(p["qty"]), p["entry"], p["stop"], p["target"],
                                  order_type="limit", tag=str(pid))
    stop_leg = next((l for l in order["legs"] if l["type"] in ("stop", "stop_limit")), None)
    tgt_leg = next((l for l in order["legs"] if l["type"] == "limit"), None)
    analysis = p.get("analysis") or {}
    atr5 = (analysis.get("timeframes", {}).get("5Min", {}) or {}).get("atr")
    tid = store.add_trade({
        "proposal_id": pid, "day": clock.today_str(), "symbol": p["symbol"], "side": p["side"], "setup": p["setup"],
        "timeframe": p["timeframe"], "qty": float(p["qty"]), "planned_entry": p["entry"], "stop": p["stop"],
        "initial_stop": p["stop"], "target": p["target"], "entry_order_id": order["id"],
        "stop_order_id": stop_leg["id"] if stop_leg else None, "target_order_id": tgt_leg["id"] if tgt_leg else None,
        "atr": atr5, "submitted_ts": time.time(), "status": "submitted",
        "notes": json.dumps({"approved_by": approved_by}),
    })
    store.update_proposal(pid, status="submitted")
    verb = "BUY" if side > 0 else "SELL SHORT"
    store.post("EXECUTOR", f"Placed (paper): {verb} {p['qty']:g} {p['symbol']} limit {p['entry']}, stop {p['stop']}, "
               f"target {p['target']}. Approved by {approved_by}. Trade #{tid}.", p["symbol"], kind="order",
               data={"trade_id": tid, "order_id": order["id"]})
    return {"trade_id": tid, "order": order}


def reject(pid: int, reason: str = "rejected by you") -> None:
    p = store.get_proposal(pid)
    if not p:
        raise ValueError(f"no proposal #{pid}")
    store.update_proposal(pid, status="rejected", reason=reason)
    store.post("EXECUTOR", f"Proposal #{pid} {p['symbol']} rejected: {reason}", p["symbol"])
