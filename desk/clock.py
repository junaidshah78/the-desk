"""New York market time and the desk's trading windows."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = dt.timezone.utc

OPEN = dt.time(9, 30)
CLOSE = dt.time(16, 0)

# NYSE full-day holidays (2026-2027). Early closes at 13:00 listed separately.
HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}
EARLY_CLOSE = {"2026-11-27", "2026-12-24", "2027-11-26"}


def now() -> dt.datetime:
    return dt.datetime.now(NY)


def hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def is_trading_day(d: dt.date | None = None) -> bool:
    d = d or now().date()
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def close_time(d: dt.date | None = None) -> dt.time:
    d = d or now().date()
    return dt.time(13, 0) if d.isoformat() in EARLY_CLOSE else CLOSE


def is_open(t: dt.datetime | None = None) -> bool:
    t = t or now()
    return is_trading_day(t.date()) and OPEN <= t.time() < close_time(t.date())


def minutes_since_open(t: dt.datetime | None = None) -> float:
    t = t or now()
    o = dt.datetime.combine(t.date(), OPEN, tzinfo=NY)
    return (t - o).total_seconds() / 60


def minutes_to_close(t: dt.datetime | None = None) -> float:
    t = t or now()
    c = dt.datetime.combine(t.date(), close_time(t.date()), tzinfo=NY)
    return (c - t).total_seconds() / 60


def shift_for_early_close(cut: dt.time, d: dt.date) -> dt.time:
    """On a 13:00 close, move a late cutoff up by three hours."""
    if d.isoformat() in EARLY_CLOSE and cut > dt.time(12, 30):
        full = dt.datetime.combine(d, cut) - dt.timedelta(hours=3)
        return full.time()
    return cut


def phase(cfg: dict, t: dt.datetime | None = None) -> str:
    """premarket | opening_range | prime | lunch | afternoon | no_new_entries | flatten | closed"""
    t = t or now()
    if not is_trading_day(t.date()):
        return "closed"
    s = cfg["session"]
    cur = t.time()
    d = t.date()
    if cur < hm(s["premarket_prep"]):
        return "closed"
    if cur < OPEN:
        return "premarket"
    if cur >= close_time(d):
        return "closed"
    if cur < hm(s["no_entries_before"]):
        return "opening_range"
    if cur >= shift_for_early_close(hm(s["flat_by"]), d):
        return "flatten"
    if cur >= shift_for_early_close(hm(s["no_entries_after"]), d):
        return "no_new_entries"
    if hm(s["lunch_start"]) <= cur < hm(s["lunch_end"]):
        return "lunch"
    if cur < hm(s["lunch_start"]):
        return "prime"
    return "afternoon"


def entries_allowed(cfg: dict, t: dt.datetime | None = None) -> bool:
    return phase(cfg, t) in ("prime", "lunch", "afternoon")


def today_str() -> str:
    return now().date().isoformat()
