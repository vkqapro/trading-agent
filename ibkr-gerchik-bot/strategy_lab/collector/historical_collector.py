from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from strategy_lab.core.research_cache import ResearchCache, canonical_frame
from strategy_lab.core.snapshots import DatasetSnapshotStore
from strategy_lab.core.data import HistoricalDataset

from .ibkr_client import HistoricalDataClient
from .checkpoint import ResearchCheckpoint
from .pacing import ResearchPacing


class HistoricalCollector:
    """Standalone research collector with exactly one active request."""
    def __init__(self, client: HistoricalDataClient, data_root: Path, *, interval_seconds: float = 30.0, max_queue_size: int = 20) -> None:
        self.client = client
        self.cache = ResearchCache(data_root)
        self.snapshots = DatasetSnapshotStore(data_root)
        self.pacing = ResearchPacing(interval_seconds, data_root / "request-audit.log")
        self.checkpoints = ResearchCheckpoint(data_root)
        self.max_queue_size = max_queue_size
        self._cancelled = False
        self._active = False
        self._queue: list[dict[str, Any]] = []

    def cancel(self) -> None:
        self._cancelled = True

    def status(self) -> dict[str, Any]:
        return {"active": self._active, "queued": len(self._queue), "max_active": 1, "max_queue": self.max_queue_size, "last_request_count": sum(int(self.checkpoints.read(item.get("job_id", "" )).get("requests", 0)) for item in self._queue if item.get("job_id"))}

    def enqueue(self, job: dict[str, Any]) -> str:
        if len(self._queue) >= self.max_queue_size:
            raise RuntimeError("RESEARCH_HISTORICAL_QUEUE_FULL")
        required = {"job_id", "symbol", "end"}
        if not required.issubset(job):
            raise ValueError("RESEARCH_JOB_FIELDS_REQUIRED")
        self._queue.append(dict(job))
        return str(job["job_id"])

    @staticmethod
    def _chunks(start: str, end: str, max_days: int = 365) -> list[tuple[str, str]]:
        first, last = pd.Timestamp(start), pd.Timestamp(end)
        if first >= last:
            raise ValueError("RESEARCH_DATE_RANGE_INVALID")
        result = []
        cursor = first
        while cursor < last:
            chunk_end = min(last, cursor + pd.Timedelta(days=max_days - 1))
            result.append((cursor.isoformat(), chunk_end.isoformat()))
            cursor = chunk_end + pd.Timedelta(days=1)
        return result

    def collect_range(self, symbol: str, *, start: str, end: str, job_id: str | None = None, use_rth: bool = True) -> dict[str, Any]:
        """Collect bounded 1D chunks with checkpoint/resume and no retries."""
        job_id = job_id or f"{symbol.upper()}-{start}-{end}"
        checkpoint = self.checkpoints.read(job_id)
        chunks = self._chunks(start, end)
        completed = set(checkpoint.get("completed_chunks", []))
        self._active = True
        self._cancelled = False
        frames: list[pd.DataFrame] = []
        requests = int(checkpoint.get("requests", 0))
        try:
            self.client.connect()
            for chunk_start, chunk_end in chunks:
                key = f"{chunk_start}:{chunk_end}"
                if key in completed:
                    continue
                if self._cancelled:
                    self.checkpoints.write(job_id, {"status": "CANCELLED", "completed_chunks": sorted(completed), "requests": requests})
                    raise RuntimeError("RESEARCH_COLLECTION_CANCELLED")
                self.pacing.before_request()
                try:
                    request_end = pd.Timestamp(chunk_end).strftime("%Y%m%d 23:59:59 US/Eastern")
                    raw = self.client.historical_bars(self.client.resolve_contract(symbol), end=request_end, duration="365 D", bar_size="1 day", use_rth=use_rth)
                    frame = canonical_frame(raw)
                    self.pacing.after_request()
                except Exception as exc:
                    self.pacing.after_request(str(exc))
                    self.checkpoints.write(job_id, {"status": "FAILED", "completed_chunks": sorted(completed), "requests": requests, "error": str(exc)})
                    raise
                frames.append(frame); completed.add(key); requests += 1
                self.checkpoints.write(job_id, {"status": "RUNNING", "completed_chunks": sorted(completed), "requests": requests, "total_chunks": len(chunks)})
            if not frames:
                raise RuntimeError("RESEARCH_CHECKPOINT_ALREADY_COMPLETE")
            merged = canonical_frame(pd.concat(frames, ignore_index=True))
            manifest = self.cache.merge(symbol.upper(), "1D", merged, provenance={"provider": "IBKR_TWS_RESEARCH_CLIENT", "request": {"start": start, "end": end, "use_rth": use_rth}, "request_count": requests}, last_completed_session=end[:10])
            self.checkpoints.write(job_id, {"status": "COMPLETED", "completed_chunks": sorted(completed), "requests": requests, "total_chunks": len(chunks), "manifest_fingerprint": manifest["fingerprint"]})
            return {"status": "COMPLETED", "job_id": job_id, "requests": requests, "chunks": len(chunks), "manifest": manifest}
        finally:
            self.client.disconnect()
            self._active = False

    def collect_one(self, symbol: str, *, end: str, duration: str = "1 Y", bar_size: str = "1 day", use_rth: bool = True) -> dict[str, Any]:
        if self._cancelled:
            raise RuntimeError("RESEARCH_COLLECTION_CANCELLED")
        self.client.connect()
        try:
            contract = self.client.resolve_contract(symbol)
            self.pacing.before_request()
            try:
                frame = canonical_frame(self.client.historical_bars(contract, end=end, duration=duration, bar_size=bar_size, use_rth=use_rth))
                self.pacing.after_request()
            except Exception as exc:
                self.pacing.after_request(str(exc))
                raise
            provenance = {"provider": "IBKR_TWS_RESEARCH_CLIENT", "contract": asdict(contract), "request": {"symbol": symbol.upper(), "duration": duration, "bar_size": bar_size, "end": end, "use_rth": use_rth}, "retrieved_at": datetime.now(timezone.utc).isoformat(), "request_count": 1}
            manifest = self.cache.merge(symbol.upper(), "1D", frame, provenance=provenance, last_completed_session=str(frame["date"].iloc[-1])[:10])
            dataset = HistoricalDataset(symbol.upper(), "1D", frame, manifest["fingerprint"], [], {"source": "IBKR_TWS_RESEARCH_CLIENT", "schema_version": 1, "request": provenance["request"], "session_policy": "RTH", "adjustment_policy": "IBKR_SOURCE_AS_RETURNED", "timezone": "UTC_STORAGE"})
            snapshot = self.snapshots.create({symbol.upper(): dataset}, contracts={symbol.upper(): asdict(contract)}, last_completed_session=manifest.get("last_completed_session"))
            return {"status": "COMPLETED_ONE_REQUEST", "request_count": 1, "contract": asdict(contract), "manifest": manifest, "snapshot": snapshot, "bars": len(frame), "start": str(frame["date"].iloc[0]), "end": str(frame["date"].iloc[-1])}
        finally:
            self.client.disconnect()
