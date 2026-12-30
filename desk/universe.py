"""SCOUT's stock picker: finds today's in-play stocks on its own, on top of your fixed watchlist.

Sources: Yahoo Finance day gainers, day losers, most active, trending tickers, and breaking company news
(Benzinga via Alpaca, data only, when the keys are in .env).
Filters (so it never picks junk): price >= auto_min_price, a real common stock (Yahoo quoteType EQUITY,
no funds/ETFs/warrants/units/rights), average daily dollar volume >= min_dollar_volume, move not insane.
"""

from __future__ import annotations

import re
import time

from . import clock, config, store, yahoo

FUND_WORDS = re.compile(r"\b(ETF|ETN|Fund|Trust|ProShares|Direxion|iShares|SPDR|Invesco|Vanguard|Leveraged|Inverse|"
                        r"Ultra|UltraPro|2X|3X|-1X|Bull|Bear|Daily|Notes?|Warrants?|Units?|Rights?|Acquisition)\b", re.I)


def _stock_ok(q: dict) -> tuple[bool, str]:
    sym = q.get("symbol") or ""
    if not re.fullmatch(r"[A-Z]{1,5}", sym):
        return False, "odd ticker"
    if len(sym) == 5 and sym[-1] in "WURQ":
        return False, "warrant/unit/right"
    if q.get("quoteType") != "EQUITY":
        return False, "not a common stock"
    name = q.get("longName") or q.get("shortName") or ""
    if FUND_WORDS.search(name):
        return False, "fund/ETF"
    return True, name


def candidates(cfg: dict) -> dict[str, dict]:
    """Raw ideas: {symbol: {"why": [...], "news": bool, "chg": float, "quote": {...}}}."""
    out: dict[str, dict] = {}

    def add(q, why, is_news=False):
        sym = q.get("symbol")
        if not sym:
            return
        d = out.setdefault(sym, {"why": [], "news": False, "chg": None, "quote": q})
        d["why"].append(why)
        d["news"] = d["news"] or is_news
        if q.get("regularMarketChangePercent") is not None:
            d["chg"] = q["regularMarketChangePercent"]
    for scr, label in (("day_gainers", "top gainer"), ("day_losers", "top loser"), ("most_actives", "most active")):
        try:
            for q in yahoo.screener(scr, 50):
                chg = q.get("regularMarketChangePercent")
                add(q, f"{label} {chg:+.1f}%" if chg is not None and label != "most active" else "one of the most traded stocks today")
        except Exception:
            pass
    try:                                    # breaking company news (Benzinga via Alpaca, data only)
        from . import alpaca_data, news
        if alpaca_data.available():
            stories = alpaca_data.news(None, hours=cfg["scout"].get("news_hours", 3), limit=50)
            named: dict[str, str] = {}
            for n in stories:
                strong = set(news.tag(f"{n['headline']} {n['summary']}")) & {"earnings", "guidance", "analyst", "deal", "regulatory", "product"}
                if strong and 0 < len(n["symbols"]) <= 3:   # about a few specific companies, not a market wrap
                    for sym in n["symbols"]:
                        named.setdefault(sym, n["headline"][:90])
            for sym, q in yahoo.quotes([s for s in named if s not in out]).items():
                add(q, f"news: {named[sym]}", is_news=True)
    except Exception:
        pass
    try:
        trend = [s for s in yahoo.trending(25) if s not in out]
        for sym, q in yahoo.quotes(trend).items():
            add(q, "trending on Yahoo Finance (people are reading about it)", is_news=True)
    except Exception:
        pass
    return out


def pick(cfg: dict | None = None, post: bool = True) -> list[dict]:
    """Build today's auto-picked list and store it. Returns [{symbol, name, why, score}]."""
    cfg = cfg or config.load()
    sc = cfg["scout"]
    if not sc.get("auto_pick", True):
        return []
    core = set(cfg["watchlist"])
    raw = {s: v for s, v in candidates(cfg).items() if s not in core}
    picks = []
    for sym, v in raw.items():
        q = v["quote"]
        price = q.get("regularMarketPrice") or 0
        if price < sc.get("auto_min_price", 10):
            continue
        avg_vol = q.get("averageDailyVolume3Month") or q.get("averageDailyVolume10Day") or 0
        dollar_vol = avg_vol * price
        if dollar_vol < sc.get("min_dollar_volume", 50_000_000):
            continue
        chg = v["chg"]
        if chg is not None and (abs(chg) > sc.get("max_move_pct", 40) or abs(chg) < sc.get("min_move_pct", 3)) and not v["news"]:
            continue
        ok, name = _stock_ok(q)
        if not ok:
            continue
        score = (3 if v["news"] else 0) + min(abs(chg or 0), 20) / 4 + min(dollar_vol / 1e9, 3) + len(v["why"]) * 0.5
        picks.append({"symbol": sym, "name": name, "why": "; ".join(dict.fromkeys(v["why"]))[:200],
                      "score": round(score, 2), "price": round(price, 2), "change_pct": round(chg, 2) if chg is not None else None,
                      "avg_dollar_volume_m": round(dollar_vol / 1e6)})
    picks.sort(key=lambda p: -p["score"])
    # skip brand-new listings (IPOs): CHART needs real history for levels and the daily range
    min_days = cfg["chart"].get("min_history_days", 10)
    try:
        from . import data
        daily = data.bars_multi([p["symbol"] for p in picks[:30]], "1Day", 40)
        picks = [p for p in picks if len(daily.get(p["symbol"], [])) >= min_days]
    except Exception:
        pass
    picks = picks[:sc.get("max_auto_picks", 8)]
    prev = {p["symbol"] for p in (store.kv_get(f"auto_picks:{clock.today_str()}") or {}).get("picks", [])}
    store.kv_set(f"auto_picks:{clock.today_str()}", {"ts": time.time(), "picks": picks})
    if post:
        new = [p for p in picks if p["symbol"] not in prev]
        if new:
            store.post("SCOUT", "Picked on my own for today's list: " + "; ".join(
                f"{p['symbol']} ({p['why'].split(';')[0]})" for p in new), kind="flag",
                data={"picks": new})
    return picks


def todays_picks() -> list[dict]:
    return (store.kv_get(f"auto_picks:{clock.today_str()}") or {}).get("picks", [])


def active_symbols(cfg: dict) -> list[str]:
    """Fixed watchlist + today's auto picks, in that order, no duplicates."""
    syms = list(cfg["watchlist"])
    for p in todays_picks():
        if p["symbol"] not in syms:
            syms.append(p["symbol"])
    return syms
