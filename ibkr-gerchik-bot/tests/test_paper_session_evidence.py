"""Offline tests: report evidence, not optimistic inferences from a local book."""
from dataclasses import replace
from datetime import date, timedelta
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.paper_desk import broker, monitor, runner
from src.paper_desk.engine import closing
from src.paper_desk.ledger import Blocked
from src.paper_desk.session_evidence import record_close, scorecard
from test_paper_desk import submitted


DAY = date(2026, 11, 27)  # 13:00 ET early close


def test_flat_close_rejects_early_or_failed_check(tmp_path):
    end = closing(DAY)
    with pytest.raises(ValueError, match="Outside close"):
        record_close(tmp_path, end, lambda: end - timedelta(seconds=1), pytest.fail)

    def fail():
        raise Blocked("Still working")

    with pytest.raises(Blocked, match="Still working"):
        record_close(tmp_path, end, lambda: end, fail)
    assert scorecard(tmp_path, end)["current"] is None


def test_close_keeps_loss_and_missing_sessions_unscored(tmp_path):
    end = closing(DAY)
    record_close(tmp_path, end, lambda: end, lambda: (-6025, 1))
    bad = tmp_path / "close-evidence" / "not-a-session.json"
    bad.write_text("null")
    same_day = scorecard(tmp_path, end)
    assert same_day["current"]["net"] == -6025
    assert same_day["traded_sessions"] == 1 and same_day["positive_sessions"] == 0
    assert same_day["errors"] == [bad.name]
    nov = same_day["months"]["2026-11"]
    assert nov["observed"] == -6025 and nov["net"] is None and nov["met"] is None
    later = scorecard(tmp_path, end + timedelta(days=4))
    assert later["current"] is None and later["latest"]["date"] == str(DAY)
    december = scorecard(tmp_path, end + timedelta(days=10))["months"]["2026-12"]
    assert december["net"] is None and december["observed"] == 0


def test_full_month_of_client_observations_cannot_score_account_net(tmp_path):
    for n in range(1, 31):
        day = date(2026, 11, n)
        if end := closing(day):
            outcome = (50_000, 2) if n == 27 else (0, 0)
            record_close(tmp_path, end, lambda: end, lambda: outcome, coverage_complete=True)
    card = scorecard(tmp_path, closing(date(2026, 11, 30)))
    assert (card["target"], card["stretch"]) == (100_000, 500_000)
    assert card["months"]["2026-11"]["observed"] == 50_000
    assert card["months"]["2026-11"]["net"] is None and card["months"]["2026-11"]["met"] is None
    assert card["covered_sessions"] == card["verified_sessions"]
    assert card["positive_sessions"] == card["traded_sessions"] == 1


def test_close_requires_broker_fills_and_no_working_orders(tmp_path, monkeypatch):
    sim, worker, plan = submitted(tmp_path, monkeypatch)
    with pytest.raises(Blocked, match="Unresolved reservation"):
        worker.reconcile_close()
    sim.fill(0, plan.qty, plan.entry / 100)
    sim.now = sim.now.replace(hour=12, minute=45)
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Exit pending"
    sim.fill(3, plan.qty, plan.entry / 100 - 0.25)
    assert worker.manage() == "Closed"
    assert worker.reconcile_close() == (-25 * plan.qty - 200, 1)
    with monkeypatch.context() as m:
        # Shared account: only an open order in the worker's PD namespace blocks
        # the close; a foreign order under another ref is not the worker's.
        m.setattr(worker.ib, "reqAllOpenOrders",
                  lambda: [SimpleNamespace(order=SimpleNamespace(orderRef="PD202611271030-AMD"))])
        with pytest.raises(Blocked, match="working orders remain"):
            worker.reconcile_close()
    sim.fills.pop()
    with pytest.raises(Blocked, match="Close fills or commissions disagree"):
        worker.reconcile_close()


def test_scorecard_through_read_only_http(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "STATE", tmp_path)
    end = closing(DAY)
    record_close(tmp_path, end, lambda: end, lambda: (2345, 1))
    client = TestClient(monitor.app)
    response = client.get("/api/desk")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    status = response.json()
    assert status["read_only"] and status["worker"] is None and status["replay"] is None
    assert status["paper_scorecard"]["latest"]["net"] == 2345
    assert status["paper_scorecard"]["months"]["2026-11"]["net"] is None
    assert client.post("/api/desk", json={"trade": True}).status_code == 405
    assert "IBKR Paper · Monthly net" in client.get("/").text


def test_execution_corrections_block_instead_of_counting_both(tmp_path, monkeypatch):
    sim, worker, plan = submitted(tmp_path, monkeypatch)
    sim.fill(0, plan.qty, plan.entry / 100)
    fill = sim.fills[0]
    sim.fills[:] = [fill._replace(execution=replace(fill.execution, execId=f"fill.{n:02d}"))
                    for n in (1, 2)]
    with pytest.raises(Blocked, match="Duplicate or corrected execution"):
        worker.manage()


def test_close_rejects_future_time_and_noncanonical_alias(tmp_path):
    end = closing(DAY)
    row = record_close(tmp_path, end, lambda: end, lambda: (1000, 1))
    assert scorecard(tmp_path, end - timedelta(seconds=1))["current"] is None
    alias = tmp_path / "close-evidence" / "20261127.json"
    alias.write_text(json.dumps(dict(row, date=alias.stem)))
    card = scorecard(tmp_path, end)
    assert card["current"]["net"] == 1000
    assert card["errors"] == [alias.name]


def test_close_rejects_new_position_between_broker_reads(tmp_path, monkeypatch):
    sim, worker, _ = submitted(tmp_path, monkeypatch)
    worker.book.change(worker.book.active(), "VOID")
    # A position on the contract traded today (AMD, conId 4391) appearing between
    # the two broker reads must block the close, even though the row is VOID.
    reads = iter([[], [SimpleNamespace(position=1, contract=SimpleNamespace(conId=4391))]])
    monkeypatch.setattr(worker.ib, "reqAllOpenOrders", lambda: [])
    monkeypatch.setattr(worker.ib, "reqPositions", lambda: next(reads))
    with pytest.raises(Blocked, match="working orders remain"):
        worker.reconcile_close()


def test_failed_worker_can_observe_flatness_but_not_claim_complete_coverage(tmp_path, monkeypatch):
    end = closing(DAY)
    clock = SimpleNamespace(at=end.replace(hour=10, minute=4))

    def advance(_):
        clock.at = end

    def broken_cycle(*_):
        raise TimeoutError

    monkeypatch.setattr(runner, "STATE", tmp_path)
    monkeypatch.setattr(runner, "datetime", SimpleNamespace(now=lambda _: clock.at))
    monkeypatch.setattr(runner, "cycle", broken_cycle)
    monkeypatch.setattr(broker, "connect", lambda *_: SimpleNamespace(
        clock=lambda: clock.at, halted=lambda: False, reconcile_close=lambda: (0, 0),
        client=SimpleNamespace(disconnect=lambda: None),
        ib=SimpleNamespace(sleep=advance, isConnected=lambda: True)))
    runner.run(str(DAY))
    card = scorecard(tmp_path, end)
    assert card["current"]["flat"] is True and card["current"]["coverage_complete"] is False
    assert card["covered_sessions"] == 0 and card["months"]["2026-11"]["net"] is None
