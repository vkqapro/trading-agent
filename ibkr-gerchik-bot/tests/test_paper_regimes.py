from datetime import date
from dataclasses import replace
import pytest
from src.paper_desk.engine import Bar, STEP, closing
from src.paper_desk.regimes import classify


def test_joint_confirmation_and_no_future_leakage():
    at = closing(date(2026, 1, 5)).replace(hour=10, minute=5)
    bars = [
        Bar(at - (7 - i) * STEP, 10000 + i * 10, 10012 + i * 10, 9998 + i * 10, 10010 + i * 10, 100)
        for i in range(7)
    ]
    basket = {str(i): bars for i in range(10)}
    sectors = {str(i): str(i % 5) for i in range(10)}
    indexes = {"SPY": bars, "QQQ": bars}
    state = classify(indexes, basket, sectors, at)
    assert state["allow"] and state["sectors_up"] == 5
    assert (
        classify({"SPY": bars + [Bar(at, 10070, 10070, 1, 1, 100)], "QQQ": bars}, basket, sectors, at)
        == state
    )
    flat = bars[:-1] + [replace(bars[-1], close=10000, low=9999)]
    assert not classify({"SPY": flat, "QQQ": bars}, basket, sectors, at)["allow"]
    assert not classify(indexes, {s: bars if int(s) < 5 else flat for s in basket}, sectors, at)["allow"]
    with pytest.raises(ValueError):
        classify({"SPY": bars[:-1], "QQQ": bars}, basket, sectors, at)
