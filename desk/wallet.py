"""The Desk Wallet: a simulated paper-trading account. No broker, no API key, no real money, ever.

It answers the same calls the old Alpaca wrapper did (account, positions, orders, submit_bracket,
replace_stop, cancel, close, flatten_all...), so EXECUTOR, MANAGER and the kill switch work unchanged.

Orders fill against real market prices (Yahoo 1-minute bars, seconds old), on purpose a little
worse than reality, so a strategy that makes money here has a fair chance of making money for real:
- market orders pay half the spread plus slippage
- a limit order fills only when price trades THROUGH it (touching is not enough: you are not first in line)
- a stop that is gapped through fills at the worse price, not at the stop
- if one bar touches both the stop and the target, the stop counts
- an order cannot fill on prices printed before it was placed
Fractional shares and short selling are allowed (config "wallet").
"""

from __future__ import annotations

import threading
import time
import uuid

import pandas as pd

from . import clock, config, data, store


class BrokerError(Exception):
    pass


_lock = threading.RLock()
_ready = False
_now = time.time          # the wallet's clock (tests replace it to walk through scripted bars)
OPEN = ("new", "held")

SCHEMA = """
CREATE TABLE IF NOT EXISTS w_account (
    id INTEGER PRIMARY KEY, name TEXT, start_cash REAL NOT NULL, cash REAL NOT NULL,
    created_ts REAL, reset_ts REAL
);
CREATE TABLE IF NOT EXISTS w_orders (
    id TEXT PRIMARY KEY, account INTEGER NOT NULL, client_order_id TEXT, symbol TEXT NOT NULL,
    side TEXT NOT NULL, type TEXT NOT NULL, qty REAL NOT NULL, limit_price REAL, stop_price REAL,
    status TEXT NOT NULL, order_class TEXT NOT NULL DEFAULT 'simple', parent_id TEXT, role TEXT,
    filled_qty REAL NOT NULL DEFAULT 0, filled_avg_price REAL, submitted_ts REAL, active_ts REAL,
    filled_ts REAL, note TEXT
);
CREATE INDEX IF NOT EXISTS w_orders_status ON w_orders(status);
CREATE TABLE IF NOT EXISTS w_positions (
    account INTEGER NOT NULL, symbol TEXT NOT NULL, qty REAL NOT NULL, avg_entry REAL NOT NULL,
    opened_ts REAL, PRIMARY KEY (account, symbol)
);
CREATE TABLE IF NOT EXISTS w_fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account INTEGER NOT NULL, order_id TEXT, symbol TEXT NOT NULL,
    side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL, fee REAL NOT NULL DEFAULT 0,
    realized REAL NOT NULL DEFAULT 0, ts REAL NOT NULL
);
"""


def _cfg() -> dict:
    w = config.load().get("wallet", {})
    return {"start_cash": float(w.get("start_cash", 100_000)), "spread_bps": float(w.get("spread_bps", 3)),
            "slippage_bps": float(w.get("slippage_bps", 2)), "commission_per_share": float(w.get("commission_per_share", 0)),
            "leverage": float(w.get("leverage", 2)), "allow_short": bool(w.get("allow_short", True)),
            "name": w.get("name", "Desk Wallet")}


def _init() -> None:
    global _ready
    if _ready:
        return
    with store.db() as c:
        c.executescript(SCHEMA)
        if not c.execute("SELECT 1 FROM w_account WHERE id=1").fetchone():
            w = _cfg()
            c.execute("INSERT INTO w_account (id, name, start_cash, cash, created_ts, reset_ts) VALUES (1, ?, ?, ?, ?, ?)",
                      (w["name"], w["start_cash"], w["start_cash"], _now(), _now()))
    _ready = True


def connected() -> bool:
    return True


def _px(p: float) -> float:
    return round(float(p), 2) if p >= 1 else round(float(p), 4)


