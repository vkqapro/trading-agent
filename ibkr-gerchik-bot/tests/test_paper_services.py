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


# ------------------------------------------------------------- autonomy mode ----
# auto-worker / auto-scan are the Task Scheduler entry points. Every gate is
# tested offline: the worker/scan child processes are replaced by a recorder
# that must NEVER fire on a failed gate, so a broken gate fails the test loudly
# instead of launching a real session.


class _FakeRunResult:
    returncode = 0


class _FakeSubprocessRun:
    """Records subprocess.run calls; launches nothing."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        return _FakeRunResult()


def _never_run(*args, **kwargs):  # pragma: no cover - must not be reached
    raise AssertionError("a failed readiness gate must skip before launching")


def _et_today():
    return datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def _write_scan(tmp_path, entry_date):
    at = datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds")
    (tmp_path / "lp-prb-scan.json").write_text(
        json.dumps({"at": at, "scan_date": "2027-01-01",
                    "entry_date": entry_date, "planned": 0}),
        encoding="utf-8")


def _auto_log(tmp_path):
    return (tmp_path / "auto.log").read_text(encoding="utf-8")


def test_auto_worker_skips_without_plan(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    _write_scan(tmp_path, "2099-12-31")  # entry_date != today -> no plan for today
    monkeypatch.setattr(services.subprocess, "run", _never_run)
    assert services.auto_worker() == 0
    assert "SKIP" in _auto_log(tmp_path)


def test_auto_worker_skips_when_worker_active(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    _write_scan(tmp_path, _et_today())
    monkeypatch.setattr(services, "worker_status", lambda: {"up": True, "detail": "active"})
    monkeypatch.setattr(services.subprocess, "run", _never_run)
    assert services.auto_worker() == 0
    assert "worker-already-active" in _auto_log(tmp_path)


def test_auto_worker_skips_when_tws_down(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    _write_scan(tmp_path, _et_today())
    monkeypatch.setattr(services, "worker_status", lambda: {"up": False, "detail": "idle"})
    monkeypatch.setattr(services, "port_up", lambda *a, **k: False)
    monkeypatch.setattr(services.subprocess, "run", _never_run)
    assert services.auto_worker() == 0
    assert "tws-down" in _auto_log(tmp_path)


def test_auto_worker_launches_when_ready(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    et = ZoneInfo("America/New_York")
    # Pin the clock to 09:20 ET so the launch path is deterministic no matter
    # when the suite runs (the real clock may be past the 16:00 close gate).
    fake_now = datetime(2027, 1, 4, 9, 20, tzinfo=et)

    class FakeDatetime:
        @classmethod
        def now(cls, tz=None):
            return fake_now.astimezone(tz) if tz else fake_now

    monkeypatch.setattr(services, "datetime", FakeDatetime)
    _write_scan(tmp_path, "2027-01-04")  # matches the fake "today"
    monkeypatch.setattr(services, "worker_status", lambda: {"up": False, "detail": "idle"})
    monkeypatch.setattr(services, "port_up", lambda *a, **k: True)
    monkeypatch.setenv("PAPER_DESK_ENABLE", "YES")
    monkeypatch.setenv("PAPER_DESK_ACCOUNT", "DU1234567")
    fake = _FakeSubprocessRun()
    monkeypatch.setattr(services.subprocess, "run", fake)
    assert services.auto_worker() == 0
    assert len(fake.calls) == 1
    cmd, _kwargs = fake.calls[0]
    assert cmd[:4] == [services._python(), "-B", "-m", "src.paper_desk"]
    assert "lp-prb-paper" in cmd
    assert "--session" in cmd and "2027-01-04" in cmd
    assert "--accept-experimental-losses" in cmd
    assert "LAUNCH" in _auto_log(tmp_path)


def test_auto_worker_skips_past_close(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    et = ZoneInfo("America/New_York")
    fake_now = datetime(2027, 1, 4, 16, 30, tzinfo=et)

    class FakeDatetime:
        @classmethod
        def now(cls, tz=None):
            return fake_now.astimezone(tz) if tz else fake_now

    monkeypatch.setattr(services, "datetime", FakeDatetime)
    _write_scan(tmp_path, "2027-01-04")  # matches the fake "today"
    monkeypatch.setattr(services, "worker_status", lambda: {"up": False, "detail": "idle"})
    monkeypatch.setattr(services, "port_up", lambda *a, **k: True)
    monkeypatch.setattr(services.subprocess, "run", _never_run)
    assert services.auto_worker() == 0
    assert "past-close" in _auto_log(tmp_path)


def test_auto_scan_skips_when_already_fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    at = datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds")
    (tmp_path / "lp-prb-scan.json").write_text(json.dumps({"at": at}), encoding="utf-8")
    monkeypatch.setattr(services.subprocess, "run", _never_run)
    assert services.auto_scan() == 0
    assert "scan-already-ran-today" in _auto_log(tmp_path)


def test_auto_scan_skips_when_bars_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    bars = tmp_path / "bars"
    bars.mkdir()
    (bars / "AAPL__daily.csv").write_text(
        "date,open,high,low,close,volume\n2020-01-01,1,2,3,4,5\n", encoding="utf-8")
    monkeypatch.setattr(services, "BARS", bars)
    monkeypatch.setattr(services.subprocess, "run", _never_run)
    assert services.auto_scan() == 0
    assert "bars-stale" in _auto_log(tmp_path)


def test_auto_scan_runs_when_ready(monkeypatch, tmp_path):
    monkeypatch.setattr(services, "STATE", tmp_path)
    bars = tmp_path / "bars"
    bars.mkdir()
    (bars / "AAPL__daily.csv").write_text(
        f"date,open,high,low,close,volume\n{_et_today()},1,2,3,4,5\n", encoding="utf-8")
    monkeypatch.setattr(services, "BARS", bars)
    fake = _FakeSubprocessRun()
    monkeypatch.setattr(services.subprocess, "run", fake)
    assert services.auto_scan() == 0
    assert len(fake.calls) == 1
    cmd, _kwargs = fake.calls[0]
    assert "lp-prb-scan" in cmd
    assert "RUN" in _auto_log(tmp_path)