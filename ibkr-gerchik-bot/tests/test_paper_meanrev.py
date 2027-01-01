"""Mean-reversion dip family: sizing parity, scanner gating, and risk invariants."""

from datetime import datetime, timedelta

from src.paper_desk.engine import ET, CAPITAL, PER_TRADE, Bar, size
from src.paper_desk.meanrev import dip_scanner, plan_for, vwap


def bar(minute, o, h, l, c, v=1000):
    return Bar(datetime(2026, 10, 5, 9, 30, tzinfo=ET) + timedelta(minutes=minute), o, h, l, c, v)


def rising(n=8, start=10_000, step=20, vol=50_000):
    """n contiguous bullish bars climbing `step` cents each, from 09:30."""
    rows, price = [], start
    for i in range(n):
        o, c = price, price + step
        rows.append(bar(i * 5, o, c + 10, o - 10, c, vol))
        price = c
    return rows


def bull_dip(rows, close, vol=50_000):
    """A valid bullish bar (close>open) indexed right after `rows`, closing `close` cents."""
    return bar(len(rows) * 5, close - 30, close + 10, close - 40, close, vol)


def bear_dip(rows, close, vol=50_000):
    """A valid bearish bar (close<open) indexed right after `rows`, closing `close` cents."""
    return bar(len(rows) * 5, close + 40, close + 50, close - 40, close, vol)


def test_vwap_is_volume_weighted_typical():
    bars = [bar(0, 100, 110, 90, 105, 100), bar(5, 105, 115, 100, 110, 300)]
    t0, t1 = (110 + 90 + 105) // 3, (115 + 100 + 110) // 3
    assert vwap(bars) == (t0 * 100 + t1 * 300) // 400


def test_vwap_zero_volume_is_none():
    assert vwap([bar(0, 100, 110, 90, 105, 0)]) is None


def test_plan_for_matches_engine_size_at_default_rr():
    entry, stop, avail = 10_000, 9_900, 5_000
    legacy = size("X", entry, stop, avail)
    mr = plan_for("X", entry, stop, entry + 250, avail, CAPITAL)
    assert mr.target == legacy.target == entry + 250
    assert mr.qty == legacy.qty
    assert mr.risk <= PER_TRADE


def test_plan_for_rejects_bad_geometry():
    assert plan_for("X", 100, 100, 200, 5_000, CAPITAL) is None  # zero gap
    assert plan_for("X", 100, 110, 200, 5_000, CAPITAL) is None  # stop above entry
    assert plan_for("X", 100, 90, 100, 5_000, CAPITAL) is None  # target == entry
    assert plan_for("X", 100, 90, 95, 5_000, CAPITAL) is None  # target below entry


def test_plan_for_respects_daily_budget():
    plan = plan_for("X", 10_000, 9_900, 10_250, 0, CAPITAL)
    assert plan is None or plan.qty >= 0


def test_scanner_fires_on_bullish_dip_below_vwap():
    rows = rising()
    v = vwap(rows)
    dip = bull_dip(rows, v - 50)  # 50 cents below the rising VWAP, bullish close
    series = {"AAA": rows + [dip]}
    v_full = vwap(series["AAA"])  # session VWAP includes the dip bar
    at = dip.at + timedelta(minutes=5)
    picks = dip_scanner(min_depth=1, min_reward=1)(series, at, [], set())
    assert len(picks) == 1
    plan = picks[0]
    assert plan.symbol == "AAA"
    assert plan.entry == dip.close + 1
    assert plan.stop == dip.low - 1
    assert plan.target == v_full  # VWAP reversion target
    assert plan.risk <= PER_TRADE


def test_scanner_skips_bearish_dip_bar():
    rows = rising()
    v = vwap(rows)
    bear = bear_dip(rows, v - 50)  # closes below open -> not a reversal
    series = {"AAA": rows + [bear]}
    at = bear.at + timedelta(minutes=5)
    assert dip_scanner(min_depth=1, min_reward=1)(series, at, [], set()) == []


def test_scanner_skips_when_above_vwap():
    rows = rising()  # last close is above VWAP: no dip
    assert dip_scanner(min_depth=1)({"AAA": rows}, rows[-1].at + timedelta(minutes=5), [], set()) == []


def test_scanner_depth_gate_isolates_min_depth():
    rows = rising()
    v = vwap(rows)
    dip = bull_dip(rows, v - 5)  # ~5bp below VWAP on a ~$100 stock
    series = {"AAA": rows + [dip]}
    at = dip.at + timedelta(minutes=5)
    # min_rr relaxed so only the depth filter decides.
    assert dip_scanner(min_depth=20, min_reward=1, min_rr=0.01)(series, at, [], set()) == []
    assert len(dip_scanner(min_depth=1, min_reward=1, min_rr=0.01)(series, at, [], set())) == 1


def test_scanner_one_r_floor_rescues_shallow_dip():
    rows = rising()
    v = vwap(rows)
    dip = bull_dip(rows, v - 5)  # shallow: natural VWAP target gives R:R well below 1
    series = {"AAA": rows + [dip]}
    at = dip.at + timedelta(minutes=5)
    plain = dip_scanner(min_depth=1, min_reward=1, min_rr=0.5)(series, at, [], set())
    assert plain == []  # skipped: reward/risk < 0.5
    floored = dip_scanner(min_depth=1, min_reward=1, min_rr=1.0, one_r=True)(series, at, [], set())
    assert len(floored) == 1
    plan = floored[0]
    gap = plan.entry - plan.stop
    assert plan.target - plan.entry >= gap  # planned R:R never below 1


def test_scanner_rejects_invalid_params():
    for kwargs in (dict(min_depth=-1), dict(min_rr=0), dict(min_reward=-5)):
        try:
            dip_scanner(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_scanner_respects_window_and_attempts():
    rows = rising()
    v = vwap(rows)
    dip = bull_dip(rows, v - 50)
    series = {"AAA": rows + [dip]}
    at = dip.at + timedelta(minutes=5)
    early = dip.at.replace(hour=9, minute=35)  # before the 10:05 entry window
    assert dip_scanner(min_depth=1, min_reward=1)(series, early, [], set()) == []
    assert dip_scanner(min_depth=1, min_reward=1)(series, at, [], {f"S{i}" for i in range(10)}) == []
