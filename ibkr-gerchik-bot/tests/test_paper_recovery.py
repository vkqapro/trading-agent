from datetime import date
from dataclasses import replace

import pytest

from src.paper_desk.engine import Bar, closing
from src.paper_desk.minutes import MINUTE
from src.paper_desk.recover import validate, merge, requests_for

DAY = date(2026, 12, 24)
START = closing(DAY).replace(hour=9, minute=30)


def session():
    return [Bar(START + i * MINUTE, 100, 102, 99, 101, 10) for i in range(210)]


def test_session_rejects_holes_duplicates_bad_prices_and_wrong_day():
    rows = session()
    assert len(validate(DAY, rows)) == 210
    for bad in (
        rows[:-1],
        rows[:1] + rows[:-1],
        [replace(rows[0], low=102)] + rows[1:],
        [replace(rows[0], volume=0)] + rows[1:],
        rows[::-1],
    ):
        with pytest.raises(ValueError):
            validate(DAY, bad)


def test_original_minutes_never_overwritten_by_gap_fill():
    rows = session()
    cached = {START: replace(rows[0], close=100)}
    filled, direct, stats = merge(cached, validate(DAY, rows))
    assert len(cached) == 1 and filled[START] == cached[START]
    assert direct[START] == rows[0] and stats["added"] == 209
    assert stats["price_conflicts"] == 1 and stats["overlap"] == 1


def test_dedup_and_restrict_requests():
    missing = {str(DAY): {"0": "AMD 10:20", "1": "AMD 10:21"}}
    assert requests_for(missing, DAY, ["AMD"]) == [(DAY, "AMD")]
    with pytest.raises(ValueError):
        requests_for(missing, DAY, ["C"])
    with pytest.raises(ValueError):
        requests_for(missing, date(2026, 12, 23), ["AMD"])
