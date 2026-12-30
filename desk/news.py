"""NEWS: why is it moving? Free sources:
- headlines: Benzinga via Alpaca (data only, if the keys are in .env) + Yahoo Finance RSS + Google News RSS,
  merged and de-duplicated
- earnings dates: Nasdaq earnings calendar + Yahoo's earnings timestamp (real dates, not headline guessing)
plus catalyst tagging, a strict "share offering" check and a simple headline-sentiment read."""

from __future__ import annotations

import datetime as dt
import email.utils
import re
import xml.etree.ElementTree as ET

from . import clock, yahoo

CATALYSTS = {
    "earnings": r"\bearnings\b|\bEPS\b|quarterly results|\bQ[1-4]\b.*(results|revenue)|beats? estimates|misses? estimates|reports? (first|second|third|fourth)",
    "guidance": r"guidance|outlook|forecast|raises? (full-year|fy)|cuts? (full-year|fy)",
    "analyst": r"upgrade|downgrade|price target|initiates? coverage|reiterate|overweight|underweight|outperform|underperform",
    "deal": r"merger|acquisition|acquire|buyout|takeover|to buy|deal with|partnership|agreement|contract|stake",
    "regulatory": r"\bFDA\b|approval|approved|clearance|\bSEC\b|antitrust|probe|investigation|lawsuit|sued|ruling|export (ban|licen)|tariff",
    "product": r"launch|unveil|announce[sd]? new|release[sd]?|chip|model|product",
    "macro": r"\bFed\b|FOMC|CPI|inflation|jobs report|payrolls|rate (cut|hike)|treasury yields",
    "insider": r"insider|buyback|repurchase|dividend",
    "halt": r"\bhalt(ed)?\b|trading suspend",
}
POS = r"beat|beats|surge|soar|jump|rall(y|ies)|record|upgrade|raise[sd]?|strong|approv|win[s]?\b|wins|tops|bullish|outperform|buyback|higher|gain"
NEG = r"miss|misses|plunge|tumble|slump|fall[s]?\b|drop[s]?\b|downgrade|cut[s]?\b|weak|probe|lawsuit|recall|bearish|underperform|dilut|halt|lower|loss|warn"

# A company selling NEW shares (dilution). Not: insiders selling their own stock, a debt deal,
# or the company investing in somebody else's IPO.
_OFFER = re.compile(
    r"(public|secondary|follow-on|registered direct|underwritten|at-the-market|\bATM\b|stock|share|equity|common stock)\s+offering"
    r"|offering of [\d,.$\s]*(million|billion)?\s*(shares|common|ordinary|ADSs?)"
    r"|(prices?|pricing of|launch(es)?|proposed|upsized)\s+(its\s+|an?\s+)?(upsized\s+|proposed\s+)?(public\s+)?offering"
    r"|\bdilut", re.I)
_NOT_OFFER = re.compile(r"insider|director|officer|\bCEO\b|\bCFO\b|executive|executes|\bsells? \$?[\d.,]+\s*(million|[mk])?\s*(of|in)? ?(stock|shares)"
                        r"|invest(s|ing|ment)? .{0,40}\bIPO\b|\bIPO\b|initial public offering", re.I)
_DEBT = re.compile(r"\bnotes?\b|debt|bonds?|debentures|credit facility", re.I)
_SHARES = re.compile(r"common stock|\bshares\b|equity|\bADSs?\b", re.I)


def is_offering(text: str) -> bool:
    if not _OFFER.search(text):
        return False
    if _NOT_OFFER.search(text):
        return False
    if _DEBT.search(text) and not _SHARES.search(text):
        return False
    return True


def tag(text: str) -> list[str]:
    tags = [k for k, rx in CATALYSTS.items() if re.search(rx, text, re.I)]
    if is_offering(text):
        tags.append("offering")
    return tags


def sentiment(text: str) -> int:
    p = len(re.findall(POS, text, re.I))
    n = len(re.findall(NEG, text, re.I))
    return (p > n) - (n > p)


# ------------------------------------------------------------------ headline sources

