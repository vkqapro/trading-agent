from datetime import date
import pytest
from src.paper_desk.engine import Bar, closing
from src.paper_desk.holdout import aggregate, regime, sessions
from src.paper_desk.minutes import MINUTE


def test_grid_and_calendar():
    assert date(2026, 4, 3) not in sessions() and date(2026, 5, 25) not in sessions()
    start = closing(sessions()[0]).replace(hour=9, minute=30)
    rows = [Bar(start + i * MINUTE, 100, 110 + i, 90, 101 + i, 10) for i in range(10)]
    assert aggregate(rows)[0] == Bar(start, 100, 114, 90, 105, 50)
    assert len(aggregate(rows[:-1])) == 1
    assert not aggregate(rows[1:])
    with pytest.raises(ValueError):
        aggregate(rows[:1] + rows)


def test_regime_cannot_see_future():
    at = closing(sessions()[0])

    def series(n):
        return {
            i: [Bar(at, 100, 110, 90, 101 if i < n else 99, 10)] * 7 + [Bar(at, 101, 102, 90, 91, 1)]
            for i in range(10)
        }

    assert regime(series(6)) == "up"
    assert regime(series(5)) == "mixed"
    assert regime(series(4)) == "down"


def test_month_chunks_are_ordered_and_empty_month_blocks():
    from src.paper_desk.holdout import month_chunks

    class Reader:
        def sleep(self, duration):
            assert duration > 0

        def reqHistoricalData(self, contract, **kwargs):
            assert kwargs["durationStr"] == "1 M" and kwargs["useRTH"]
            month = kwargs["endDateTime"].month
            from types import SimpleNamespace
            from datetime import timedelta

            end = kwargs["endDateTime"]
            return [SimpleNamespace(date=end - timedelta(days=n)) for n in (35, 1)] if month != 5 else []

    assert [b.date.month for b in month_chunks(Reader(), "XOM", date(2026, 1, 1), 3)] == [1, 2, 3]
    with pytest.raises(ValueError, match="Empty"):
        month_chunks(Reader(), "XOM", date(2026, 4, 1), 1)
