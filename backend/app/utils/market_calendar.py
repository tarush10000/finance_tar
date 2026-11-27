"""Indian market (NSE/BSE) trading calendar and IST helpers."""

from datetime import date, datetime, time, timedelta
from typing import List, Set
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# NSE/BSE public holidays (YYYY-MM-DD). Extend annually from official NSE circular.
NSE_HOLIDAYS: Set[str] = {
    # 2025
    "2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10", "2025-04-14",
    "2025-04-18", "2025-05-01", "2025-08-15", "2025-08-27", "2025-10-02",
    "2025-10-21", "2025-10-22", "2025-11-05", "2025-12-25",
    # 2026
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03",
    "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14",
    "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25",
}

MARKET_OPEN_TIME = time(9, 15)
MARKET_CLOSE_TIME = time(15, 30)


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def is_trading_day(d: date, extra_holidays: Set[str] | None = None) -> bool:
    """Return True if date is a weekday and not an NSE holiday."""
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    holidays = NSE_HOLIDAYS | (extra_holidays or set())
    return d.isoformat() not in holidays


def is_market_open(dt: datetime | None = None) -> bool:
    """Return True if NSE regular market session is currently open."""
    current = dt.astimezone(IST) if dt else now_ist()
    if not is_trading_day(current.date()):
        return False
    t = current.time()
    return MARKET_OPEN_TIME <= t <= MARKET_CLOSE_TIME


def latest_trading_day(ref_date: date | None = None) -> date:
    """Return the most recent trading day on or before ref_date."""
    d = ref_date or today_ist()
    # If today is a trading day but before market close, latest completed close is previous trading day
    for _ in range(15):
        if is_trading_day(d):
            return d
        d -= timedelta(days=1)
    return d


def expected_trading_days(start_date: date, end_date: date) -> List[str]:
    """Return all expected NSE trading dates (YYYY-MM-DD) in [start_date, end_date]."""
    days: List[str] = []
    cur = start_date
    while cur <= end_date:
        if is_trading_day(cur):
            days.append(cur.isoformat())
        cur += timedelta(days=1)
    return days
