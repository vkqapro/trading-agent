"""Small dependency-free XNYS session calendar for research data eligibility."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# Explicit NYSE full-day closures announced after the regular annual calendar.
# This is intentionally date-specific: a national day of mourning is not a
# general exchange-holiday rule. The January 9, 2025 closure was announced by
# NYSE/ICE for all NYSE Group equity and options markets.
UNSCHEDULED_FULL_DAY_CLOSURES: dict[int, set[date]] = {
    2025: {date(2025, 1, 9)},
}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    value = date(year, month, 1)
    value += timedelta(days=(weekday - value.weekday()) % 7 + 7 * (n - 1))
    return value


def _last_weekday(year: int, month: int, weekday: int) -> date:
    value = date(year + (month == 12), 1 if month == 12 else month + 1, 1) - timedelta(days=1)
    return value - timedelta(days=(value.weekday() - weekday) % 7)


def _observed(value: date) -> date:
    if value.weekday() == 5: return value - timedelta(days=1)
    if value.weekday() == 6: return value + timedelta(days=1)
    return value


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4; f = (b + 8) // 25; g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30; i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7; m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31; day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def holidays(year: int) -> set[date]:
    values = {
        _observed(date(year, 1, 1)), _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3), _easter(year) - timedelta(days=2),
        _last_weekday(year, 5, 0), _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4),
        _observed(date(year, 12, 25)),
    }
    if year >= 2022: values.add(_observed(date(year, 6, 19)))
    return values


def unscheduled_closures(year: int) -> set[date]:
    """Return explicit, exchange-specific full-day closures for *year*."""

    return set(UNSCHEDULED_FULL_DAY_CLOSURES.get(year, set()))


def is_session(value: date) -> bool:
    return value.weekday() < 5 and value not in holidays(value.year) and value not in unscheduled_closures(value.year)


def previous_session(value: date, *, include: bool = False) -> date:
    current = value if include else value - timedelta(days=1)
    while not is_session(current): current -= timedelta(days=1)
    return current


def is_early_close(value: date) -> bool:
    thanksgiving = _nth_weekday(value.year, 11, 3, 4)
    return value == thanksgiving + timedelta(days=1) or (
        value.month == 12 and value.day == 24 and is_session(value)
    ) or (value.month == 7 and value.day == 3 and is_session(value))


def session_close(value: date) -> datetime:
    return datetime.combine(value, time(13 if is_early_close(value) else 16, 0), NY)


def last_completed_session(now: datetime, *, buffer_minutes: int = 90) -> date:
    local = now.astimezone(NY) if now.tzinfo else now.replace(tzinfo=NY)
    today = local.date()
    if is_session(today) and local >= session_close(today) + timedelta(minutes=max(0, buffer_minutes)):
        return today
    return previous_session(today)


def completed_intraday_end(now: datetime, minutes: int, *, buffer_minutes: int = 2) -> datetime:
    local = now.astimezone(NY) if now.tzinfo else now.replace(tzinfo=NY)
    eligible = local - timedelta(minutes=max(0, buffer_minutes))
    if not is_session(eligible.date()) or eligible < datetime.combine(eligible.date(), time(9, 30), NY):
        day = previous_session(eligible.date())
        return session_close(day)
    close = session_close(eligible.date())
    eligible = min(eligible, close)
    opened = datetime.combine(eligible.date(), time(9, 30), NY)
    elapsed = max(0, int((eligible - opened).total_seconds() // 60))
    return opened + timedelta(minutes=(elapsed // minutes) * minutes)