def _costs(price: float) -> float:
    """Half the spread plus slippage, per share, paid on every market-style fill."""
    w = _cfg()
    half = max(0.005, price * w["spread_bps"] / 2 / 1e4)
    return half + price * w["slippage_bps"] / 1e4


def _mark(symbol: str) -> float | None:
    try:
        return data.last_price(symbol)
    except Exception:
        return None


# ------------------------------------------------------------------ reads

def _acct_row() -> dict:
    _init()
    return store.one("SELECT * FROM w_account WHERE id=1")


def _positions_raw() -> list[dict]:
    _init()
    return store.rows("SELECT * FROM w_positions WHERE account=1 AND ABS(qty) > 1e-9 ORDER BY symbol")


def positions() -> list[dict]:
    out = []
    for p in _positions_raw():
        price = _mark(p["symbol"]) or p["avg_entry"]
        qty = p["qty"]
        upl = (price - p["avg_entry"]) * qty
        cost = abs(p["avg_entry"] * qty) or 1e-9
        out.append({"symbol": p["symbol"], "qty": qty, "side": "long" if qty > 0 else "short",
                    "avg_entry": p["avg_entry"], "price": price, "market_value": price * qty,
                    "unrealized_pl": upl, "unrealized_plpc": upl / cost * 100, "change_today": None})
    return out


def position(symbol: str) -> dict | None:
    return next((p for p in positions() if p["symbol"] == symbol.upper()), None)


def account() -> dict:
    a = _acct_row()
    pos = positions()
    mv = sum(p["market_value"] for p in pos)
    gross = sum(abs(p["market_value"]) for p in pos)
    equity = a["cash"] + mv
    day = clock.today_str()
    key = f"wallet:day_start:{day}"
    last_eq = store.kv_get(key)
    if last_eq is None:
        last_eq = equity
        store.kv_set(key, equity)
    w = _cfg()
    return {
        "id": "desk-wallet-1", "number": a["name"] or w["name"], "status": "ACTIVE", "provider": "Desk Wallet",
        "equity": equity, "last_equity": last_eq, "day_pnl": equity - last_eq,
        "day_pnl_pct": (equity / last_eq - 1) * 100 if last_eq else 0.0,
        "cash": a["cash"], "buying_power": max(0.0, equity * w["leverage"] - gross),
        "daytrading_buying_power": None, "pattern_day_trader": False, "daytrade_count": 0,
        "trading_blocked": False, "shorting_enabled": w["allow_short"], "paper": True,
        "start_cash": a["start_cash"], "total_pnl": equity - a["start_cash"],
        "total_pnl_pct": (equity / a["start_cash"] - 1) * 100 if a["start_cash"] else 0.0,
        "since": a["reset_ts"],
    }


def _iso(ts):
    return pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(clock.NY).isoformat() if ts else None


def _odict(o: dict, legs: list[dict] | None = None) -> dict:
    return {"id": o["id"], "client_order_id": o["client_order_id"], "symbol": o["symbol"], "side": o["side"],
            "type": o["type"], "qty": o["qty"], "filled_qty": o["filled_qty"], "filled_avg_price": o["filled_avg_price"],
            "limit_price": o["limit_price"], "stop_price": o["stop_price"], "status": o["status"],
            "order_class": o["order_class"], "role": o["role"], "submitted_at": _iso(o["submitted_ts"]),
            "filled_at": _iso(o["filled_ts"]), "legs": [_odict(l) for l in (legs or [])]}


def _legs(parent_id: str) -> list[dict]:
    return store.rows("SELECT * FROM w_orders WHERE parent_id=? ORDER BY role", (parent_id,))


def get_order(order_id: str) -> dict:
    _init()
    o = store.one("SELECT * FROM w_orders WHERE id=?", (order_id,))
    if not o:
        raise BrokerError(f"order {order_id} not found")
    return _odict(o, _legs(o["id"]) if not o["parent_id"] else None)