def _rss(url: str, params: dict, source: str, symbol: str, hours: int) -> list[dict]:
    r = yahoo.session().get(url, params=params, timeout=12)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        try:
            t = email.utils.parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        if t < cutoff or not title:
            continue
        src = source
        s_el = it.find("source")
        if s_el is not None and s_el.text:
            src = s_el.text.strip()
            title = re.sub(rf"\s+-\s+{re.escape(src)}$", "", title)       # Google appends " - Publisher"
        desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
        out.append({"headline": title, "summary": re.sub(r"\s+", " ", desc).strip()[:400], "source": src,
                    "url": it.findtext("link"), "time": t.astimezone(clock.NY).isoformat(), "symbols": [symbol]})
    return out


ALIASES = {"GOOGL": ["Google", "Alphabet"], "GOOG": ["Google", "Alphabet"], "META": ["Meta", "Facebook"],
           "BRK-B": ["Berkshire"], "XYZ": ["Block"], "IBM": ["IBM"], "AMZN": ["Amazon"], "MSFT": ["Microsoft"]}


def _names(symbol: str) -> list[str]:
    """Words a headline about this company would contain: the ticker, the short company name, aliases."""
    out = [symbol] + ALIASES.get(symbol, [])
    name = _company(symbol)
    if name:
        out.append(name)
        first = name.split()[0]
        if len(first) >= 3:
            out.append(first)
    return list(dict.fromkeys(out))


def _relevant(n: dict, names: list[str], symbol: str) -> bool:
    txt = f"{n['headline']} {n['summary'][:200]}"
    if re.search(r"\b" + re.escape(symbol) + r"\b", txt):          # the ticker, exact case
        return True
    return any(re.search(r"\b" + re.escape(w) + r"\b", txt, re.I) for w in names if w != symbol)


def _company(symbol: str) -> str | None:
    q = yahoo.quotes([symbol]).get(symbol) or {}
    name = q.get("shortName") or q.get("longName")
    if not name:
        return None
    name = re.sub(r"[,.]|\b(Inc|Incorporated|Corporation|Corp|Co|Company|Ltd|Limited|plc|PLC|Holdings?|Group|N\.?V|S\.?A|"
                  r"Class [A-C]|Common Stock|The)\b", " ", name)
    return re.sub(r"\s+", " ", name).strip() or None


def _yahoo_news(symbol: str, hours: int) -> list[dict]:
    return _rss("https://feeds.finance.yahoo.com/rss/2.0/headline", {"s": symbol, "region": "US", "lang": "en-US"},
                "Yahoo", symbol, hours)


def _google_news(symbol: str, hours: int) -> list[dict]:
    name = _company(symbol)
    q = f'("{name}" OR {symbol}) stock' if name else f"{symbol} stock"
    when = "1d" if hours <= 24 else "7d"
    return _rss("https://news.google.com/rss/search", {"q": f"{q} when:{when}", "hl": "en-US", "gl": "US", "ceid": "US:en"},
                "Google News", symbol, hours)


def _benzinga_news(symbol: str, hours: int) -> list[dict]:
    from . import alpaca_data
    if not alpaca_data.available():
        return []
    return [dict(n, tagged=True) for n in alpaca_data.news([symbol], hours=hours, limit=30)]


def fetch(symbol: str, hours: int = 24, limit: int = 25) -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor
    symbol = symbol.upper()
    items: list[dict] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(fn, symbol, hours) for fn in (_benzinga_news, _yahoo_news, _google_news)]
        for f in futs:
            try:
                items += f.result(timeout=20)
            except Exception:
                pass
    names = _names(symbol)
    seen, uniq = set(), []
    for n in sorted(items, key=lambda n: n["time"], reverse=True):
        if not (n.get("tagged") and symbol in n.get("symbols", [])) and not _relevant(n, names, symbol):
            continue
        key = re.sub(r"[^a-z0-9]", "", n["headline"].lower())[:60]
        if key in seen:
            continue
        seen.add(key)
        txt = f"{n['headline']} {n['summary']}"
        n["tags"] = tag(txt)
        n["sentiment"] = sentiment(txt)
        uniq.append(n)
    return uniq[:limit]


# ------------------------------------------------------------------ earnings dates

