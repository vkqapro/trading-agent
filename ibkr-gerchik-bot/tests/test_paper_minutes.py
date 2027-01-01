from datetime import datetime, timedelta

from src.paper_desk.engine import Bar, ET, Plan, STEP
from src.paper_desk.minutes import simulate, paired

AT = datetime(2026, 12, 24, 10, 5, tzinfo=ET)
M = timedelta(minutes=1)
PLAN = Plan("AMD", 10000, 9900, 10250, 10)


def bar(i, low=9990, high=10020, opening=10000):
    t = AT + i * M
    return Bar(t, opening, high, low, opening, 1000)


def run(rows, lag=2):
    def pick(data, now, closed, used):
        assert all(b.at + STEP <= now for b in data["AMD"])
        return [PLAN] if now == AT else []

    return simulate({"AMD": [bar(-5), bar(0)]}, {"AMD": {b.at: b for b in rows}}, AT.date(), lag, pick)


def test_no_credit_before_activation_and_stop_first():
    rows = [bar(0, high=10400), bar(1, high=10400), bar(2, low=9800, high=10400)]
    assert run(rows, 0)["trades"][0]["reason"] == "TARGET"
    trade = run(rows)["trades"][0]
    assert trade["reason"] == "STOP" and trade["start"] == "10:07" and trade["pnl"] < 0


def test_delayed_trade_through_and_ambiguous_target():
    result = run([bar(2, 10010, 10060, 10025), bar(3, 9980, 10300, 10025), bar(4, high=10300)])
    trade = result["trades"][0]
    assert (trade["start"], trade["end"]) == ("10:08", "10:09")
    assert result["passed"] is True


def test_expiration_is_not_a_win():
    result = run([bar(i, 10000, 10050, 10020) for i in range(2, 7)] + [bar(7, high=10400)])
    assert not result["count"] and result["attempts"] == 1 and result["passed"] is None
    assert result["net"] == 0


def test_missing_minute_excludes_same_date_for_all():
    good = run([bar(2, high=10300)])
    bad = run([bar(2), bar(4, high=10300)])
    assert bad["net"] is None and "10:08" in bad["missing"]
    later = dict(good, date="2026-12-28")
    totals, excluded = paired({"a": [good, later], "b": [bad, later]})
    assert set(excluded) == {good["date"]}
    assert totals["a"] == totals["b"] and totals["a"]["sessions"] == 1


def test_early_close_uses_first_flatten_print():
    result = run([bar(i) for i in range(2, 161)])
    assert result["trades"][0]["end"] == "12:45"
    assert result["trades"][0]["reason"] == "TIME"


def test_resting_limit_gapping_below_stop_is_not_an_expired_order():
    result = run([bar(2, 10010, 10060, 10025), bar(3, 9700, 9900, 9800)])
    trade = result["trades"][0]
    assert trade["start"] == trade["end"] == "10:08"
    assert trade["reason"] == "STOP" and trade["exit"] == 9798