def orders(status: str = "open", symbols: list[str] | None = None, limit: int = 100) -> list[dict]:
    _init()
    tops = store.rows("SELECT * FROM w_orders WHERE account=1 AND parent_id IS NULL ORDER BY submitted_ts DESC LIMIT ?",
                      (max(limit * 3, 300),))
    out = []
    for o in tops:
        if symbols and o["symbol"] not in [s.upper() for s in symbols]:
            continue
        legs = _legs(o["id"])
        is_open = o["status"] in OPEN or any(l["status"] in OPEN for l in legs)
        if (status == "open" and not is_open) or (status == "closed" and is_open):
            continue
        out.append(_odict(o, legs))
        if len(out) >= limit:
            break
    return out


def asset(symbol: str) -> dict:
    return {"symbol": symbol.upper(), "tradable": True, "shortable": _cfg()["allow_short"], "easy_to_borrow": True,
            "fractionable": True, "exchange": "SIM"}


def portfolio_history(period: str = "1M", timeframe: str = "1D") -> dict:
    days = {"1D": 1, "1W": 7, "1M": 30, "3M": 90, "1A": 365}.get(period, 30)
    a = _acct_row()
    since = max(_now() - days * 86400, a["reset_ts"] or 0)
    rows = store.rows("SELECT ts, equity FROM equity WHERE ts >= ? ORDER BY ts", (since,))
    return {"timestamp": [int(r["ts"]) for r in rows], "equity": [r["equity"] for r in rows],
            "profit_loss": [r["equity"] - a["start_cash"] for r in rows], "base_value": a["start_cash"]}


def fills(limit: int = 200) -> list[dict]:
    _init()
    return store.rows("SELECT * FROM w_fills WHERE account=1 ORDER BY id DESC LIMIT ?", (limit,))


# ------------------------------------------------------------------ the book-keeping

def _apply_fill(c, order: dict, qty: float, price: float, ts: float) -> None:
    """Move cash and position for a fill, record realized P&L, mark the order filled."""
    w = _cfg()
    sym = order["symbol"]
    signed = qty if order["side"] == "buy" else -qty
    fee = abs(qty) * w["commission_per_share"]
    row = c.execute("SELECT qty, avg_entry, opened_ts FROM w_positions WHERE account=1 AND symbol=?", (sym,)).fetchone()
    q0, avg0 = (row[0], row[1]) if row else (0.0, 0.0)
    realized = 0.0
    if q0 == 0 or (q0 > 0) == (signed > 0):
        q1 = q0 + signed
        avg1 = (q0 * avg0 + signed * price) / q1
    else:
        closing = min(abs(signed), abs(q0))
        realized = closing * (price - avg0) * (1 if q0 > 0 else -1)
        q1 = q0 + signed
        avg1 = avg0 if abs(q1) > 1e-9 and (q1 > 0) == (q0 > 0) else price
    realized -= fee
    c.execute("UPDATE w_account SET cash = cash - ? - ? WHERE id=1", (signed * price, fee))
    if abs(q1) < 1e-9:
        c.execute("DELETE FROM w_positions WHERE account=1 AND symbol=?", (sym,))
    elif row:
        c.execute("UPDATE w_positions SET qty=?, avg_entry=? WHERE account=1 AND symbol=?", (q1, avg1, sym))
    else:
        c.execute("INSERT INTO w_positions (account, symbol, qty, avg_entry, opened_ts) VALUES (1, ?, ?, ?, ?)",
                  (sym, q1, avg1, ts))
    c.execute("INSERT INTO w_fills (account, order_id, symbol, side, qty, price, fee, realized, ts) VALUES (1,?,?,?,?,?,?,?,?)",
              (order["id"], sym, order["side"], qty, price, fee, realized, ts))
    c.execute("UPDATE w_orders SET status='filled', filled_qty=?, filled_avg_price=?, filled_ts=? WHERE id=?",
              (qty, price, ts, order["id"]))


