from datetime import datetime, timedelta
from types import SimpleNamespace
import json

import pytest

from src.paper_desk.engine import ET, STEP, closing
from src.paper_desk import feed

AT = datetime(2026, 12, 24, 10, 5, tzinfo=ET)
NAMES = ["AMD", "BAC", "C", "CRM", "CSCO", "DIS", "GOOGL", "WMT"]
PINS = {s: i for i, s in enumerate(NAMES, 1000)}


class Wire:
    def __init__(self):
        self.now = AT + timedelta(seconds=8)
        self.accounts = ["DU12345"]
        self.summary = ["DU12345"]
        self.skew = 0
        self.requests = []
        self.connected = False
        self.stale = set()
        self.error = set()
        self.delay = 0.2

    def connect(self, host, port, clientId, readonly, timeout):
        assert (host, port, clientId, readonly) == ("127.0.0.1", 7497, 121, True)
        self.connected = True

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False

    def managedAccounts(self):
        return self.accounts

    def accountSummary(self):
        return [SimpleNamespace(account=s) for s in self.summary]

    def reqCurrentTime(self):
        return self.now + timedelta(seconds=self.skew)

    def sleep(self, secs):
        self.now += timedelta(seconds=secs)

    def reqHistoricalData(self, contract, **kw):
        assert self.connected and contract.conId == PINS[contract.symbol]
        assert kw["endDateTime"] == AT and kw["useRTH"] and kw["whatToShow"] == "TRADES"
        assert kw["formatDate"] == 2 and kw["barSizeSetting"] == "5 mins"
        self.requests.append(contract.symbol)
        self.sleep(self.delay)
        if contract.symbol in self.error:
            raise ValueError("DO NOT PRINT: private response")
        return [
            SimpleNamespace(date=AT + STEP * i, open=100, high=101, low=99, close=100, volume=1000)
            for i in range(-7, -1 if contract.symbol in self.stale else 1)
        ]


def grab(w):
    return feed.capture(w, AT, PINS, lambda: w.now)


def test_paper_only_and_clock_before_data():
    for field, value in [
        ("accounts", ["U12345"]),
        ("summary", []),
        ("summary", ["DU9876"]),
        ("accounts", ["DU12345", "DU9876"]),
        ("skew", -6),
    ]:
        w = Wire()
        setattr(w, field, value)
        with pytest.raises(feed.FeedError):
            grab(w)
        assert not w.connected and not w.requests


def test_capture_is_bounded_and_filters_bad_bars_and_secrets():
    w = Wire()
    w.stale.add("BAC")
    w.error.add("C")
    bars, stats = grab(w)
    assert not w.connected and len(w.requests) == len(PINS)
    assert set(bars) == set(NAMES) - {"BAC", "C"}
    assert all(len(v) == 7 and v[-1].at == AT - STEP for v in bars.values())
    assert stats["rejected"] == {"BAC": "invalid history", "C": "request failed"}
    assert "private" not in json.dumps(stats) and "DU12345" not in json.dumps(stats)
    w = Wire()
    w.now = AT + timedelta(seconds=70)
    w.delay = 12
    data, stats = grab(w)
    assert not data and len(w.requests) == 1 and len(stats["rejected"]) == len(PINS)


def test_direct_does_not_touch_original_or_backfill(tmp_path):
    w = Wire()
    out = feed.collect(w, AT, PINS, lambda: w.now, tmp_path)
    assert out["day"]["attempts"] == 0 and out["day"]["net"] is None
    assert out["ready"] == 8 and 60 <= (w.now - AT).total_seconds() < 90
    assert (tmp_path / "direct-v1.sqlite3").is_file()
    assert not (tmp_path / "shadow-v1.sqlite3").exists()
    assert not (tmp_path / "orders.sqlite3").exists()
    assert not (tmp_path / "shadow.json").exists()
    n = len(w.requests)
    assert feed.collect(w, AT, PINS, lambda: w.now, tmp_path)["day"] == out["day"]
    assert len(w.requests) == n
    w.now = AT + STEP
    with pytest.raises(feed.FeedError):
        feed.collect(w, AT, PINS, lambda: w.now, tmp_path)


def test_reject_ambiguous_contract_and_unsupported_session():
    meta = {s: dict(symbol=s, source="IBKR ContractDetails", con_id=n) for s, n in PINS.items()}
    assert feed.pins(meta, NAMES) == PINS
    meta["C"]["con_id"] = meta["AMD"]["con_id"]
    with pytest.raises(feed.FeedError):
        feed.pins(meta, NAMES)
    assert feed.boundary(AT + timedelta(seconds=15)) == AT
    assert feed.boundary(AT + timedelta(seconds=91)) is None
    assert feed.boundary(closing(AT.date())) is None
    assert feed.boundary(AT.replace(day=25)) is None


def test_blocked_diagnostics_are_redacted_and_separate(tmp_path):
    from src.paper_desk.monitor import view

    feed.blocked(tmp_path, "probe", RuntimeError("private account detail"))
    data = view(tmp_path)
    assert data["direct-probe"]["status"] == "Blocked: RuntimeError"
    assert data["direct"] is None and data["shadow"] is None
    assert "private" not in json.dumps(data)
    feed.blocked(tmp_path, "watch", feed.FeedError("TWS clock disagreement"))
    assert view(tmp_path)["direct"]["status"] == "Blocked: TWS clock disagreement"
    assert not list(tmp_path.glob("*.sqlite3"))
