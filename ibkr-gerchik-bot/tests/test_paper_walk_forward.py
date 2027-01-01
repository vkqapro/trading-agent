from datetime import date, datetime

from src.paper_desk.engine import ET, STEP, Bar, scan
from src.paper_desk.replay import replay_day


def opening(day=date(2026, 12, 24), rising=True):
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    bars = [Bar(start + i * STEP, 10000, 10040, 9980, 10020, 100000) for i in range(6)]
    if rising:
        bars.append(Bar(start + 6 * STEP, 10020, 10080, 10010, 10075, 200000))
    else:
        bars.append(Bar(start + 6 * STEP, 10020, 10030, 9970, 9980, 200000))
    return bars


def test_research_sees_only_closed_bars_and_uses_same_exit_model():
    rows = opening()
    at = rows[-1].at + STEP
    rows.append(Bar(at, 10075, 10500, 9900, 10300, 100000))
    seen = []

    def research(series, now, closed, used):
        assert all(bar.at + STEP <= now for bars in series.values() for bar in bars)
        seen.append(now)
        return scan(series, now, closed, used)

    trial = replay_day({"AMD": rows}, at.date(), scanner=research)
    assert seen[0] == at
    assert trial == replay_day({"AMD": rows}, at.date())
    assert trial["trades"][0]["reason"] == "STOP"


def test_strength_uses_current_basket_not_only_candidates():
    from src.paper_desk.walk_forward import strength

    rows = opening()
    at = rows[-1].at + STEP
    basket = {str(i): rows[:6] + [Bar(at - STEP, 10020, 10040, 10010, 10030, 100000)] for i in range(7)}
    basket["AMD"] = rows
    assert strength(basket, at, [], set()) == scan(basket, at, [], set())
    assert not strength({"AMD": rows}, at, [], set())
    for i in range(4):
        basket[str(i)] = opening(rising=False)
    assert not strength(basket, at, [], set())
    assert scan(basket, at, [], set())


def test_retest_waits_for_confirmation_and_resizes():
    from src.paper_desk.walk_forward import retest

    rows = opening()
    at = rows[-1].at + STEP
    assert not retest({"AMD": rows}, at, [], set())
    rows.append(Bar(at, 10050, 10110, 10035, 10090, 100000))
    p = retest({"AMD": rows}, at + STEP, [], set())[0]
    assert p.entry == 10091 and p.stop == 9979 and p.risk <= 5000
    assert 2 * (p.target - p.entry) >= 5 * (p.entry - p.stop)
    assert not retest({"AMD": rows}, at + STEP, [-50000], set())


def test_rolling_choice_ignores_future_block_and_rejects_missing_evidence():
    from datetime import timedelta
    from src.paper_desk.walk_forward import evaluate, qualifies
    from src.paper_desk.replay import score

    def day(i, amount):
        trades = [{"pnl": amount}]
        return dict(date=str(date(2026, 6, 1) + timedelta(days=i)), trades=trades, **score(trades))

    rows = {
        "a": [day(i, 1 if i < 40 else -1) for i in range(65)],
        "b": [day(i, -1 if i < 40 else 1000) for i in range(65)],
    }
    result = evaluate(rows)
    assert [f["choice"] for f in result["folds"]] == ["a", None]
    assert result["policy"]["net"] == -20 and result["policy"]["sessions"] == 20
    assert result["cash_sessions"] == 5
    assert result["comparison"]["b"]["net"] == 25000
    assert all(f["train_end"] < f["test_start"] for f in result["folds"])
    rows["a"][0].update(passed=None, net=None)
    assert evaluate(rows)["folds"][0]["choice"] is None
    assert not qualifies(dict(traded=0, count=0, success=0, incomplete=0, net=0))
    assert not qualifies(dict(traded=40, count=80, success=39, incomplete=0, net=500))


def test_common_cohort_excludes_thin_and_unclosed_days_not_late_gaps():
    from src.paper_desk.walk_forward import cohort

    early, thin, today = date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)
    data = {d: {str(k): opening(d) for k in range(8)} for d in [early, thin, today]}
    data[thin]["0"].pop()
    selected, excluded = cohort(data, today, datetime(2026, 12, 24, 12, 50, tzinfo=ET))
    assert list(selected) == [early]
    assert excluded == {str(thin): 7}


def test_no_peeking_when_a_bar_is_missing():
    rows = opening()
    at = rows[-1].at + STEP
    rows.pop(0)
    rows.append(Bar(at, 10075, 10100, 10000, 10090, 100000))

    def inspect(history, now, closed, used):
        assert all(b.at + STEP <= now for b in history["AMD"])
        return []

    replay_day({"AMD": rows}, at.date(), scanner=inspect)


def test_sensitivity_charges_each_fill_and_removes_two_best():
    from src.paper_desk.walk_forward import sensitivity
    from src.paper_desk.replay import score

    trades = [dict(pnl=p, qty=10) for p in (300, 200, -100)]
    days = [dict(trades=trades, **score(trades)), dict(trades=trades, **score(trades, False))]
    stats = sensitivity(days)
    assert stats["stressed_net"] == -260
    assert stats["without_two_best"] == -100
    assert stats["stressed_wins"] == 1
    assert sensitivity([])["without_two_best"] is None


def test_walk_forward_refuses_unequal_dates():
    import pytest
    from src.paper_desk.walk_forward import evaluate

    with pytest.raises(ValueError, match="identical"):
        evaluate({"a": [dict(date="2026-12-01")], "b": [dict(date="2026-12-02")]})


def test_experiment_is_dated_and_has_no_implicit_broker_or_overwrite(tmp_path, monkeypatch):
    from src.paper_desk import walk_forward as wf
    import pytest

    monkeypatch.setattr(wf, "STATE", tmp_path)
    monkeypatch.setattr(wf, "read_days", lambda names: ({}, ["AMD"]))
    with pytest.raises(ValueError, match="AMD"):
        wf.experiment(date(2026, 12, 30))
    assert not list(tmp_path.iterdir())