def _fill(order: dict, price: float, ts: float | None = None) -> None:
    ts = ts or _now()
    price = _px(price)
    with store.db() as c:
        cur = c.execute("SELECT status FROM w_orders WHERE id=?", (order["id"],)).fetchone()
        if not cur or cur[0] not in OPEN:
            return
        _apply_fill(c, order, order["qty"], price, ts)
        if order["role"] == "entry":
            c.execute("UPDATE w_orders SET status='new', active_ts=? WHERE parent_id=? AND status='held'", (ts, order["id"]))
        elif order["role"] in ("stop", "target") and order["parent_id"]:
            c.execute("UPDATE w_orders SET status='canceled', note='other side of the bracket filled' "
                      "WHERE parent_id=? AND id<>? AND status IN ('new','held')", (order["parent_id"], order["id"]))


def _new_order(c, **f) -> dict:
    f.setdefault("id", uuid.uuid4().hex)
    f.setdefault("account", 1)
    f.setdefault("submitted_ts", _now())
    cols = ",".join(f)
    c.execute(f"INSERT INTO w_orders ({cols}) VALUES ({','.join('?' * len(f))})", tuple(f.values()))
    return f


def _row(order_id: str) -> dict:
    return store.one("SELECT * FROM w_orders WHERE id=?", (order_id,))


# ------------------------------------------------------------------ matching against real prices

def _check(o: dict, bar: pd.Series) -> float | None:
    """Fill price if this 1-minute bar fills the order, else None."""
    lo, hi, op = float(bar["low"]), float(bar["high"]), float(bar["open"])
    if o["type"] == "limit":
        lp = o["limit_price"]
        if o["side"] == "buy" and lo <= lp - 0.01:          # traded through, not just touched
            return min(lp, op)
        if o["side"] == "sell" and hi >= lp + 0.01:
            return max(lp, op)
    elif o["type"] == "stop":
        sp = o["stop_price"]
        if o["side"] == "sell" and lo <= sp:                 # gapped through -> the worse price
            return min(sp, op) - _costs(sp)
        if o["side"] == "buy" and hi >= sp:
            return max(sp, op) + _costs(sp)
    return None


def _marketable(o: dict, last: float) -> float | None:
    """An order placed at a price the market is already through fills right away, at the market."""
    c = _costs(last)
    if o["type"] == "limit":
        if o["side"] == "buy" and last + c <= o["limit_price"]:
            return last + c
        if o["side"] == "sell" and last - c >= o["limit_price"]:
            return last - c
    elif o["type"] == "stop":
        if o["side"] == "sell" and last <= o["stop_price"]:
            return last - c
        if o["side"] == "buy" and last >= o["stop_price"]:
            return last + c
    elif o["type"] == "market":
        return last + c if o["side"] == "buy" else last - c
    return None


_RANK = {"entry": 0, "close": 0, "stop": 1, "target": 2}     # within one bar: stop before target (pessimistic)


def _live(sym: str) -> list[dict]:
    return store.rows("SELECT * FROM w_orders WHERE account=1 AND symbol=? AND status='new'", (sym,))


