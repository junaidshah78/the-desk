"""Free market data, no API key: Yahoo Finance (charts, live quotes, movers screeners, trending)
and Nasdaq (earnings calendar).

One shared HTTPS session (connection pool) keeps calls fast (~0.4 s instead of ~1.8 s with a fresh TLS
handshake every time). Yahoo's quote and screener endpoints want a "crumb" token; it is fetched
once and refreshed automatically when Yahoo rejects it.
"""

from __future__ import annotations

import datetime as dt
import threading
import time

import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36",
      "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"}
HOSTS = ("query1", "query2")

_session: requests.Session | None = None
_session_lock = threading.Lock()
_crumb_lock = threading.Lock()
_crumb: dict = {"value": None, "ts": 0.0, "cookies": None}
_cache: dict[tuple, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def session() -> requests.Session:
    """One pooled session for every thread: connections stay open, so each call skips the TLS handshake."""
    global _session
    with _session_lock:
        if _session is None:
            s = requests.Session()
            s.headers.update(UA)
            s.mount("https://", requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=24, max_retries=1))
            _session = s
        return _session


def _cached(key: tuple, ttl: float, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (now, val)
    return val


def get_json(path: str, params: dict | None = None, timeout: float = 12, host: int = 0) -> dict:
    """GET a Yahoo JSON endpoint, trying query1 then query2."""
    last = None
    for h in (HOSTS[host % 2], HOSTS[(host + 1) % 2]):
        try:
            r = session().get(f"https://{h}.finance.yahoo.com{path}", params=params, timeout=timeout)
            if r.status_code == 429:
                last = RuntimeError("Yahoo rate limit (429)")
                time.sleep(1.0)
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
    raise RuntimeError(f"Yahoo {path}: {last}")


def _get_crumb(force: bool = False) -> tuple[str | None, object]:
    with _crumb_lock:
        if not force and _crumb["value"] and time.time() - _crumb["ts"] < 6 * 3600:
            return _crumb["value"], _crumb["cookies"]
        s = requests.Session()
        s.headers.update(UA)
        try:
            s.get("https://fc.yahoo.com", timeout=10)            # sets the consent cookie (404 is normal)
        except Exception:
            pass
        try:
            r = s.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=10)
            c = r.text.strip() if r.status_code == 200 and "<" not in r.text else None
        except Exception:
            c = None
        _crumb.update(value=c, ts=time.time(), cookies=s.cookies)
        return c, s.cookies


def _get_with_crumb(path: str, params: dict) -> dict:
    for attempt in range(2):
        c, cookies = _get_crumb(force=attempt > 0)
        p = dict(params, **({"crumb": c} if c else {}))
        try:
            r = session().get(f"https://query1.finance.yahoo.com{path}", params=p, cookies=cookies, timeout=12)
            if r.status_code in (401, 403) and attempt == 0:
                continue
            r.raise_for_status()
            return r.json()
        except requests.HTTPError:
            if attempt:
                raise
    raise RuntimeError(f"Yahoo {path}: crumb rejected")


# ------------------------------------------------------------------ endpoints

def chart(symbol: str, rng: str, interval: str, prepost: bool = False) -> dict:
    """Raw v8 chart result: {"timestamp": [...], "indicators": {...}, "meta": {...}}."""
    sym = symbol.upper().replace(".", "-")
    j = get_json(f"/v8/finance/chart/{sym}", {"range": rng, "interval": interval,
                                               "includePrePost": "true" if prepost else "false"},
                 host=hash(sym) % 2)
    res = (j.get("chart") or {}).get("result")
    if not res:
        err = (j.get("chart") or {}).get("error")
        raise RuntimeError(f"no chart data for {symbol}: {err}")
    return res[0]


QUOTE_FIELDS = ("symbol", "quoteType", "longName", "shortName", "marketState", "regularMarketPrice",
                "regularMarketTime", "regularMarketChangePercent", "regularMarketVolume", "regularMarketPreviousClose",
                "averageDailyVolume3Month", "averageDailyVolume10Day", "earningsTimestamp", "earningsTimestampStart",
                "earningsTimestampEnd", "isEarningsDateEstimate", "fullExchangeName", "marketCap", "sharesOutstanding")


def quotes(symbols: list[str], ttl: float = 20) -> dict[str, dict]:
    """Live quote fields for many symbols in one call (batches of 50). Bid/ask are left out on purpose:
    Yahoo's free bid/ask are often stale or absurd (e.g. 151/160 on a 147 stock)."""
    syms = sorted({s.upper() for s in symbols if s})
    out: dict[str, dict] = {}
    for i in range(0, len(syms), 50):
        group = syms[i:i + 50]

        def fetch(g=group):
            j = _get_with_crumb("/v7/finance/quote", {"symbols": ",".join(g)})
            return {q["symbol"]: {k: q.get(k) for k in QUOTE_FIELDS}
                    for q in (j.get("quoteResponse") or {}).get("result", [])}
        try:
            out.update(_cached(("quotes", tuple(group)), ttl, fetch))
        except Exception:
            pass
    return out


def screener(scr_id: str, count: int = 50, ttl: float = 120) -> list[dict]:
    """Yahoo predefined screeners: day_gainers, day_losers, most_actives, small_cap_gainers, ..."""
    def fetch():
        j = _get_with_crumb("/v1/finance/screener/predefined/saved", {"scrIds": scr_id, "count": count})
        res = (j.get("finance") or {}).get("result") or [{}]
        return [{k: q.get(k) for k in QUOTE_FIELDS} for q in res[0].get("quotes", [])]
    return _cached(("screener", scr_id, count), ttl, fetch)


def trending(count: int = 25, ttl: float = 300) -> list[str]:
    def fetch():
        j = get_json("/v1/finance/trending/US", {"count": count})
        res = (j.get("finance") or {}).get("result") or [{}]
        return [q["symbol"] for q in res[0].get("quotes", []) if q.get("symbol") and "^" not in q["symbol"]
                and "=" not in q["symbol"] and "-" not in q["symbol"]]
    return _cached(("trending", count), ttl, fetch)


# ------------------------------------------------------------------ Nasdaq earnings calendar

def earnings_on(day: dt.date) -> dict[str, str]:
    """{symbol: "pre-market" | "after-hours" | "not-supplied"} for companies reporting on that date."""
    def fetch():
        r = session().get("https://api.nasdaq.com/api/calendar/earnings", params={"date": day.isoformat()},
                          headers={"Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}, timeout=20)
        r.raise_for_status()
        rows = ((r.json().get("data") or {}).get("rows")) or []
        return {x["symbol"].upper(): (x.get("time") or "time-not-supplied").replace("time-", "") for x in rows if x.get("symbol")}
    ttl = 6 * 3600 if day > dt.date.today() else 3600
    return _cached(("earnings", day.isoformat()), ttl, fetch)
