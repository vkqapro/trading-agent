"""Exercise the preflight without TWS, a runtime ledger, or any order methods."""
from datetime import datetime, timedelta
import json
import sqlite3
from types import SimpleNamespace

import pytest

from src.paper_desk.engine import ET
from src.paper_desk.monitor import view
from src.paper_desk.preflight import broker_health, local_health, preflight

NOW = datetime(2027, 1, 1, 11, tzinfo=ET)


class Fake:
    account = "DU987654"
    amount = "10000.00"
    connected = False
    stamp = NOW
    orders: tuple[object, ...] = ()
    positions: tuple[SimpleNamespace, ...] = ()

    def connect(self, host, port, *, clientId, readonly, timeout):
        assert (host, clientId, readonly) == ("127.0.0.1", 123, True)
        self.connected = True

    def disconnect(self):
        self.connected = False

    def isConnected(self):
        return self.connected

    def managedAccounts(self):
        return [self.account]

    def accountSummary(self):
        return [SimpleNamespace(account=self.account, value=self.amount, currency="USD", tag="AvailableFunds")]

    def reqCurrentTime(self):
        return self.stamp

    def sleep(self, seconds):
        assert seconds == 2

    def reqPositions(self):
        return self.positions

    def reqAllOpenOrders(self):
        return self.orders


def test_preflight_flat_funded_pin_matches_but_does_not_arm(tmp_path):
    ib = Fake()
    r = preflight(ib, 7497, lambda: NOW, tmp_path, ib.account)
    assert r["broker"]["identity"] == "verified Paper" and r["broker"]["account_pin"] == "matched"
    assert r["broker"]["funds"] == "sleeve funded" and r["broker"]["exposure"] == "flat snapshot"
    assert r["next_session"] == "2027-01-04" and r["calendar"] == "no session on desk calendar"
    assert not r["execution_ready"] and not ib.isConnected() and ib.account not in json.dumps(r)
    assert list(tmp_path.iterdir()) == []


def test_wrong_accounts_and_skew_are_not_observed():
    ib = Fake()
    r = broker_health(ib, 7497, lambda: NOW, "DU12")
    assert r["account_pin"] == "mismatch" and r["positions"] is None
    ib.stamp += timedelta(seconds=6)
    assert broker_health(ib, 7497, lambda: NOW)["failure"] == "identity or clock"
    ib.account = "U123"
    assert broker_health(ib, 4002, lambda: NOW)["identity"] == "unverified"
    with pytest.raises(ValueError, match="local Paper"):
        broker_health(ib, 7496, lambda: NOW)


def test_exposure_and_insufficient_funds_are_visible_without_identifiers():
    ib = Fake()
    ib.positions = (SimpleNamespace(position=-3),)
    ib.orders = (object(),)
    ib.amount = "9999.99"
    r = broker_health(ib, 4002, lambda: NOW)
    assert (r["exposure"], r["positions"], r["working_orders"]) == ("open exposure", 1, 1)
    assert r["funds"] == "below sleeve" and r["account_pin"] == "not configured"
    assert ib.account not in json.dumps(r) and ib.amount not in json.dumps(r)


def test_local_ledger_and_halt_are_observed_not_modified(tmp_path):
    path = tmp_path / "orders.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE orders(state TEXT)")
        db.executemany("INSERT INTO orders VALUES (?)", [("DRAIN",), ("VOID",), (None,)])
    (tmp_path / "HALT").touch()
    before = path.read_bytes()
    assert local_health(tmp_path) == {"halt": True, "ledger": "readable", "reservations": 2}
    assert before == path.read_bytes()


def test_monitor_marks_preflight_cache_stale(tmp_path):
    past = NOW.replace(year=2026)
    r = preflight(Fake(), 7497, lambda: past, tmp_path)
    (tmp_path / "preflight.json").write_text(json.dumps(r), encoding="utf-8")
    status = view(tmp_path)["preflight"]
    assert status["stale"] is True and status["execution_ready"] is False
