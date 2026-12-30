"""SQLite journal: the desk feed (the "group chat"), proposals, trades, equity."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import clock
from .config import DATA_DIR, DB_PATH

_local = threading.local()
_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS feed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    day TEXT NOT NULL,
    bot TEXT NOT NULL,
    symbol TEXT,
    kind TEXT NOT NULL DEFAULT 'post',
    text TEXT NOT NULL,
    data TEXT
);
CREATE INDEX IF NOT EXISTS feed_day ON feed(day);

CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    setup TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    entry REAL NOT NULL,
    stop REAL NOT NULL,
    target REAL NOT NULL,
    qty INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0,
    verdict TEXT NOT NULL DEFAULT 'PENDING',
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT,
    analysis TEXT,
    skeptic TEXT,
    research TEXT,
    expires_ts REAL
);
CREATE INDEX IF NOT EXISTS proposals_day ON proposals(day);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    setup TEXT,
    timeframe TEXT,
    qty INTEGER NOT NULL,
    planned_entry REAL,
    entry_price REAL,
    stop REAL,
    initial_stop REAL,
    target REAL,
    entry_order_id TEXT,
    stop_order_id TEXT,
    target_order_id TEXT,
    exit_order_id TEXT,
    atr REAL,
    submitted_ts REAL,
    entry_ts REAL,
    exit_price REAL,
    exit_ts REAL,
    exit_reason TEXT,
    pnl REAL,
    r_multiple REAL,
    mfe_r REAL DEFAULT 0,
    mae_r REAL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'submitted',
    notes TEXT
);
CREATE INDEX IF NOT EXISTS trades_day ON trades(day);
CREATE INDEX IF NOT EXISTS trades_status ON trades(status);

CREATE TABLE IF NOT EXISTS equity (
    ts REAL PRIMARY KEY,
    equity REAL NOT NULL,
    cash REAL,
    day_pnl REAL
);

CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


def _connect() -> sqlite3.Connection:
    global _initialized
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
    with _init_lock:
        if not _initialized:
            conn.executescript(SCHEMA)
            conn.commit()
            _initialized = True
    return conn


@contextmanager
def db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def rows(sql: str, args=()) -> list[dict]:
    with db() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql: str, args=()) -> dict | None:
    r = rows(sql, args)
    return r[0] if r else None


def execute(sql: str, args=()) -> int:
    with db() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


# ------------------------------------------------------------------ feed

BOTS = ("SCOUT", "NEWS", "CHART", "SKEPTIC", "SIZER", "EXECUTOR", "MANAGER", "DESK", "CLAUDE", "YOU")


def post(bot: str, text: str, symbol: str | None = None, kind: str = "post", data: dict | None = None) -> int:
    bot = bot.upper()
    return execute(
        "INSERT INTO feed(ts, day, bot, symbol, kind, text, data) VALUES (?,?,?,?,?,?,?)",
        (time.time(), clock.today_str(), bot, symbol, kind, text, json.dumps(data, default=str) if data else None),
    )


def feed(since_id: int = 0, limit: int = 200, day: str | None = None) -> list[dict]:
    if day:
        out = rows("SELECT * FROM feed WHERE id > ? AND day = ? ORDER BY id DESC LIMIT ?", (since_id, day, limit))
    else:
        out = rows("SELECT * FROM feed WHERE id > ? ORDER BY id DESC LIMIT ?", (since_id, limit))
    for r in out:
        r["data"] = json.loads(r["data"]) if r["data"] else None
    return list(reversed(out))


# ------------------------------------------------------------------ kv

def kv_get(k: str, default=None):
    r = one("SELECT v FROM kv WHERE k = ?", (k,))
    return json.loads(r["v"]) if r else default


def kv_set(k: str, v) -> None:
    execute("INSERT INTO kv(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, json.dumps(v, default=str)))


# ------------------------------------------------------------------ proposals

def _decode_proposal(r: dict | None) -> dict | None:
    if not r:
        return r
    for f in ("analysis", "skeptic", "research"):
        r[f] = json.loads(r[f]) if r.get(f) else None
    return r


def add_proposal(p: dict) -> int:
    return execute(
        """INSERT INTO proposals(ts, day, symbol, side, setup, timeframe, entry, stop, target, qty, score,
           verdict, status, reason, analysis, skeptic, research, expires_ts)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            time.time(), clock.today_str(), p["symbol"], p["side"], p["setup"], p["timeframe"],
            p["entry"], p["stop"], p["target"], p.get("qty", 0), p.get("score", 0),
            p.get("verdict", "PENDING"), p.get("status", "pending"), p.get("reason"),
            json.dumps(p.get("analysis"), default=str), json.dumps(p.get("skeptic"), default=str),
            json.dumps(p.get("research"), default=str) if p.get("research") else None,
            p.get("expires_ts"),
        ),
    )


def get_proposal(pid: int) -> dict | None:
    return _decode_proposal(one("SELECT * FROM proposals WHERE id = ?", (pid,)))


def proposals(day: str | None = None, status: str | None = None, limit: int = 100) -> list[dict]:
    q, a = "SELECT * FROM proposals WHERE 1=1", []
    if day:
        q += " AND day = ?"
        a.append(day)
    if status:
        q += " AND status = ?"
        a.append(status)
    q += " ORDER BY id DESC LIMIT ?"
    a.append(limit)
    return [_decode_proposal(r) for r in rows(q, a)]


def update_proposal(pid: int, **fields) -> None:
    if not fields:
        return
    for f in ("analysis", "skeptic", "research"):
        if f in fields and not isinstance(fields[f], (str, type(None))):
            fields[f] = json.dumps(fields[f], default=str)
    cols = ", ".join(f"{k} = ?" for k in fields)
    execute(f"UPDATE proposals SET {cols} WHERE id = ?", (*fields.values(), pid))


# ------------------------------------------------------------------ trades

def add_trade(t: dict) -> int:
    keys = list(t.keys())
    return execute(
        f"INSERT INTO trades({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
        tuple(t[k] for k in keys),
    )


def update_trade(tid: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    execute(f"UPDATE trades SET {cols} WHERE id = ?", (*fields.values(), tid))


def trades(day: str | None = None, status: str | None = None, limit: int = 500) -> list[dict]:
    q, a = "SELECT * FROM trades WHERE 1=1", []
    if day:
        q += " AND day = ?"
        a.append(day)
    if status:
        q += " AND status = ?"
        a.append(status)
    q += " ORDER BY id DESC LIMIT ?"
    a.append(limit)
    return rows(q, a)


def open_trades() -> list[dict]:
    return rows("SELECT * FROM trades WHERE status IN ('submitted', 'open') ORDER BY id")


def record_equity(equity: float, cash: float | None, day_pnl: float | None) -> None:
    execute("INSERT OR REPLACE INTO equity(ts, equity, cash, day_pnl) VALUES (?,?,?,?)",
            (time.time(), equity, cash, day_pnl))
