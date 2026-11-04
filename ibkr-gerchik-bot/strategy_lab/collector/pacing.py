from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class PacingEvent:
    at: str
    event: str
    detail: str = ""


class ResearchPacing:
    """Local conservative pacing only; it never observes production state."""
    def __init__(self, interval_seconds: float, audit_path: Path, cooldown_seconds: float = 60.0) -> None:
        if interval_seconds < 30:
            raise ValueError("RESEARCH_PACING_INTERVAL_TOO_SHORT")
        self.interval = float(interval_seconds)
        self.cooldown = float(cooldown_seconds)
        self.audit_path = audit_path
        self.last_request = 0.0
        self.blocked_until = 0.0

    def before_request(self) -> None:
        now = time.monotonic()
        delay = max(self.last_request + self.interval - now, self.blocked_until - now, 0.0)
        if delay:
            time.sleep(delay)
        self._audit("REQUEST_SLOT", "local pacing slot granted")

    def after_request(self, error: str | None = None) -> None:
        self.last_request = time.monotonic()
        if error:
            self.blocked_until = self.last_request + self.cooldown
        self._audit("REQUEST_FAILED" if error else "REQUEST_COMPLETED", error or "")

    def _audit(self, event: str, detail: str) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now(timezone.utc).isoformat()}\t{event}\t{detail}\n")

