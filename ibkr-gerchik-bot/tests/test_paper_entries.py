from datetime import datetime
from dataclasses import replace

from src.paper_desk.engine import Bar, ET, STEP
from src.paper_desk.entries import sweep, pullback, vwap

START = datetime(2026, 12, 24, 9, 30, tzinfo=ET)
AT = START + 9 * STEP


def basket(last):
    rows = [Bar(START + i * STEP, 10000, 10020, 9980, 10010, 100000) for i in range(6)]
    rows.extend([Bar(START + i * STEP, 10010, 10060, 10005, 10045, 100000) for i in (6, 7)])
    return {
        str(i): rows + [last if not i else replace(last, low=10030, open=10040, close=10040)]
        for i in range(8)
    }


def test_sweep_needs_recovery_and_respects_budget():
    b = Bar(AT - STEP, 9990, 10070, 9960, 10050, 200000)
    data = basket(b)
    (plan,) = sweep(data, AT, [], set())
    assert plan.symbol == "0" and plan.stop == 9959 and plan.risk <= 5000
    assert 2 * (plan.target - plan.entry) >= 5 * (plan.entry - plan.stop)
    assert not sweep(data, AT, [-50000], set())
    assert not sweep(data, AT, [], {"0"})
    assert not sweep(basket(replace(b, low=9980)), AT, [], set())
    assert not sweep(basket(replace(b, close=9970)), AT, [], set())
    assert not sweep(data, AT - STEP, [], set())


def test_pullback_needs_rising_basket_and_fresh_touch():
    b = Bar(AT - STEP, 10005, 10080, 9995, 10065, 200000)
    data = basket(b)
    (plan,) = pullback(data, AT, [], set())
    assert plan.entry == 10066 and plan.stop == 9994
    assert not pullback(basket(replace(b, low=10030, open=10040)), AT, [], set())
    assert not pullback({"0": data["0"]}, AT, [], set())
    for i in range(1, 6):
        data[str(i)][-1] = replace(b, close=9999)
    assert not pullback(data, AT, [], set())


def test_volume_weighting():
    assert vwap([Bar(START, 100, 130, 90, 110, 1), Bar(START + STEP, 150, 150, 150, 150, 3)]) == 140
