"""Market data: Yahoo Finance charts (free, real time for US stocks) for everything live; Alpaca (data only)
as the backup when Yahoo fails and for years of full-market history in backtests.

Everything returns pandas DataFrames indexed by New York time with columns
open, high, low, close, volume. Intraday frames are regular-session only
(9:30-16:00), and 15/30/60-minute bars are built from 5-minute bars aligned
to the 9:30 open, the way TradingView draws US stocks. Yahoo volume is the
consolidated tape (all exchanges), so relative-volume readings are meaningful.
"""

from __future__ import annotations

import datetime as dt
import threading
import time

import pandas as pd

from . import clock, yahoo

TF_MINUTES = {"1Min": 1, "5Min": 5, "15Min": 15, "30Min": 30, "1Hour": 60}
LOOKBACK_DAYS = {"1Min": 3, "5Min": 6, "15Min": 15, "30Min": 25, "1Hour": 45, "1Day": 400}
CACHE_TTL = {"1Min": 10, "5Min": 20, "1Day": 600}

_cache: dict[tuple, tuple[float, pd.DataFrame]] = {}
_cache_lock = threading.Lock()


def source() -> str:
    return "yahoo"


# ------------------------------------------------------------------ raw fetch

def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])


def _yahoo_bars(symbol: str, base: str, days: int) -> pd.DataFrame:
    interval = {"1Min": "1m", "5Min": "5m", "1Day": "1d"}[base]
    if base == "1Day":
        rng = "5d" if days <= 5 else "2y"
    elif base == "1Min":
        rng = "1d" if days <= 1 else "5d"
    else:
        rng = "1d" if days <= 1 else "5d" if days <= 4 else "10d" if days <= 9 else "60d"
    res = yahoo.chart(symbol, rng, interval)
    ts = res.get("timestamp") or []
    if not ts:
        return _empty()
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({k: q.get(k) for k in ("open", "high", "low", "close", "volume")},
                      index=pd.to_datetime(ts, unit="s", utc=True).tz_convert(clock.NY))
    df = df.dropna(subset=["open", "high", "low", "close"]).astype(float)
    if base == "1Day":
        df.index = df.index.normalize()
        return df[~df.index.duplicated(keep="last")]
    # Yahoo appends a live tick (e.g. 14:33:54) that is not a bar: keep only interval-aligned rows
    step = 1 if base == "1Min" else 5
    df = df[(df.index.second == 0) & (df.index.minute % step == 0)]
    df = df[~df.index.duplicated(keep="last")]
    # rare bogus volume prints: cap at 12x the trailing median
    med = df["volume"].replace(0, float("nan")).rolling(200, min_periods=20).median().bfill()
    df["volume"] = df["volume"].clip(upper=(med * 12).fillna(df["volume"].max()))
    return df


def _rth(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    t = df.index.time
    return df[(t >= dt.time(9, 30)) & (t < dt.time(16, 0))]


CANON_DAYS = {"1Min": 4, "5Min": 50, "1Day": 400}
INCR_DAYS = {"1Min": 1, "5Min": 2, "1Day": 5}


def _base_bars(symbols: list[str], base: str, days: int) -> dict[str, pd.DataFrame]:
    """One canonical window per (symbol, base), sliced here, so every timeframe shares one download."""
    full = _base_full(symbols, base)
    now = pd.Timestamp(clock.now())
    cutoff = (now.normalize() if base == "1Day" else now) - pd.Timedelta(days=days)
    return {s: (d[d.index >= cutoff] if len(d) else d) for s, d in full.items()}


def _fetch(symbols: list[str], base: str, days: int) -> dict[str, pd.DataFrame]:
    from concurrent.futures import ThreadPoolExecutor
    out: dict[str, pd.DataFrame] = {}

    def one(sym):
        for attempt in range(2):
            try:
                return sym, _yahoo_bars(sym, base, days)
            except Exception:
                time.sleep(0.4)
        return sym, _empty()
    with ThreadPoolExecutor(max_workers=12) as ex:
        out.update(dict(ex.map(one, symbols)))
    # backup: if Yahoo failed for a symbol, use Alpaca (full-market history + IEX for the last 15 minutes)
    missing = [s for s, d in out.items() if d.empty]
    if missing:
        try:
            from . import alpaca_data
            if alpaca_data.available():
                start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days + (3 if base != "1Day" else 10))
                for i in range(0, len(missing), 30):
                    out.update({k: v for k, v in alpaca_data.bars(missing[i:i + 30], base, start, live_tail=True).items()
                                if len(v)})
        except Exception:
            pass
    if base == "1Day":
        for s, d in out.items():
            if len(d):
                d.index = d.index.normalize()
    else:
        out = {s: _rth(d) for s, d in out.items()}
    return out


