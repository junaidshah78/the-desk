"""MANAGER: runs every trade after the entry, like an experienced trader would.

- syncs fills from the Desk Wallet (entry filled, stop or target hit)
- cancels entries that did not fill in time (no chasing)
- moves the stop to breakeven at +1R, then trails it by ATR from +1.5R
- time stop: every setup has a horizon; a trade that has not worked by then is closed
- stale exit: halfway through the horizon and still under +0.3R -> out
- flat by 15:55 ET, every day, no overnight holds
"""

from __future__ import annotations

import json
import time

from . import wallet, clock, config, data, store
from . import indicators as ind


def _post(text, sym=None, kind="post", d=None):
    store.post("MANAGER", text, sym, kind, d)


def _close_trade(t: dict, reason: str) -> None:
    try:
        o = wallet.close(t["symbol"])
        store.update_trade(t["id"], exit_order_id=o["id"] if o else None, exit_reason=reason, status="closing")
        _post(f"{t['symbol']}: closing {t['qty']:g} sh — {reason}.", t["symbol"], "exit")
    except Exception as e:
        _post(f"{t['symbol']}: close failed ({e}). Check My trades on the dashboard.", t["symbol"], "error")


def _finalize(t: dict, exit_price: float | None, reason: str) -> None:
    side = 1 if t["side"] == "long" else -1
    entry = t["entry_price"] or t["planned_entry"]
    risk = abs((t["planned_entry"] or entry) - t["initial_stop"]) or 1e-9
    pnl = (exit_price - entry) * side * t["qty"] if exit_price else None
    r = (exit_price - entry) * side / risk if exit_price else None
    store.update_trade(t["id"], exit_price=exit_price, exit_ts=time.time(), exit_reason=reason, pnl=pnl,
                       r_multiple=r, status="closed")
    if pnl is not None:
        emoji = "WIN" if pnl > 0 else "LOSS" if pnl < 0 else "FLAT"
        _post(f"{emoji} {t['symbol']} {t['side']} closed at {exit_price:.2f} ({reason}): "
              f"{pnl:+,.2f} USD, {r:+.2f}R.", t["symbol"], "fill", {"trade_id": t["id"], "pnl": pnl, "r": r})


def _sync_submitted(t: dict, cfg: dict) -> None:
    try:
        o = wallet.get_order(t["entry_order_id"])
    except Exception as e:
        _post(f"{t['symbol']}: cannot read entry order ({e})", t["symbol"], "error")
        return
    st = o["status"]
    if st in ("filled", "partially_filled") and (o["filled_qty"] or 0) > 0:
        legs = o.get("legs", [])
        stop_leg = next((l for l in legs if l["type"] in ("stop", "stop_limit")), None)
        tgt_leg = next((l for l in legs if l["type"] == "limit"), None)
        store.update_trade(t["id"], status="open", entry_price=o["filled_avg_price"], qty=float(o["filled_qty"]),
                           entry_ts=time.time(), stop_order_id=stop_leg["id"] if stop_leg else t["stop_order_id"],
                           target_order_id=tgt_leg["id"] if tgt_leg else t["target_order_id"])
        slip = (o["filled_avg_price"] - t["planned_entry"]) * (1 if t["side"] == "long" else -1)
        _post(f"FILLED {t['symbol']} {t['side']} {o['filled_qty']:g} @ {o['filled_avg_price']:.2f} "
              f"(slippage {slip:+.2f}). Stop {t['stop']}, target {t['target']} working in the wallet.", t["symbol"], "fill")
    elif st in ("canceled", "expired", "rejected", "done_for_day"):
        store.update_trade(t["id"], status="cancelled", exit_reason=f"entry {st}")
        _post(f"{t['symbol']}: entry order {st}. No position.", t["symbol"])
    else:
        age = (time.time() - (t["submitted_ts"] or time.time())) / 60
        if age > cfg["management"]["entry_timeout_minutes"] or not clock.entries_allowed(cfg):
            try:
                wallet.cancel(t["entry_order_id"])
            except Exception:
                pass
            store.update_trade(t["id"], status="cancelled", exit_reason="entry not filled in time")
            _post(f"{t['symbol']}: entry did not fill in {age:.0f} min. Cancelled; not chasing.", t["symbol"])


def _exit_fill(t: dict) -> tuple[float | None, str]:
    """Figure out how a closed position exited: stop leg, target leg, or our own close order."""
    for oid, label in ((t.get("exit_order_id"), None), (t.get("stop_order_id"), "stop"), (t.get("target_order_id"), "target")):
        if not oid:
            continue
        try:
            o = wallet.get_order(oid)
        except Exception:
            continue
        if o["status"] == "filled" and o["filled_avg_price"]:
            if label is None:
                return o["filled_avg_price"], t.get("exit_reason") or "closed by manager"
            if label == "stop":
                moved = abs((t["stop"] or 0) - (t["initial_stop"] or 0)) > 1e-6
                return o["filled_avg_price"], "trailing stop" if moved else "stop loss"
            return o["filled_avg_price"], "target hit"
    # fallback (kill switch, manual close on the dashboard): the latest opposite-side fill for this symbol
    try:
        exit_side = "sell" if t["side"] == "long" else "buy"
        for o in wallet.orders("closed", [t["symbol"]], limit=50):
            for x in [o] + o.get("legs", []):
                if x["status"] == "filled" and x["side"] == exit_side and x["filled_avg_price"] and x["id"] != t["entry_order_id"]:
                    return x["filled_avg_price"], t.get("exit_reason") or "closed outside the desk"
    except Exception:
        pass
    return None, t.get("exit_reason") or "closed"


