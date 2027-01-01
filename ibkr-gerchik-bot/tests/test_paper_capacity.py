from datetime import date

import pytest

from src.paper_desk.capacity import audit
from src.paper_desk.engine import closing


def month(fills_by_day):
    rows = []
    for n in range(1, 31):
        day = date(2026, 11, n)
        if closing(day):
            fills = fills_by_day(day)
            rows.append(dict(date=day.isoformat(), trades=fills, net=sum(t['pnl'] for t in fills), count=len(fills)))
    return rows


def fill(symbol="AAPL", target=10250):
    return dict(symbol=symbol, entry=10000, stop=9900, target=target, qty=40, exit=9900, pnl=-4200)


def test_sparse_complete_month_fails_even_if_fixed_fills_all_hit_targets():
    r = audit(month(lambda d: [fill()] if d.day == 2 else []))["2026-11"]
    assert r["net"] == -4200 and r["all_targets"] == 9800 and r["all_stops"] == -4280
    assert r["verdict"] == "INSUFFICIENT_FIXED_FILL_CAPACITY"
    assert r["common_target_probability_for_floor"] is None


def test_capacity_is_not_positive_expectancy_or_a_pass():
    r = audit(month(lambda _: [fill()]))["2026-11"]
    assert r["verdict"] == "CAPACITY_ONLY_NET_MISSED"
    assert r["fills"] == 20 and r["all_targets"] == 196000
    assert r["common_target_probability_for_floor"] == 0.6591


def test_partial_month_has_diagnostic_subtotal_but_no_gate_verdict():
    r = audit(month(lambda _: [fill()])[:-1])["2026-11"]
    assert r["net"] is None and r["all_targets"] > 100000 and r["verdict"] == "INCOMPLETE"
    assert r["common_target_probability_for_floor"] is None


def test_bad_reward_to_risk_and_reused_symbol_are_not_capacity_success():
    r = audit(month(lambda d: [fill(target=10200), fill()] if d.day == 2 else []))["2026-11"]
    assert r["verdict"] == "RISK_POLICY_MISMATCH"
    assert r["violations"] == {"gross_rr_below_2_5": 1, "repeated_symbol": 1}


def test_unknown_fee_basis_is_rejected():
    with pytest.raises(ValueError, match="engine fees"):
        audit(month(lambda _: [dict(fill(), pnl=-4000)]))
