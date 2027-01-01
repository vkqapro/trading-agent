from datetime import date
from dataclasses import replace
from src.paper_desk.engine import Bar, STEP, closing
from src.paper_desk.holdout import sessions
from src.paper_desk.levels import setup, scanner

DAYS = sessions(date(2026, 9, 1), date(2026, 10, 2))[-21:]
DAY = DAYS[-1]
AT = closing(DAY).replace(hour=10, minute=5)


def history():
    rows = {d: Bar(closing(d), 10000, 10200, 9800, 10000, 5000000) for d in DAYS}
    rows[DAYS[-2]] = Bar(closing(DAYS[-2]), 10000, 10150, 9990, 10100, 5000000)
    return rows


def test_levels_ignore_current_day_and_block_gaps():
    rows = history()
    a = setup(rows, DAYS[:-1])
    assert a["high"] == 10200 and a["low"] == 9800 and a["narrow"]
    rows[DAY] = replace(rows[DAY], high=50000, low=1)
    assert setup(rows, DAYS[:-1]) == a
    del rows[DAYS[-4]]
    assert setup(rows, DAYS[:-1]) is None


def test_confirmed_levels_and_delay():
    plan = setup(history(), DAYS[:-1])
    for kind, price, low in [("reclaim", 9810, 9770), ("breakout", 10220, 10170)]:
        rows = [
            Bar(
                AT - (7 - i) * STEP, price - 25, price, low, 9805 if kind == "reclaim" else 10190, 100000
            )
            for i in range(6)
        ]
        rows.append(Bar(AT - STEP, price - 10, price + 1, low, price, 200000))
        rule = scanner({"AMD": plan}, kind, 0)
        (p,) = rule({"AMD": rows}, AT, [], set())
        assert p.stop == low - 1 and p.risk <= 5000
        assert not rule({"AMD": rows}, AT, [], {"AMD"})
        assert not scanner({"AMD": plan}, kind, 1)({"AMD": rows}, AT, [], set())
        assert scanner({"AMD": plan}, kind, 1)(
            {"AMD": rows + [replace(rows[-1], at=AT)]}, AT + STEP, [], set()
        ) == [p]
