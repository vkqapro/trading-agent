"""Paper-desk service layer: health probes + pid-tracked start/stop — offline.

No broker imports, no real services touched: every probe runs against
temporary paths or loopback sockets that are opened and closed inside the
test itself.
"""

import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from src.paper_desk import services


def test_pid_alive_self():
    assert services.pid_alive(os.getpid()) is True


def test_pid_alive_invalid_pids():
    assert services.pid_alive(0) is False
    assert services.pid_alive(-1) is False
    assert services.pid_alive(99_999_999) is False


def test_pid_alive_exited_child():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    time.sleep(0.2)
    # The pid is gone; (barring an immediate OS reuse, which Windows does not
    # do for freshly exited pids) the probe must report dead.
    assert services.pid_alive(proc.pid) is False


def test_port_up_open_and_closed():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        assert services.port_up(port, timeout=1.0) is True
    finally:
        sock.close()
    assert services.port_up(port, timeout=0.2) is False


def test_lock_pid_parsing(tmp_path):
    lock = tmp_path / "market_data_collector.lock"
    lock.write_text("12345|2026-01-01T00:00:00", encoding="utf-8")
    assert services._lock_pid(lock) == 12345
    lock.write_text("garbage", encoding="utf-8")
    assert services._lock_pid(lock) is None
    assert services._lock_pid(tmp_path / "missing.lock") is None


def test_bars_status_fresh_and_empty(monkeypatch, tmp_path):
    bars = tmp_path / "bars"
    bars.mkdir()
    (bars / "AAPL__daily.csv").write_text(
        "date,open,high,low,close,volume\n2026-12-31,1.0,2.0,3.0,4.0,5.0\n", encoding="utf-8")
    monkeypatch.setattr(services, "BARS", bars)
    status = services.bars_status()
    assert status["up"] is True
    assert status["latest"] == "2026-12-31"

    monkeypatch.setattr(services, "BARS", tmp_path)  # no *__daily.csv inside
    assert services.bars_status()["up"] is False


def test_scan_freshness(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    assert services._scan_is_fresh() is False
    at = datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds")
    (tmp_path / "lp-prb-scan.json").write_text(
        json.dumps({"at": at, "scan_date": "2026-12-31", "entry_date": "2027-01-04", "planned": 0}),
        encoding="utf-8")
    assert services._scan_is_fresh() is True


def test_services_health_shape(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "BARS", tmp_path)
    monkeypatch.setattr(services, "STATE", tmp_path)
    health = services.services_health()
    assert set(health) >= {"tws", "collector", "bars", "monitor", "worker", "scan", "checked_at"}
    assert health["monitor"]["tone"] == "ok"
    assert health["worker"]["tone"] == "idle"  # no lp-prb.json under the temp STATE
    assert health["scan"]["tone"] == "idle"
    for key in ("tws", "collector", "bars"):
        assert health[key]["tone"] in ("ok", "bad")


def test_monitor_view_exposes_services():
    from src.paper_desk.monitor import view
    data = view(services.STATE)
    assert data["services"] is not None
    assert set(data["services"]) >= {"tws", "collector", "bars", "monitor", "worker", "scan"}