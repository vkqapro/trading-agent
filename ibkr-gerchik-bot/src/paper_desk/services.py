"""Paper-desk service health + start/stop orchestration.

Stdlib only: the dashboard monitor imports ``services_health()`` on every
poll, so nothing here may import broker, config, worker or execution modules
(same rule as monitor.py), and no check may block for long.

``start`` / ``stop`` only manage services *this module started* (pid files
under ``runtime/paper_desk/services/``). TWS is shared with the market-data
collector and the rest of the trading stack: it is launched when missing but
never stopped here. The LP/PRB worker is deliberately manual per session;
``stop`` guides toward ``halt`` instead of killing anything.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
REPO = Path(__file__).resolve().parents[2]
STATE = REPO / "runtime" / "paper_desk"
SVC = STATE / "services"
BARS = REPO / "memory" / "bars"
RUNTIME = REPO / "memory" / "runtime"
COLLECTOR_LOCK = RUNTIME / "market_data_collector.lock"
TWS_PORT = 7497
MONITOR_PORT = 8558
TWS_EXE_DEFAULT = r"C:\Jts\tws.exe"
STILL_ACTIVE = 259
_QUERY_LIMITED = 0x1000
_NEW_CONSOLE = 0x00000010
_BARS_FRESH_HOURS = 96.0  # weekend/holiday-tolerant; the detail line carries the truth


# ---------------------------------------------------------------- health ----

def pid_alive(pid: int) -> bool:
    """Windows-safe liveness check (OpenProcess + GetExitCodeProcess).

    Never use ``os.kill(pid, 0)`` here: on Windows that calls
    TerminateProcess and would *kill* the process being probed.
    """
    if not pid or pid <= 0:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
    except (AttributeError, OSError):  # non-Windows: cannot verify, treat as dead
        return False
    handle = kernel32.OpenProcess(_QUERY_LIMITED, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def port_up(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _lock_pid(path: Path):
    """job_loop_lock files hold ``PID|ISO timestamp``; return the PID or None."""
    try:
        return int(path.read_text(encoding="utf-8").split("|", 1)[0].strip())
    except (OSError, ValueError):
        return None


def tws_status() -> dict:
    up = port_up(TWS_PORT)
    return {"up": up, "tone": "ok" if up else "bad",
            "detail": "listening on 7497" if up else "down — start TWS and log in (or run start_paper_desk)"}


def collector_status() -> dict:
    pid = _lock_pid(COLLECTOR_LOCK)
    if pid is not None and pid_alive(pid):
        return {"up": True, "tone": "ok", "pid": pid, "detail": f"running (pid {pid})"}
    if pid is None:
        return {"up": False, "tone": "bad", "detail": "not running — bars will go stale"}
    return {"up": False, "tone": "bad", "pid": pid, "detail": f"lock pid {pid} is dead — restart the collector"}


def bars_status() -> dict:
    try:
        files = list(BARS.glob("*__daily.csv"))
    except OSError as exc:
        return {"up": False, "tone": "bad", "detail": f"unreadable: {exc}"}
    if not files:
        return {"up": False, "tone": "bad", "detail": "no daily bar files"}
    newest = max(files, key=lambda p: p.stat().st_mtime)
    mtime = datetime.fromtimestamp(newest.stat().st_mtime)
    latest = ""
    try:
        tail = newest.read_text(encoding="utf-8").splitlines()
        if len(tail) > 1:
            latest = tail[-1].split(",", 1)[0]
    except (OSError, IndexError):
        pass
    age_hours = (datetime.now() - mtime).total_seconds() / 3600.0
    fresh = age_hours <= _BARS_FRESH_HOURS
    return {"up": fresh, "tone": "ok" if fresh else "bad", "latest": latest,
            "detail": f"through {latest or '?'} · updated {mtime:%m-%d %H:%M}"}


def _human_age(seconds: float) -> str:
    if seconds < 3600:
        return f"{max(seconds, 0) / 60:.0f}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def worker_status() -> dict:
    try:
        data = json.loads((STATE / "lp-prb.json").read_text(encoding="utf-8"))
        age = (datetime.now().astimezone() - datetime.fromisoformat(data["at"])).total_seconds()
    except (OSError, ValueError, KeyError, TypeError):
        return {"up": False, "tone": "idle", "detail": "not running · started manually per session"}
    if 0 <= age < 120:
        return {"up": True, "tone": "ok", "detail": f"active · report {age:.0f}s ago"}
    return {"up": False, "tone": "idle", "detail": f"idle · last report {_human_age(age)} ago"}


def scan_status() -> dict:
    try:
        data = json.loads((STATE / "lp-prb-scan.json").read_text(encoding="utf-8"))
        return {"up": True, "tone": "ok",
                "detail": (f"{data.get('scan_date')} → entry {data.get('entry_date')} · "
                           f"{data.get('planned')} planned")}
    except (OSError, ValueError, KeyError, TypeError):
        return {"up": False, "tone": "idle", "detail": "no scan yet"}


def services_health() -> dict:
    """One cheap, fully defensive health snapshot (dashboard poll path)."""
    return {
        "tws": tws_status(),
        "collector": collector_status(),
        "bars": bars_status(),
        "monitor": {"up": True, "tone": "ok", "detail": "serving this page"},
        "worker": worker_status(),
        "scan": scan_status(),
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


# ------------------------------------------------------------- start/stop ----

def _python() -> str:
    return sys.executable or "python"


def _pid_path(name: str) -> Path:
    return SVC / f"{name}.pid"


def _write_pid(name: str, pid: int, hint: str) -> None:
    SVC.mkdir(parents=True, exist_ok=True)
    _pid_path(name).write_text(json.dumps(
        {"pid": pid, "hint": hint,
         "started": datetime.now().astimezone().isoformat(timespec="seconds")}),
        encoding="utf-8")


def _read_pid(name: str):
    try:
        return json.loads(_pid_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cmdline_of(pid: int) -> str:
    """Identity check before killing (pid-reuse guard). CLI path only."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
            capture_output=True, text=True, timeout=20)
        return (out.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _scan_is_fresh() -> bool:
    """True when tonight's/today's scan already exists (ET calendar day)."""
    try:
        data = json.loads((STATE / "lp-prb-scan.json").read_text(encoding="utf-8"))
        at = datetime.fromisoformat(data["at"])
        return at.astimezone(ET).date() == datetime.now(ET).date()
    except (OSError, ValueError, KeyError, TypeError):
        return False


def start_services(run_scan: bool = True) -> list:
    """Bring up every paper-desk dependency. Already-running services are
    reused, never duplicated. Returns human-readable action lines."""
    actions: list = []

    # 1. TWS — shared dependency: launched if missing, never stopped here.
    if port_up(TWS_PORT, timeout=0.6):
        actions.append("TWS       : already listening on 7497 — reusing (never stopped by stop_paper_desk)")
    else:
        exe = Path(os.environ.get("PAPER_DESK_TWS_EXE", TWS_EXE_DEFAULT))
        if not exe.exists():
            actions.append(f"TWS       : {exe} not found — start TWS manually, then re-run")
        else:
            subprocess.Popen([str(exe)], cwd=str(exe.parent))
            actions.append("TWS       : launched — LOG IN to the paper account; waiting for 7497 …")
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline and not port_up(TWS_PORT, timeout=1.0):
                time.sleep(2)
            actions.append("TWS       : port 7497 UP" if port_up(TWS_PORT)
                           else "TWS       : still down after 240s — continuing (dashboard works; collector/worker need TWS)")

    # 2. Market-data collector — keeps memory/bars fresh for the nightly scan.
    col = collector_status()
    if col["up"]:
        actions.append(f"Collector : already running ({col['detail']}) — reusing")
    else:
        proc = subprocess.Popen(
            [_python(), "-B", "-m", "src.main", "--job", "market_data", "--client-id", "17"],
            cwd=str(REPO), creationflags=_NEW_CONSOLE)
        _write_pid("collector", proc.pid, "src.main --job market_data")
        actions.append(f"Collector : started in a new window (pid {proc.pid}) — bars refresh begins")

    # 3. Dashboard monitor (read-only; port 8558 hardcoded in __main__ serve).
    if port_up(MONITOR_PORT, timeout=0.6):
        actions.append("Monitor   : already serving on 8558 — reusing (not tracked; stop_paper_desk leaves it alone)")
    else:
        proc = subprocess.Popen(
            [_python(), "-B", "-m", "src.paper_desk", "serve"],
            cwd=str(REPO), creationflags=_NEW_CONSOLE)
        _write_pid("monitor", proc.pid, "src.paper_desk serve")
        time.sleep(2.5)
        actions.append("Monitor   : started in a new window — http://127.0.0.1:8558/"
                       if port_up(MONITOR_PORT, timeout=1.0)
                       else f"Monitor   : started (pid {proc.pid}) — check its window for errors")

    # 4. Nightly scan — idempotent (CAS-guarded); skipped when today's exists.
    if not run_scan:
        actions.append("Scan      : skipped (--no-scan)")
    elif _scan_is_fresh():
        actions.append("Scan      : today's scan already exists — skipping (force: python -m src.paper_desk lp-prb-scan)")
    else:
        subprocess.Popen(["cmd", "/k", _python(), "-B", "-m", "src.paper_desk", "lp-prb-scan"],
                         cwd=str(REPO), creationflags=_NEW_CONSOLE)
        actions.append("Scan      : running in a separate window — plans appear on the dashboard when done")
    return actions


def stop_services() -> list:
    """Stop ONLY what start_services started (pid-file tracked, identity
    verified). TWS and the LP/PRB worker are never killed here."""
    notes: list = []
    for name, hint in (("monitor", "src.paper_desk"), ("collector", "market_data")):
        label = name.capitalize()
        rec = _read_pid(name)
        if rec is None:
            notes.append(f"{label:9}: not started by start_paper_desk — left running")
            continue
        pid = int(rec.get("pid") or 0)
        if not pid_alive(pid):
            notes.append(f"{label:9}: pid {pid} already gone — cleaned up")
            _pid_path(name).unlink(missing_ok=True)
            continue
        cmdline = _cmdline_of(pid)
        if hint not in cmdline:
            notes.append(f"{label:9}: pid {pid} no longer matches '{hint}' (reused?) — NOT killed; "
                         f"remove {_pid_path(name).name} manually if it is stale")
            continue
        os.kill(pid, signal.SIGTERM)
        time.sleep(1.0)
        notes.append(f"{label:9}: stopped (pid {pid})")
        _pid_path(name).unlink(missing_ok=True)
    notes.append("TWS      : left running — shared with the collector and other tools; close it manually if you want")
    notes.append("Worker   : if an LP/PRB session is running, stop it with `python -m src.paper_desk halt` "
                 "— never kill it mid-session")
    return notes


def status_table() -> list:
    health = services_health()
    marks = {"ok": "[UP]  ", "bad": "[DOWN]", "idle": "[idle]"}
    rows = []
    for key, label in (("tws", "TWS (7497)"), ("collector", "Collector"), ("bars", "Bar data"),
                       ("monitor", "Dashboard"), ("worker", "LP/PRB worker"), ("scan", "Nightly scan")):
        s = health[key]
        rows.append(f"{marks[s['tone']]} {label:15} {s['detail']}")
    return rows


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        for row in status_table():
            print(row)
        return 0
    if cmd == "start":
        print("=== Paper Desk · starting services ===")
        for line in start_services(run_scan="--no-scan" not in argv):
            print(line)
        print("\nDashboard: http://127.0.0.1:8558/")
        return 0
    if cmd == "stop":
        print("=== Paper Desk · stopping services started by start_paper_desk ===")
        for line in stop_services():
            print(line)
        return 0
    print("usage: python -m src.paper_desk.services [status|start|stop] [--no-scan]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())