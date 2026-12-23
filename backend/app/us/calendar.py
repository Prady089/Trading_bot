"""New York Stock Exchange days and hours. Rules, not a downloaded list, so it does not go out of date."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    return d + timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))


def _good_friday(y: int) -> date:
    a, b, c = y % 19, y // 100, y % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    n = h + k - 7 * m + 114
    return date(y, n // 31, n % 31 + 1) - timedelta(days=2)


def _observed(d: date) -> date:
    return d + timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))


def holidays(y: int) -> set[date]:
    last_may = date(y, 5, 31)
    out = {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _good_friday(y), last_may - timedelta(days=last_may.weekday()),
           _nth(y, 9, 0, 1), _nth(y, 11, 3, 4),
           *(_observed(date(y, m, d)) for m, d in ((6, 19), (7, 4), (12, 25)))}
    new_year = date(y, 1, 1)
    if new_year.weekday() != 5:          # a Saturday New Year's Day is not moved to the Friday before
        out.add(_observed(new_year))
    return out


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def close_time(d: date) -> time:
    """4:00 PM, or 1:00 PM the day after Thanksgiving, on Christmas Eve and on July 3."""
    early = {_nth(d.year, 11, 3, 4) + timedelta(days=1), date(d.year, 12, 24), date(d.year, 7, 3)}
    return time(13, 0) if d in early else time(16, 0)


def is_open(now: datetime) -> bool:
    n = now.astimezone(ET)
    return is_trading_day(n.date()) and OPEN <= n.time() < close_time(n.date())


def next_open(now: datetime) -> datetime:
    n = now.astimezone(ET)
    d = n.date() if n.time() < OPEN else n.date() + timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return datetime.combine(d, OPEN, ET)