def _base_full(symbols: list[str], base: str) -> dict[str, pd.DataFrame]:
    """Full download the first time; after that only the last day or two, merged into the cache."""
    now = time.time()
    out: dict[str, pd.DataFrame] = {}
    cold, stale = [], []
    with _cache_lock:
        for s in symbols:
            hit = _cache.get((s, base))
            if hit is None or hit[1].empty:
                cold.append(s)
            elif now - hit[0] >= CACHE_TTL.get(base, 30):
                stale.append(s)
            else:
                out[s] = hit[1]
    for group, days in ((cold, CANON_DAYS[base]), (stale, INCR_DAYS[base])):
        if not group:
            continue
        fetched = _fetch(group, base, days)
        for s in group:
            d = fetched.get(s, _empty())
            with _cache_lock:
                old = _cache.get((s, base))
                if old is not None and len(old[1]) and len(d):
                    d = pd.concat([old[1][old[1].index < d.index[0]], d])
                elif old is not None and len(old[1]) and d.empty:
                    d = old[1]
                _cache[(s, base)] = (now, d)
            out[s] = d
    return out


def _resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Session-aligned bars: buckets start at 9:30 (9:30, 10:30, ... for 1h). One vectorized groupby."""
    if df.empty or minutes <= 5:
        return df
    idx = df.index
    since_open = (idx.hour * 60 + idx.minute) - 570
    bucket = (since_open // minutes) * minutes
    labels = idx.normalize() + pd.to_timedelta(570 + bucket, unit="m")
    out = df.groupby(labels).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                 close=("close", "last"), volume=("volume", "sum"))
    out.index.name = None
    return out.dropna(subset=["open"])


# ------------------------------------------------------------------ public API

def bars(symbol: str, tf: str = "5Min", days: int | None = None) -> pd.DataFrame:
    return bars_multi([symbol], tf, days)[symbol]


def bars_multi(symbols: list[str], tf: str = "5Min", days: int | None = None) -> dict[str, pd.DataFrame]:
    symbols = [s.upper() for s in symbols]
    days = days or LOOKBACK_DAYS.get(tf, 10)
    if tf == "1Day":
        return _base_bars(symbols, "1Day", days)
    if tf == "1Min":
        return _base_bars(symbols, "1Min", days)
    base = _base_bars(symbols, "5Min", days)
    m = TF_MINUTES[tf]
    return {s: _resample(d, m) for s, d in base.items()}


def drop_forming(df: pd.DataFrame, tf: str, t: dt.datetime | None = None) -> pd.DataFrame:
    """Remove the last bar if it has not closed yet. Decisions use closed bars only."""
    if df.empty or tf == "1Day":
        return df
    t = t or clock.now()
    m = TF_MINUTES[tf]
    last = df.index[-1]
    if last + pd.Timedelta(minutes=m) > t:
        return df.iloc[:-1]
    return df


def snapshot(symbols: list[str]) -> dict[str, dict]:
    """Last price, day change, prior close, volume so far. Built from bars so it works on either source."""
    intraday = bars_multi(symbols, "5Min", 6)
    daily = bars_multi(symbols, "1Day", 30)
    out = {}
    today = clock.now().date()
    for s in symbols:
        d5, dd = intraday.get(s, _empty()), daily.get(s, _empty())
        if d5.empty:
            continue
        last = float(d5["close"].iloc[-1])
        sessions = sorted(set(d5.index.date))
        cur_day = sessions[-1]
        today_bars = d5[d5.index.date == cur_day]
        prev_bars = d5[d5.index.date == sessions[-2]] if len(sessions) > 1 else None
        prev_close = float(prev_bars["close"].iloc[-1]) if prev_bars is not None and len(prev_bars) else None
        if not dd.empty:
            dd_prev = dd[dd.index.date < cur_day]
            if len(dd_prev):
                prev_close = float(dd_prev["close"].iloc[-1])
        out[s] = {
            "symbol": s,
            "price": last,
            "prev_close": prev_close,
            "change_pct": (last / prev_close - 1) * 100 if prev_close else None,
            "open": float(today_bars["open"].iloc[0]),
            "high": float(today_bars["high"].max()),
            "low": float(today_bars["low"].min()),
            "volume": float(today_bars["volume"].sum()),
            "session": cur_day.isoformat(),
            "live": cur_day == today,
            "ts": d5.index[-1].isoformat(),
        }
    return out


def history(symbols: list[str], tf: str, start: dt.datetime, end: dt.datetime) -> dict[str, pd.DataFrame]:
    """Past bars for backtests: full-market (SIP) data from Alpaca, years back, regular session only,
    15/30/60-minute bars built from 5-minute bars exactly as live. Needs the Alpaca keys (data only)."""
    from . import alpaca_data
    if not alpaca_data.available():
        raise RuntimeError("history() needs ALPACA_API_KEY / ALPACA_SECRET_KEY in .env (used for data only)")
    base = "1Day" if tf == "1Day" else "1Min" if tf == "1Min" else "5Min"
    out = {}
    for i in range(0, len(symbols), 30):
        out.update(alpaca_data.bars([s.upper() for s in symbols[i:i + 30]], base, start, end))
    if base == "1Day":
        for d in out.values():
            if len(d):
                d.index = d.index.normalize()
        return out
    out = {s: _rth(d) for s, d in out.items()}
    return out if tf in ("1Min", "5Min") else {s: _resample(d, TF_MINUTES[tf]) for s, d in out.items()}


def last_price(symbol: str) -> float | None:
    """Latest trade price (1-minute bars, ~seconds old during the session)."""
    d = bars(symbol, "1Min", 1)
    if d is not None and len(d):
        return float(d["close"].iloc[-1])
    d = bars(symbol, "5Min", 2)
    return float(d["close"].iloc[-1]) if d is not None and len(d) else None


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
