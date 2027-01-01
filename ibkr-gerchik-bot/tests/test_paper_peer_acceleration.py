from dataclasses import replace
from datetime import date

from src.paper_desk.engine import Bar, STEP, closing
from src.paper_desk.peer_acceleration import CANDIDATE_MIN, LEADER_MIN, opening_baskets, raw_signals, scanner


AT = closing(date(2026, 11, 27)).replace(hour=10, minute=5)


def bars(closes=None, volume=30_000):
    start = AT - 7 * STEP
    closes = closes or [10000] * 7
    return [Bar(start + i * STEP, close - 1, close + 4, close - 4, close, volume)
            for i, close in enumerate(closes)]


def test_opening_liquidity_baskets_are_disjoint_and_future_tape_cannot_change_membership():
    universe = {f"S{i:03d}": bars(volume=30_000 + i * 500) for i in range(140)}
    leader, candidates = opening_baskets(universe, AT)
    assert len(leader) == 32 and len(candidates) == 96 and not (leader.keys() & candidates.keys())
    assert "S139" in leader and "S107" in candidates and "S011" not in candidates
    universe["S000"].append(Bar(AT, 10000, 11000, 9999, 10500, 10**9))
    assert opening_baskets(universe, AT)[1].keys() == candidates.keys()


def test_relative_cross_requires_fresh_leaders_and_candidates():
    benchmarks = {str(i): bars() for i in range(LEADER_MIN)}
    candidates = {str(i): bars() for i in range(CANDIDATE_MIN - 1)}
    candidates["NEW"] = bars([10000, 10000, 10000, 10000, 9985, 9980, 10045])
    signal, = raw_signals(benchmarks, candidates, AT)
    assert signal[:3] == ("NEW", 10046, 9975)
    assert raw_signals(benchmarks, {k: v for k, v in candidates.items() if k != "NEW"}, AT) is None
    benchmarks.pop("0")
    assert raw_signals(benchmarks, candidates, AT) is None


def test_delayed_entry_expires_on_intervening_stop_or_target():
    c = {str(i): bars() for i in range(CANDIDATE_MIN - 1)}
    c["NEW"] = bars([10000, 10000, 10000, 10000, 9985, 9980, 10045])
    b = Bar(AT, 10050, 10060, 10040, 10055, 20000)
    c["NEW"].append(b)
    scan = scanner({AT: [("NEW", 10046, 9975, 65.0, 301350000)]}, 1, "turnover")
    plan, = scan(c, AT + STEP, [], set())
    assert plan.target == 10224 and plan.risk <= 5000
    assert scan(c, AT + STEP, [-50000], set()) == []
    c["NEW"][-1] = replace(b, low=9975)
    assert scan(c, AT + STEP, [], set()) == []
    c["NEW"][-1] = replace(b, high=10224)
    assert scan(c, AT + STEP, [], set()) == []
