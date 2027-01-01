from dataclasses import replace
from datetime import date

from src.paper_desk.engine import Bar, STEP, closing
from src.paper_desk.overnight_gap import gap_scan, prior_closes, previous_session


DAY = date(2026, 11, 30)
AT = closing(DAY).replace(hour=10, minute=5)


def tape():
    start = AT - 7 * STEP
    ordinary = [Bar(start + n * STEP, 9700, 9720, 9690, 9705, 20000) for n in range(6)]
    return [*ordinary, Bar(AT - STEP, 9705, 9740, 9700, 9730, 20000)]


def test_priors_use_only_the_previous_exchange_session_and_exact_final_bar():
    early = previous_session(DAY)
    assert early == date(2026, 11, 27)
    end = closing(early)
    b = Bar(end - STEP, 10000, 10005, 9999, 10000, 20000)
    assert prior_closes({"AAPL": [b], "AMD": [replace(b, at=b.at-STEP)]}, early) == {"AAPL": 10000}
    assert prior_closes({"AAPL": [b, b]}, early) == {}


def test_reclaim_requires_down_gap_prior_close_and_full_target_room():
    bars = tape()
    p, = gap_scan({"AAPL": 10000}, {"AAPL": bars}, AT, [], set())
    assert (p.entry, p.stop, p.target) == (9731, 9689, 9836)
    assert p.target <= 10000 and p.risk <= 5000
    for prior in ({}, {"AAPL": 9750}, {"AAPL": 9800}, {"AAPL": 11000}):
        assert gap_scan(prior, {"AAPL": bars}, AT, [], set()) == []
    assert gap_scan({"AAPL": 10000}, {"AAPL": bars}, AT, [-50000], set()) == []


def test_intervening_tape_can_invalidate_but_not_create_a_delayed_signal():
    bars = tape()
    prior = {"AAPL": 10000}
    next_bar = Bar(AT, 9730, 9750, 9720, 9732, 20000)
    assert gap_scan(prior, {"AAPL": [*bars, next_bar]}, AT+STEP, [], set(), delay=1)
    for bar in (replace(next_bar, low=9680), replace(next_bar, high=9840)):
        assert gap_scan(prior, {"AAPL": [*bars, bar]}, AT+STEP, [], set(), delay=1) == []
    assert gap_scan(prior, {"AAPL": bars[:-1]}, AT, [], set()) == []
