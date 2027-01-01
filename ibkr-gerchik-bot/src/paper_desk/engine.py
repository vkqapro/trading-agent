"""Shared scanner and risk policy. All money, including share prices, is integer USD cents."""

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CAPITAL = 1_000_000
DAILY = CAPITAL * 5 // 100
PER_TRADE = CAPITAL // 200
FEES = 200
SLIP = 2
MAX_ATTEMPTS = 10
SLEEVE_DOLLARS = (5_000, 10_000)


@dataclass(frozen=True)
class Plan:
    symbol: str
    entry: int
    stop: int
    target: int
    qty: int

    @property
    def risk(self):
        return (self.entry - self.stop + SLIP) * self.qty + FEES


def budget(closed, reserved=0, *, capital=CAPITAL):
    return max(0, capital * 5 // 100 - sum(max(0, -pnl) for pnl in closed) - reserved)


def size(symbol, entry, stop, available, cash=CAPITAL, rr=2.5, *, capital=CAPITAL):
    """Plan a bracket. `rr` is planned reward per unit risk; 2.5 preserves the original target exactly."""
    if not 0 < stop < entry or rr < 1:
        return None
    gap = entry - stop
    qty = min((min(capital // 200, available) - FEES) // (gap + SLIP), (min(capital, cash) - FEES) // entry)
    if qty > 0:
        return Plan(symbol, entry, stop, entry + math.ceil(rr * gap), qty)
    return None


# NYSE equities. Unknown calendar years fail closed.
HOLIDAYS = {
    2026: {101, 119, 216, 403, 525, 619, 703, 907, 1126, 1225},
    2027: {101, 118, 215, 326, 531, 618, 705, 906, 1125, 1224},
}
EARLY = {date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)}
STEP = timedelta(minutes=5)
FLATTEN = timedelta(minutes=15)


def closing(day):
    if day.year not in HOLIDAYS or day.weekday() >= 5 or day.month * 100 + day.day in HOLIDAYS[day.year]:
        return None
    return datetime(day.year, day.month, day.day, 13 if day in EARLY else 16, tzinfo=ET)


def slot(now):
    if now.utcoffset() is None:
        raise ValueError("timezone required")
    now = now.astimezone(ET)
    return now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)


def entry_window(now):
    end = closing(now.date())
    return end and end.replace(hour=10, minute=5) <= now < end - timedelta(minutes=60)


@dataclass(frozen=True)
class Bar:
    at: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int


def contiguous(rows, at):
    start = at.replace(hour=9, minute=30)
    return (
        len(rows) >= 7
        and at == start + len(rows) * STEP
        and all(
            b.at == start + i * STEP
            and 0 < b.low <= min(b.open, b.close)
            and max(b.open, b.close) <= b.high
            and b.volume > 0
            for i, b in enumerate(rows)
        )
    )


def scan(series, now, closed, used, *, capital=CAPITAL):
    """Rank a fresh 30-minute opening-range breakout by relative volume."""
    at = slot(now)
    if not entry_window(at) or len(used) >= MAX_ATTEMPTS:
        return []
    picks = []
    for symbol, bars in series.items():
        if symbol in used or not contiguous(bars, at):
            continue
        last = bars[-1]
        ceiling = max(b.high for b in bars[:6])
        if not (bars[-2].close <= ceiling < last.close and last.close > last.open):
            continue
        volume = sum(b.volume for b in bars[-7:-1])
        relative = 6 * last.volume / volume
        if relative < 1.2 or last.close * last.volume < 100_000_000:
            continue
        entry = last.close + 1
        stop = min(b.low for b in bars[-3:]) - 1
        if not 0.002 <= (entry - stop) / entry <= 0.012:
            continue
        plan = size(symbol, entry, stop, budget(closed, capital=capital), capital + min(0, sum(closed)),
                    capital=capital)
        if plan:
            picks.append((-relative, symbol, plan))
    return [p for _, _, p in sorted(picks)]
