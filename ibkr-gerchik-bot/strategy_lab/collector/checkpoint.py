from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ResearchCheckpoint:
    """Atomic, standalone checkpoint state for resumable historical collection."""
    def __init__(self, root: Path) -> None:
        self.root = root / "checkpoints"
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, job_id: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in job_id)
        return self.root / f"{safe}.json"

    def read(self, job_id: str) -> dict[str, Any]:
        path = self.path(job_id)
        if not path.exists():
            return {"job_id": job_id, "status": "NEW", "completed_chunks": [], "requests": 0}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"job_id": job_id, "status": "CORRUPTED", "completed_chunks": [], "requests": 0}

    def write(self, job_id: str, value: dict[str, Any]) -> dict[str, Any]:
        path = self.path(job_id)
        payload = {**value, "job_id": job_id, "updated_at": datetime.now(timezone.utc).isoformat()}
        temp = path.with_suffix(f".{id(payload)}.tmp")
        temp.write_text(json.dumps(payload, sort_keys=True, default=str, indent=2), encoding="utf-8")
        temp.replace(path)
        return payload