def _manage_open(t: dict, pos: dict | None, cfg: dict, frames5: dict) -> None:
    m = cfg["management"]
    if pos is None:
        price, reason = _exit_fill(t)
        _finalize(t, price, reason)
        return
    side = 1 if t["side"] == "long" else -1
    entry = t["entry_price"] or t["planned_entry"]
    risk = abs(t["planned_entry"] - t["initial_stop"]) or 1e-9
    price = pos["price"] or entry
    r_now = (price - entry) * side / risk
    mfe = max(t["mfe_r"] or 0, r_now)
    mae = min(t["mae_r"] or 0, r_now)
    store.update_trade(t["id"], mfe_r=round(mfe, 3), mae_r=round(mae, 3))

    # 1. flat by the close (and never carry a trade into a new day, e.g. after the PC slept through 15:55)
    if t.get("day") and t["day"] != clock.today_str():
        if clock.is_open():
            _close_trade(t, f"left over from {t['day']} (the desk was offline at the close): closing now")
        return                                  # wait for the open; the stop stays live in the wallet meanwhile
    if clock.phase(cfg) in ("flatten", "closed"):
        _close_trade(t, "flat by the close")
        return
    # 2. time stop / stale trade
    held = (time.time() - (t["entry_ts"] or time.time())) / 60
    max_hold = m["max_hold_minutes"].get(t["timeframe"], 120)
    if held >= max_hold:
        _close_trade(t, f"time stop: {held:.0f} min, the {t['timeframe']} horizon is up ({r_now:+.2f}R)")
        return
    if held >= m["stale_after_fraction"] * max_hold and r_now < m["stale_min_r"] and mfe < 1.0:
        _close_trade(t, f"not working: {held:.0f} min in and only {r_now:+.2f}R")
        return
    # 3. stop management
    if not t.get("stop_order_id"):
        return
    cur_stop = t["stop"]
    new_stop = None
    why = ""
    if r_now >= m["breakeven_at_r"] and (cur_stop - entry) * side < 0:
        new_stop = entry + side * 0.01
        why = f"+{r_now:.2f}R: stop to breakeven"
    if r_now >= m["trail_start_r"]:
        df = frames5.get(t["symbol"])
        atr5 = t.get("atr")
        if df is not None and len(df) > 20:
            atr5 = float(ind.atr(df).iloc[-1])
        if atr5:
            trail = price - side * m["trail_atr_mult"] * atr5
            base = new_stop if new_stop is not None else cur_stop
            if (trail - base) * side > 0.02:
                new_stop = trail
                why = f"+{r_now:.2f}R: trailing {m['trail_atr_mult']}x ATR"
    if new_stop is not None and (new_stop - cur_stop) * side > 0.009:
        new_stop = round(new_stop, 2)
        try:
            o = wallet.replace_stop(t["stop_order_id"], new_stop)
            store.update_trade(t["id"], stop=new_stop, stop_order_id=o["id"])
            _post(f"{t['symbol']}: stop {cur_stop} -> {new_stop} ({why}).", t["symbol"], "stop")
        except Exception as e:
            _post(f"{t['symbol']}: could not move the stop ({e}).", t["symbol"], "error")


def tick(cfg: dict | None = None) -> dict:
    cfg = cfg or config.load()
    try:
        wallet.process()                      # fill whatever the market filled since the last tick
    except Exception as e:
        _post(f"wallet matching failed ({e})", kind="error")
    trades = store.open_trades() + store.trades(status="closing")
    if not trades and clock.phase(cfg) != "flatten":
        return {"ok": True, "managed": 0}
    try:
        positions = {p["symbol"]: p for p in wallet.positions()}
    except Exception as e:
        _post(f"cannot read positions ({e})", kind="error")
        return {"ok": False}
    syms = sorted({t["symbol"] for t in trades if t["status"] == "open"})
    frames5 = data.bars_multi(syms, "5Min", 3) if syms else {}
    for t in trades:
        if t["status"] == "submitted":
            _sync_submitted(t, cfg)
        elif t["status"] == "open":
            _manage_open(t, positions.get(t["symbol"]), cfg, frames5)
        elif t["status"] == "closing" and t["symbol"] not in positions:
            price, reason = _exit_fill(t)
            _finalize(t, price, reason)
    # positions the desk did not open (manual trades, crypto, ...) are never touched; mention them once a day
    managed = {t["symbol"] for t in store.open_trades()}
    for sym, p in positions.items():
        key = f"noted_unmanaged:{clock.today_str()}:{sym}"
        if sym not in managed and not store.kv_get(key):
            store.kv_set(key, True)
            _post(f"{sym}: {p['qty']:g} held, not a desk trade. Leaving it alone (the desk only manages its own trades).", sym)
    return {"ok": True, "managed": len(trades)}