def _next_trading_day(d: dt.date) -> dt.date:
    d += dt.timedelta(days=1)
    while not clock.is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def _prev_trading_day(d: dt.date) -> dt.date:
    d -= dt.timedelta(days=1)
    while not clock.is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d


def earnings(symbol: str) -> dict:
    """{"upcoming": bool, "reported": bool, "when": "today after-hours" | ..., "source": ...}.
    upcoming = reports later today or next trading day (a gap can jump any stop) -> SKEPTIC blocks.
    reported = reported last night or this morning (the move is the news; allowed, but noted)."""
    symbol = symbol.upper()
    today = clock.now().date()
    nxt, prv = _next_trading_day(today), _prev_trading_day(today)
    out = {"upcoming": False, "reported": False, "when": None, "source": None}
    try:
        t_today = yahoo.earnings_on(today).get(symbol)
        t_next = yahoo.earnings_on(nxt).get(symbol)
        t_prev = yahoo.earnings_on(prv).get(symbol)
        if t_today == "pre-market":
            out.update(reported=True, when="this morning (pre-market)", source="Nasdaq calendar")
        elif t_today:
            out.update(upcoming=True, when=f"today {t_today}", source="Nasdaq calendar")
        if t_next:
            out.update(upcoming=True, when=f"{nxt:%a %b %d} {t_next}", source="Nasdaq calendar")
        if t_prev == "after-hours" and not out["reported"]:
            out.update(reported=True, when=out["when"] or "last night (after-hours)", source="Nasdaq calendar")
    except Exception:
        pass
    if not out["upcoming"]:
        q = yahoo.quotes([symbol]).get(symbol) or {}
        ts = q.get("earningsTimestamp")
        if ts:
            d = dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone(clock.NY)
            if today <= d.date() <= nxt and not (d.date() == today and d.hour < 9):
                out.update(upcoming=True, when=f"{d:%a %b %d %H:%M} ET" + (" (estimate)" if q.get("isEarningsDateEstimate") else ""),
                           source="Yahoo")
    return out


def prepare(items: list[dict]) -> list[dict]:
    """Tag and score raw headlines (newest first). The backtester uses this for historical headlines."""
    for n in items:
        txt = f"{n['headline']} {n['summary']}"
        n["tags"] = tag(txt)
        n["sentiment"] = sentiment(txt)
    return sorted(items, key=lambda n: n["time"], reverse=True)


def brief(symbol: str, hours: int = 24, items: list[dict] | None = None) -> dict:
    """The NEWS bot's answer: the reason (or 'No clear reason'), catalysts, tone, and risk events.
    items: already-tagged headlines (backtests pass the headlines as they were at that moment)."""
    symbol = symbol.upper()
    items = fetch(symbol, hours) if items is None else items
    tags: dict[str, int] = {}
    for n in items:
        for t in n["tags"]:
            tags[t] = tags.get(t, 0) + 1
    tone = sum(n["sentiment"] for n in items[:10])
    strong = [n for n in items if set(n["tags"]) & {"earnings", "guidance", "analyst", "deal", "regulatory", "offering", "halt"}]
    er = earnings(symbol)
    if strong:
        top = strong[0]
        reason = f"{top['headline']} ({top['source']}, {top['time'][11:16]} ET)"
        catalyst = True
    elif items:
        top = items[0]
        reason = f"No clear catalyst. Latest: {top['headline']}"
        catalyst = False
    else:
        top = None
        reason = "No clear reason"
        catalyst = False
    if er["reported"]:
        catalyst = True
        reason = f"Reported earnings {er['when']}. " + reason
    offering_items = [n for n in items[:12] if "offering" in n["tags"]]
    return {
        "symbol": symbol, "catalyst": catalyst, "reason": reason, "tags": tags,
        "tone": "positive" if tone > 1 else "negative" if tone < -1 else "mixed", "tone_score": tone,
        "earnings_upcoming": er["upcoming"], "earnings_reported": er["reported"], "earnings_when": er["when"],
        "earnings_source": er["source"],
        "offering": bool(offering_items), "offering_headline": offering_items[0]["headline"] if offering_items else None,
        "count": len(items), "top_url": top["url"] if top else None,
        "headlines": items[:8],
    }