def _process_symbol(sym: str) -> int:
    n = 0
    live = _live(sym)
    if not live:
        return 0
    bars = data.bars(sym, "1Min", 1)
    if bars is not None and len(bars):
        t0 = min(((o["active_ts"] or o["submitted_ts"]) // 60) * 60 for o in live)
        bars = bars[bars.index >= pd.Timestamp(t0, unit="s", tz="UTC")]
        for ts_idx, bar in bars.iterrows():
            bar_ts = ts_idx.timestamp()
            for _ in range(3):                    # an entry can fill and get stopped in the same bar
                changed = False
                for o in sorted(_live(sym), key=lambda x: _RANK.get(x["role"], 0)):
                    first = ((o["active_ts"] or o["submitted_ts"]) // 60) * 60     # the minute it went live
                    # entries, targets and moved stops need a bar that started after they went live (no filling
                    # on old prints); a fresh protective stop may trigger in the very bar its entry filled
                    same_bar_ok = o["role"] == "stop" and o["note"] != "stop moved"
                    if bar_ts < first + (0 if same_bar_ok else 60):
                        continue
                    px = _check(o, bar)
                    if px is not None:
                        _fill(o, px, ts=min(_now(), bar_ts + 59))
                        n += 1
                        changed = True
                if not changed:
                    break
    # the price right now: a stop that is already crossed goes out at the market
    last = _mark(sym)
    if last:
        for o in _live(sym):
            if o["role"] == "stop":
                px = _marketable(o, last)
                if px is not None:
                    _fill(o, px)
                    n += 1
    return n


def process() -> int:
    """Run the matching engine once: fill what the market filled, expire stale day orders. Returns #fills."""
    _init()
    with _lock:
        now = clock.now()
        # unfilled entry orders are day orders: they die at the 16:00 close
        for o in store.rows("SELECT * FROM w_orders WHERE account=1 AND status='new' AND role='entry'"):
            sub_day = pd.Timestamp(o["submitted_ts"], unit="s", tz="UTC").tz_convert(clock.NY).date()
            if now.date() > sub_day or now.hour >= 16:
                with store.db() as c:
                    c.execute("UPDATE w_orders SET status='expired', note='day order not filled by the close' WHERE id=?", (o["id"],))
                    c.execute("UPDATE w_orders SET status='canceled' WHERE parent_id=? AND status='held'", (o["id"],))
        n = 0
        for sym in {o["symbol"] for o in store.rows("SELECT symbol FROM w_orders WHERE account=1 AND status='new'")}:
            try:
                n += _process_symbol(sym)
            except Exception as e:
                store.post("DESK", f"wallet: could not price {sym} ({type(e).__name__}: {e})", sym, kind="error")
        return n


# ------------------------------------------------------------------ writes

def submit_bracket(symbol: str, side: str, qty: float, entry: float, stop: float, target: float,
                   order_type: str = "limit", tag: str | None = None) -> dict:
    """Entry (limit or market) with an attached stop-loss and take-profit (one cancels the other)."""
    _init()
    w = _cfg()
    symbol = symbol.upper()
    qty = float(qty)
    if qty <= 0:
        raise BrokerError("quantity must be above zero")
    if side == "long" and not (stop < entry < target):
        raise BrokerError(f"long bracket needs stop < entry < target, got {stop} / {entry} / {target}")
    if side == "short" and not (target < entry < stop):
        raise BrokerError(f"short bracket needs target < entry < stop, got {target} / {entry} / {stop}")
    if side == "short" and not w["allow_short"]:
        raise BrokerError("short selling is turned off in the wallet settings")
    last = _mark(symbol)
    if not last:
        raise BrokerError(f"no live price for {symbol}")
    acct = account()
    if qty * max(entry, last) > acct["buying_power"]:
        raise BrokerError(f"not enough buying power: {qty * entry:,.0f} needed, {acct['buying_power']:,.0f} available")
    with _lock:
        now = _now()
        pid = uuid.uuid4().hex
        coid = f"desk-{tag or 'x'}-{pid[:10]}"
        open_side, exit_side = ("buy", "sell") if side == "long" else ("sell", "buy")
        with store.db() as c:
            _new_order(c, id=pid, client_order_id=coid, symbol=symbol, side=open_side,
                       type="market" if order_type == "market" else "limit", qty=qty,
                       limit_price=None if order_type == "market" else _px(entry), status="new",
                       order_class="bracket", role="entry", submitted_ts=now, active_ts=now)
            _new_order(c, client_order_id=coid + "-sl", symbol=symbol, side=exit_side, type="stop", qty=qty,
                       stop_price=_px(stop), status="held", order_class="bracket", parent_id=pid, role="stop", submitted_ts=now)
            _new_order(c, client_order_id=coid + "-tp", symbol=symbol, side=exit_side, type="limit", qty=qty,
                       limit_price=_px(target), status="held", order_class="bracket", parent_id=pid, role="target",
                       submitted_ts=now)
        px = _marketable(_row(pid), last)
        if px is not None:
            _fill(_row(pid), px)
        return get_order(pid)


def cancel(order_id: str) -> None:
    _init()
    with _lock:
        o = _row(order_id)
        if not o:
            raise BrokerError(f"order {order_id} not found")
        if o["status"] not in OPEN:
            return
        store.execute("UPDATE w_orders SET status='canceled' WHERE id=?", (order_id,))
        if o["role"] == "entry":
            store.execute("UPDATE w_orders SET status='canceled' WHERE parent_id=? AND status IN ('new','held')", (order_id,))


def replace_stop(order_id: str, new_stop: float) -> dict:
    _init()
    with _lock:
        o = _row(order_id)
        if not o or o["type"] != "stop" or o["status"] not in OPEN:
            raise BrokerError(f"stop order {order_id} is not working")
        # a moved stop only counts from now on: never re-test it against bars printed before the move
        store.execute("UPDATE w_orders SET stop_price=?, active_ts=?, note='stop moved' WHERE id=?",
                      (_px(new_stop), _now(), order_id))
        return get_order(order_id)


def cancel_symbol_orders(symbol: str) -> int:
    _init()
    with _lock, store.db() as c:
        return c.execute("UPDATE w_orders SET status='canceled' WHERE account=1 AND symbol=? AND status IN ('new','held')",
                         (symbol.upper(),)).rowcount


def close(symbol: str) -> dict | None:
    """Cancel the symbol's working orders, then close the position at the market (spread + slippage paid)."""
    _init()
    symbol = symbol.upper()
    with _lock:
        cancel_symbol_orders(symbol)
        row = store.one("SELECT qty FROM w_positions WHERE account=1 AND symbol=?", (symbol,))
        if not row or abs(row["qty"]) < 1e-9:
            return None
        last = _mark(symbol)
        if not last:
            raise BrokerError(f"no live price for {symbol}; cannot close right now")
        qty = abs(row["qty"])
        side = "sell" if row["qty"] > 0 else "buy"
        oid = uuid.uuid4().hex
        with store.db() as c:
            _new_order(c, id=oid, client_order_id=f"desk-close-{oid[:10]}", symbol=symbol, side=side, type="market",
                       qty=qty, status="new", order_class="simple", role="close", active_ts=_now())
        _fill(_row(oid), _marketable(_row(oid), last))
        return get_order(oid)


def flatten_all() -> dict:
    n = 0
    for p in _positions_raw():
        if close(p["symbol"]):
            n += 1
    store.execute("UPDATE w_orders SET status='canceled' WHERE account=1 AND status IN ('new','held')")
    return {"closed": n}


def reset(start_cash: float | None = None, name: str | None = None) -> dict:
    """Start the wallet over: cancel everything, drop positions, set the cash. Only when flat."""
    _init()
    with _lock:
        if _positions_raw():
            raise BrokerError("close the open positions first (or press Stop everything), then reset")
        cash = float(start_cash or _cfg()["start_cash"])
        if cash < 1:
            raise BrokerError("starting balance must be at least $1")
        with store.db() as c:
            c.execute("UPDATE w_orders SET status='canceled' WHERE account=1 AND status IN ('new','held')")
            c.execute("UPDATE w_account SET start_cash=?, cash=?, reset_ts=?, name=COALESCE(?, name) WHERE id=1",
                      (cash, cash, _now(), name))
        store.kv_set(f"wallet:day_start:{clock.today_str()}", cash)
        return account()
