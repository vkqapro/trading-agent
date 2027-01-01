from datetime import date
from dataclasses import replace
from src.paper_desk.engine import Bar, closing, STEP
from src.paper_desk.holdout import sessions
from src.paper_desk.compression import compressed, retest


def test_three_day_requires_sustained_contraction():
    dates = sessions(date(2026, 5, 1), date(2026, 7, 1))[-20:]
    rows = {d: Bar(closing(d), 10000, 10200, 9800, 10010, 5000000) for d in dates}
    for d in dates[-3:]:
        rows[d] = replace(rows[d], high=10100, low=9900)
    assert compressed(rows, dates)["narrow"]
    rows[dates[-3]] = replace(rows[dates[-3]], high=10500)
    assert not compressed(rows, dates)["narrow"]


def test_retest_requires_touch_after_valid_break_and_no_stop_breach():
    at = closing(date(2026, 7, 1)).replace(hour=10, minute=10)
    bars = [Bar(at - (8 - i) * STEP, 9990, 10000, 9980, 9995, 100000) for i in range(6)]
    bars += [
        Bar(at - 2 * STEP, 9990, 10050, 9970, 10030, 200000),
        Bar(at - STEP, 10010, 10060, 9999, 10040, 100000),
    ]
    rule = retest({"A": dict(high=10000, narrow=True)}, 0)
    (p,) = rule({"A": bars}, at, [], set())
    assert p.entry == 10041 and p.stop == 9998 and p.risk <= 5000
    for low in (10005, 9969):
        assert not rule({"A": bars[:-1] + [replace(bars[-1], low=low)]}, at, [], set())
