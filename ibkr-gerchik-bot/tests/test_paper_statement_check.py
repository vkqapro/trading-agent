"""Synthetic Flex-format fixtures; these tests never connect to a broker."""
from datetime import timedelta
from decimal import Decimal
import json
import sqlite3
from xml.etree import ElementTree as XML

import pytest

from src.paper_desk.engine import closing
from src.paper_desk.session_evidence import record_close
from src.paper_desk.statement_check import StatementError, reconcile
from test_paper_desk import submitted


@pytest.fixture
def trade_day(tmp_path, monkeypatch):
    sim, worker, plan = submitted(tmp_path, monkeypatch)
    sim.fill(0, plan.qty, plan.entry / 100)
    sim.now = sim.now.replace(hour=12, minute=45)
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Exit pending"
    sim.fill(3, plan.qty, plan.entry / 100 + 0.25)
    assert worker.manage() == "Closed"
    sim.now = closing(sim.now.date())
    record_close(tmp_path, sim.now, worker.clock, worker.reconcile_close, coverage_complete=True)
    db = sqlite3.connect(tmp_path / "orders.sqlite3")
    try:
        worker.book.db.backup(db)
    finally:
        db.close()
        worker.book.db.close()
    d = sim.now.strftime("%Y%m%d")
    root = XML.Element("FlexQueryResponse", type="AF")
    container = XML.SubElement(root, "FlexStatements", count="1")
    statement = XML.SubElement(container, "FlexStatement", accountId="DU123", fromDate=d, toDate=d)
    trades = XML.SubElement(statement, "Trades")
    for f in sim.fills:
        e = f.execution
        qty = int(e.shares) * (1 if e.side == "BOT" else -1)
        cash = -qty * Decimal(str(e.price)) - Decimal("1")
        XML.SubElement(trades, "Trade", accountId="DU123", tradeDate=d, currency="USD", ibCommissionCurrency="USD",
                       assetCategory="STK", levelOfDetail="EXECUTION", orderReference=e.orderRef,
                       symbol=f.contract.symbol, conid=str(f.contract.conId), quantity=str(qty), tradePrice=str(e.price),
                       ibExecID=f"abcd.{e.execId}.01", buySell="BUY" if qty > 0 else "SELL", taxes="0",
                       ibCommission="-1", netCash=str(cash))
    return root, trades, sim.now, 25 * plan.qty - 200


def test_matches_a_filled_day_without_touching_ledger_or_claiming_coverage(tmp_path, trade_day):
    root, _, end, expected = trade_day
    ledger = tmp_path / "orders.sqlite3"
    before = ledger.read_bytes()
    r = reconcile(tmp_path, XML.tostring(root), "DU123", end.date(), end + timedelta(days=1))
    assert (r["net"], r["trades"], r["execution_rows"]) == (expected, 1, 2)
    assert r["status"] == "matched" and not r["account_coverage_verified"] and not r["execution_ready"]
    assert r["decision_coverage_complete"] and "DU123" not in json.dumps(r) and ledger.read_bytes() == before


@pytest.mark.parametrize(("change", "message"), [
    ({"orderReference": "foreign"}, "Unexpected or missing order references"),
    ({"levelOfDetail": "ORDER"}, "non-execution"),
    ({"conid": "9999"}, "contract disagrees"),
    ({"netCash": "-42"}, "reported net cash"),
    ({"ibCommissionCurrency": "CAD"}, "currency"),
])
def test_foreign_or_inconsistent_trade_stays_unverified(tmp_path, trade_day, change, message):
    root, trades, end, _ = trade_day
    trades[0].attrib.update(change)
    with pytest.raises(StatementError, match=message):
        reconcile(tmp_path, XML.tostring(root), "DU123", end.date(), end + timedelta(days=1))


def test_does_not_turn_duplicate_or_empty_exports_into_corroboration(tmp_path, trade_day):
    root, trades, end, _ = trade_day
    dupe = dict(trades[0].attrib, ibExecID="abcd.0.02")
    XML.SubElement(trades, "Trade", dupe)
    with pytest.raises(StatementError, match="Duplicate, corrected"):
        reconcile(tmp_path, XML.tostring(root), "DU123", end.date(), end + timedelta(days=1))
    trades.clear()
    with pytest.raises(StatementError, match="Unexpected or missing order references"):
        reconcile(tmp_path, XML.tostring(root), "DU123", end.date(), end + timedelta(days=1))


def test_rejects_wrong_paper_account_and_dtd(tmp_path, trade_day):
    root, _, end, _ = trade_day
    raw = XML.tostring(root)
    with pytest.raises(StatementError, match="scope disagrees"):
        reconcile(tmp_path, raw, "DU999", end.date(), end + timedelta(days=1))
    with pytest.raises(StatementError, match="entities are not allowed"):
        reconcile(tmp_path, b'<!DOCTYPE malicious [<!ENTITY test "example">]>' + raw,
                  "DU123", end.date(), end + timedelta(days=1))
