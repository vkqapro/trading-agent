from dataclasses import replace
from datetime import datetime, timedelta
import os
import sqlite3
import subprocess
import sys

import pytest

from src.paper_desk.engine import Bar, ET, STEP, closing
from src.paper_desk import shadow

AT = datetime(2026, 12, 24, 10, 5, tzinfo=ET)
OFFSET = timedelta(seconds=65)
NAMES = ["AMD", "BAC", "C", "CRM", "CSCO", "DIS", "GOOGL", "WMT"]


def basket():
    rows = [Bar(AT - STEP * i, 10000, 10040, 9980, 10020, 100000) for i in range(7, 0, -1)]
    data = {s: rows.copy() for s in NAMES}
    data["AMD"][-1] = Bar(AT - STEP, 10020, 10080, 10010, 10075, 200000)
    for i in range(34):
        for bars in data.values():
            bars.append(Bar(AT + STEP * i, 10060, 10080, 10000, 10050, 100000))
    return data


def tick(db, data, i, **kwargs):
    now = AT + i * STEP + OFFSET
    return shadow.record(db, data, now, NAMES, **kwargs)


def test_freeze_signal_ignore_current_candle_and_never_refill_after_restart(tmp_path):
    db = tmp_path / "journal.db"
    data = basket()
    data["AMD"][7] = Bar(AT, 10060, 12000, 9000, 11000, 100000)
    data["AMD"][8] = replace(data["AMD"][8], low=9900, high=12000)
    a = tick(db, data, 0)
    assert a["action"] == "Signal" and a["active"]["symbol"] == "AMD"
    assert a["active"]["entry"] == 10076 and a["held"] <= 5000
    assert a["remaining"] == 50000 - a["held"] and a["net"] is None
    assert tick(db, {}, 0) == a
    assert tick(db, data, 1)["action"] == "Pending"
    b = tick(db, data, 2)
    assert b["action"] == "STOP" and b["trades"][0]["start"] == "10:10"
    assert b["remaining"] == 50000 + b["trades"][0]["pnl"] and b["held"] == 0
    assert b["attempts"] == 1 and not b["active"] and b["passed"] is None
    assert tick(db, data, 3)["attempts"] == 1
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from observations").fetchone()[0] == 4


def test_stale_missed_and_changed_inputs_are_not_cash_or_wins(tmp_path):
    db = tmp_path / "journal.db"
    data = basket()
    a = tick(db, {}, 0)
    assert a["incomplete"] and a["passed"] is None and a["net"] is None
    assert not tick(db, data, 1)["active"]
    assert tick(tmp_path / "late", data, 1)["incomplete"]
    tick(tmp_path / "gap", data, 0)
    b = tick(tmp_path / "gap", data, 2)
    assert b["incomplete"] and b["held"] > 0 and b["net"] is None
    tick(tmp_path / "rev", data, 0)
    data["AMD"][0] = replace(data["AMD"][0], volume=1)
    assert tick(tmp_path / "rev", data, 1)["incomplete"]
    with pytest.raises(ValueError, match="frozen"):
        tick(db, data, 2, version="other")


def test_time_exit_early_close_and_goal_only_after_settlement(tmp_path):
    data = basket()
    end = closing(AT.date())
    last = (end - timedelta(minutes=10) - AT) // STEP
    db = tmp_path / "early"
    for i in range(last):
        assert tick(db, data, i)["net"] is None
    result = tick(db, data, last)
    assert result["action"] == "TIME" and result["trades"][0]["end"] == "12:45"
    assert result["final"] and result["net"] < 0 and result["passed"] is False
    data["AMD"][8] = replace(data["AMD"][8], high=10500)
    for i in range(last + 1):
        result = tick(tmp_path / "win", data, i)
        if i < last:
            assert result["passed"] is None
    assert result["net"] > 0 and result["passed"] is True and result["remaining"] == 50000


def test_no_backdating_and_no_worker_import(tmp_path):
    for now in (AT, AT + timedelta(seconds=95), AT.replace(hour=15)):
        with pytest.raises(ValueError):
            shadow.record(tmp_path / "fake", basket(), now, NAMES)
    assert not list(tmp_path.iterdir())
    code = (
        "import sys;import src.paper_desk.shadow;"
        'assert not any(n in sys.modules for n in ("src.paper_desk.broker",'
        '"src.paper_desk.runner", "src.brokers.ibkr", "ib_insync"))'
    )
    subprocess.run([sys.executable, "-B", "-c", code], check=True)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "src.paper_desk", "shadow", "--session", "2026-12-24"],
        capture_output=True,
    )
    assert result.returncode == 2 and b"unrecognized arguments" in result.stderr


def test_cache_gate_and_monitor(tmp_path, monkeypatch):
    from src.paper_desk.monitor import view
    from src.paper_desk.market import publish

    monkeypatch.setattr(shadow, "BARS", tmp_path)
    file = tmp_path / "AMD__intraday_5m.csv"
    file.touch()

    def update(offset):
        stamp = AT.timestamp() + offset
        os.utime(file, (stamp, stamp))

    def read(names, asof):
        assert asof == AT
        return {AT.date(): {s: basket()[s][:7] for s in names}}, []

    monkeypatch.setattr(shadow, "read_days", read)
    update(-5)
    assert not shadow.fresh_cache(NAMES, AT)
    update(5)
    assert set(shadow.fresh_cache(NAMES, AT)) == {"AMD"}
    monkeypatch.setattr(shadow, "read_days", lambda names, asof: (update(10), read(names, asof))[1])
    assert not shadow.fresh_cache(NAMES, AT)
    publish(tmp_path / "shadow.json", dict(at=AT.isoformat(), status="No signal"))
    assert view(tmp_path)["shadow"]["stale"]
    assert view(tmp_path)["worker"] is None


def test_expiry_no_trades_and_frozen_identity(tmp_path):
    data = basket()
    data["AMD"][8] = Bar(AT + STEP, 10090, 10150, 10080, 10100, 100000)
    db = tmp_path / "expiry"
    for i in range((closing(AT.date()) - AT) // STEP - 1):
        result = tick(db, data, i)
        if i == 2:
            assert result["action"] == "Expired" and result["held"] == 0
    day, totals = shadow.latest(db)
    assert day["final"] and day["passed"] is None and day["net"] == 0
    assert totals["sessions"] == 1 and totals["traded"] == totals["incomplete"] == 0
    with pytest.raises(ValueError, match="backdate"):
        tick(db, data, 0)
    with pytest.raises(ValueError, match="frozen"):
        shadow.latest(db, version="changed")
