"""Offline simulator: a net position is not sufficient evidence of ownership."""

from dataclasses import replace

import pytest

from src.paper_desk.ledger import Blocked
from test_paper_desk import submitted


def test_external_round_trip_is_ignored_and_position_stays_protected(tmp_path, monkeypatch):
    sim, worker, plan = submitted(tmp_path, monkeypatch)
    sim.fill(0, plan.qty, plan.entry / 100)
    fill = sim.fills[0]
    # Shared account: another client's sell+buy leaves the net quantity unchanged.
    # These fills carry a foreign clientId and empty orderRef, so they are not the
    # worker's and must be ignored; the worker keeps managing its own bracket.
    for side in ("SLD", "BOT"):
        execution = replace(fill.execution, orderRef="", execId=side, side=side, clientId=0)
        sim.fills.append(fill._replace(execution=execution))
    assert worker.manage() == "Protected"
    assert [t.orderStatus.status for t in sim.orders[1:]] == ["Submitted", "Submitted"]
    assert worker.book.day(sim.now)["held"] == plan.risk


@pytest.mark.parametrize("exit_delta", [-0.25, 0.25])
def test_uncontested_position_flattens_and_closed_fills_remain_owned(tmp_path, monkeypatch, exit_delta):
    sim, worker, plan = submitted(tmp_path, monkeypatch)
    sim.fill(0, plan.qty, plan.entry / 100)
    sim.now = sim.now.replace(hour=12, minute=45)
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Exit pending"
    sim.fill(3, plan.qty, plan.entry / 100 + exit_delta)
    assert worker.manage() == "Closed"
    assert (worker.book.day(sim.now)["net"] > 0) == (exit_delta > 0)
    worker.flat()  # Both the closed entry and standalone exit ID are recognized.
    fill = sim.fills[-1]
    sim.fills.append(fill._replace(execution=replace(fill.execution, execId="other", orderId=999)))
    with pytest.raises(Blocked, match="Unowned executions"):
        worker.flat()
