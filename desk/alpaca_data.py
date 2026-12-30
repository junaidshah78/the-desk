"""Alpaca as a DATA source only: Benzinga news and years of full-market (SIP) history. Never trading.

This module imports only Alpaca's market-data clients, never the order-placing client, so these keys
cannot place, change or cancel an order from here. All trades go to the Desk Wallet.

What the free Alpaca plan gives (tested):
- historical bars from every US exchange (SIP), years back, up to 15 minutes ago
- live bars from IEX only (one exchange, thin volume) -> used only as a backup when Yahoo is down
- Benzinga news, real time, about the last year
Keys in .env: ALPACA_API_KEY / ALPACA_SECRET_KEY (paper keys are fine; they are only used to read data).
"""

from __future__ import annotations

import datetime as dt
import threading

import pandas as pd
from dotenv import dotenv_values

from . import clock, config

_lock = threading.Lock()
_clients: dict[str, object] = {}
SIP_DELAY = dt.timedelta(minutes=16)


def keys() -> tuple[str | None, str | None]:
    env = dotenv_values(config.ROOT / ".env")
    k = (env.get("ALPACA_API_KEY") or "").strip()
    s = (env.get("ALPACA_SECRET_KEY") or "").strip()
    if not k or not s or k.startswith("PKxxxx"):
        return None, None
    return k, s


def available() -> bool:
    k, s = keys()
    return bool(k and s) and config.load().get("alpaca_data", {}).get("enabled", True)


def _client(kind: str):
    with _lock:
        if kind not in _clients:
            k, s = keys()
            if kind == "bars":
                from alpaca.data.historical import StockHistoricalDataClient
                _clients[kind] = StockHistoricalDataClient(k, s)
            else:
                from alpaca.data.historical.news import NewsClient
                _clients[kind] = NewsClient(k, s)
        return _clients[kind]


# ------------------------------------------------------------------ news (Benzinga)

def news(symbols: list[str] | None = None, hours: float = 24, limit: int = 50,
         as_of: dt.datetime | None = None) -> list[dict]:
    """Headlines from the `hours` before `as_of` (default now). as_of lets the backtester see only past news."""
    from alpaca.data.requests import NewsRequest
    end = (as_of or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    start = end - dt.timedelta(hours=hours)
    req = NewsRequest(symbols=",".join(symbols) if symbols else None, start=start, end=end,
                      limit=min(limit, 50), include_content=False, sort="desc")
    res = _client("news").get_news(req)
    out = []
    for n in (res.data.get("news", []) if hasattr(res, "data") else []):
        out.append({"headline": n.headline, "summary": (n.summary or "")[:400], "source": n.source or "Benzinga",
                    "url": n.url, "time": n.created_at.astimezone(clock.NY).isoformat(), "symbols": list(n.symbols or [])})
    return out


# ------------------------------------------------------------------ bars

def bars(symbols: list[str], base: str, start: dt.datetime, end: dt.datetime | None = None,
         live_tail: bool = False) -> dict[str, pd.DataFrame]:
    """Full-market (SIP) bars between start and end. The free plan stops 16 minutes before now;
    with live_tail=True the missing last minutes are filled from IEX (one exchange, so thin volume)."""
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    tf = {"1Min": TimeFrame(1, TimeFrameUnit.Minute), "5Min": TimeFrame(5, TimeFrameUnit.Minute),
          "1Day": TimeFrame(1, TimeFrameUnit.Day)}[base]
    now = dt.datetime.now(dt.timezone.utc)
    end = min((end or now).astimezone(dt.timezone.utc), now - SIP_DELAY)
    start = start.astimezone(dt.timezone.utc)

    def get(feed, s, e):
        if s >= e:
            return None
        req = StockBarsRequest(symbol_or_symbols=symbols, timeframe=tf, start=s, end=e,
                               adjustment=Adjustment.SPLIT, feed=feed, limit=None)
        return _client("bars").get_stock_bars(req).df

    parts = [get(DataFeed.SIP, start, end)]
    if live_tail:
        try:
            parts.append(get(DataFeed.IEX, end, now))
        except Exception:
            pass
    out: dict[str, pd.DataFrame] = {}
    for sym in symbols:
        frames = []
        for df in parts:
            if df is None or df.empty:
                continue
            try:
                d = df.xs(sym, level=0)[["open", "high", "low", "close", "volume"]].copy()
            except KeyError:
                continue
            d.index = pd.to_datetime(d.index, utc=True).tz_convert(clock.NY)
            frames.append(d.astype(float))
        d = pd.concat(frames) if frames else pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        out[sym] = d[~d.index.duplicated(keep="first")].sort_index()
    return out
