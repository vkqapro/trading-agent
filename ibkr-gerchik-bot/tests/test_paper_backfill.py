from datetime import date
from dataclasses import replace
from src.paper_desk.engine import Bar, STEP, closing
from src.paper_desk.backfill import complete, combine


def test_whole_session_only_no_partial_splicing():
    day = date(2026, 7, 1)
    start = closing(day).replace(hour=9, minute=30)
    bars = [Bar(start + i * STEP, 2000, 2020, 1990, 2010, 500) for i in range(78)]
    assert complete(day, bars)
    assert not complete(day, bars[:-1])
    assert not complete(day, [replace(bars[0], volume=0)] + bars[1:])
    assert combine(day, bars, bars[:-1]) == (bars, "cache")
    assert combine(day, bars[:-1], bars) == (bars, "ibkr")
    assert combine(day, bars[:-1], bars[1:]) == (None, "missing")
    assert not complete(date(2026, 7, 3), bars)
