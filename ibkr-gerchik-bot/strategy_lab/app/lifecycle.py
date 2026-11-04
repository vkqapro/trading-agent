from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class StrategyLabLifecycle:
    def __init__(self, runtime_root: Path, port: int) -> None:
        self.runtime_root = runtime_root
        self.port = port
        self.pid_path = runtime_root / "strategy_lab.pid"
        self.health_path = runtime_root / "health.json"

    def start(self) -> None:
        if self.pid_path.exists():
            try:
                existing = int(self.pid_path.read_text(encoding="utf-8").strip())
                if existing != os.getpid() and _pid_exists(existing):
                    raise RuntimeError(f"STRATEGY_LAB_ALREADY_RUNNING:{existing}")
            except ValueError:
                pass
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self.pid_path.write_text(str(os.getpid()), encoding="utf-8")
        self.heartbeat("STARTING")

    def heartbeat(self, state: str = "READY") -> None:
        self.health_path.write_text(json.dumps({
            "application": "strategy_lab",
            "state": state,
            "pid": os.getpid(),
            "port": self.port,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "production_interaction": False,
        }, sort_keys=True, indent=2), encoding="utf-8")

    def stop(self) -> None:
        self.heartbeat("STOPPED")
        if self.pid_path.exists() and self.pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            self.pid_path.unlink(missing_ok=True)


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False
    return True

