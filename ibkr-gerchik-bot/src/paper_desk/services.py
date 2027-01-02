"""Paper-desk service health + start/stop orchestration.

Stdlib only: the dashboard monitor imports ``services_health()`` on every
poll, so nothing here may import broker, config, worker or execution modules
(same rule as monitor.py), and no check may block for long.

``start`` / ``stop`` only manage services *this module started* (pid files
under ``runtime/paper_desk/services/``). TWS is shared with the market-data
collector and the rest of the trading stack: it is launched when missing but
never stopped here. ``stop`` guides toward ``halt`` instead of killing the
worker.

``auto-worker`` / ``auto-scan`` are the Windows Task Scheduler entry points
that make the desk autonomous: each re-checks every readiness gate on every
trigger and fails closed (skip, never a forced launch), logging each decision
to ``runtime/paper_desk/auto.log``.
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
        return {"up": False, "tone": "idle", "detail": "not running · scheduler auto-launches on trading days"}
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


# ------------------------------------------------------------ autonomy mode ----
# Windows Task Scheduler entry points (see scripts/install_paper_desk_tasks.ps1).
# Each subcommand is idempotent and fails CLOSED: it skips (exit 0) unless every
# readiness gate passes, so a repeated trigger can never double-launch the worker
# or scan a stale bar cache. Every decision is appended to runtime/paper_desk/
# auto.log as the audit trail. Nothing here imports broker/config/worker modules
# (stdlib-only rule): the worker and scan run as child processes.


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _log_auto(name: str, lines: list) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(ET).isoformat(timespec="seconds")
        with open(STATE / "auto.log", "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {name}: " + " | ".join(lines) + "\n")
    except OSError:
        pass


def _load_user_env(name: str):
    """Read a User-scope env var from the registry (where ``setx`` writes it).

    Task Scheduler can run a task with a stale session environment captured
    before ``setx``, so the paper-execution vars are read from the live registry
    value instead of relying on inheritance. The account id is never hardcoded
    or written to disk by this module.
    """
    try:
        import winreg
    except ImportError:  # non-Windows
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
        return str(value).strip() if value is not None else None
    except OSError:
        return None


def _ensure_paper_env() -> list:
    notes = []
    for name in ("PAPER_DESK_ENABLE", "PAPER_DESK_ACCOUNT"):
        if os.environ.get(name):
            notes.append(f"{name}: inherited from environment")
            continue
        value = _load_user_env(name)
        if value:
            os.environ[name] = value
            notes.append(f"{name}: loaded from User-scope registry")
        else:
            notes.append(f"{name}: MISSING — worker will Blocked on permissions")
    return notes


def auto_worker() -> int:
    """Readiness-gated launch of the LP/PRB worker (Task Scheduler entry).

    Skips (exit 0) unless: today is a planned session (the scan's entry_date),
    no worker is already active, the TWS paper gateway is up, and the close has
    not passed. On success the worker runs in the FOREGROUND (it self-exits at
    the close); the task's IgnoreNew policy then blocks duplicate launches for
    the rest of the entry window.
    """
    notes = []
    today = datetime.now(ET).date().isoformat()
    scan = _read_json(STATE / "lp-prb-scan.json")
    entry_date = (scan or {}).get("entry_date")
    if entry_date != today:
        notes.append(f"SKIP no-plan-for-today: scan entry_date={entry_date!r}, today={today}")
        _log_auto("worker", notes)
        return 0
    ws = worker_status()
    if ws["up"]:
        notes.append(f"SKIP worker-already-active: {ws['detail']}")
        _log_auto("worker", notes)
        return 0
    if not port_up(TWS_PORT, timeout=1.0):
        notes.append("SKIP tws-down: port 7497 not reachable — log in to TWS first")
        _log_auto("worker", notes)
        return 0
    now = datetime.now(ET)
    if now.hour >= 16:
        notes.append("SKIP past-close: after 16:00 ET")
        _log_auto("worker", notes)
        return 0
    notes.extend(_ensure_paper_env())
    notes.append(f"LAUNCH session={today} (foreground; self-exits at close)")
    _log_auto("worker", notes)
    cmd = [_python(), "-B", "-m", "src.paper_desk", "lp-prb-paper",
           "--session", today, "--accept-experimental-losses"]
    worker_log = STATE / "worker-autostart.log"
    worker_log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(worker_log, "a", encoding="utf-8") as log:
            log.write(f"\n=== {now.isoformat(timespec='seconds')} auto-worker launch ===\n")
            log.flush()
            rc = subprocess.run(cmd, cwd=str(REPO), stdout=log,
                                stderr=subprocess.STDOUT,
                                env={**os.environ, "PYTHONUNBUFFERED": "1"}).returncode
    except OSError as exc:
        _log_auto("worker", [f"LAUNCH-ERROR {type(exc).__name__}: {exc}"])
        return 2
    _log_auto("worker", [f"worker-exited rc={rc}"])
    return rc


def auto_scan() -> int:
    """Readiness-gated nightly plan scan (Task Scheduler entry).

    Skips when today's scan already exists, or when the bar cache has not been
    refreshed through today yet (the collector may still be downloading); the
    repeating trigger retries until the bars are fresh. Runs the scan in the
    FOREGROUND when ready.
    """
    notes = []
    today = datetime.now(ET).date().isoformat()
    if _scan_is_fresh():
        notes.append("SKIP scan-already-ran-today")
        _log_auto("scan", notes)
        return 0
    bars = bars_status()
    latest = bars.get("latest") or ""
    if not latest or latest < today:
        notes.append(f"SKIP bars-stale: latest={latest or 'none'}, need >= {today}")
        _log_auto("scan", notes)
        return 0
    notes.append(f"RUN bars-through={latest}")
    _log_auto("scan", notes)
    cmd = [_python(), "-B", "-m", "src.paper_desk", "lp-prb-scan"]
    scan_log = STATE / "scan-autostart.log"
    scan_log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(scan_log, "a", encoding="utf-8") as log:
            log.write(f"\n=== {datetime.now(ET).isoformat(timespec='seconds')} auto-scan ===\n")
            log.flush()
            rc = subprocess.run(cmd, cwd=str(REPO), stdout=log,
                                stderr=subprocess.STDOUT,
                                env={**os.environ, "PYTHONUNBUFFERED": "1"}).returncode
    except OSError as exc:
        _log_auto("scan", [f"RUN-ERROR {type(exc).__name__}: {exc}"])
        return 2
    _log_auto("scan", [f"scan-exited rc={rc}"])
    return rc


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
    if cmd == "auto-worker":
        return auto_worker()
    if cmd == "auto-scan":
        return auto_scan()
    print("usage: python -m src.paper_desk.services "
          "[status|start|stop|auto-worker|auto-scan] [--no-scan]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())