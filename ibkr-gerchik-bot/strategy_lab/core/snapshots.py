"""Content-addressed immutable OHLCV snapshots for reproducible research."""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from uuid import uuid4

import pandas as pd

from .data import HistoricalDataset
from .models import StrategyLabError
from .research_cache import DEFAULT_ROOT, canonical_bytes, canonical_frame


class DatasetSnapshotStore:
    def __init__(self, root: Path | str = DEFAULT_ROOT) -> None:
        self.root = Path(root) / "frozen"; self.objects = self.root / "objects"; self.manifests = self.root / "snapshots"
        self.objects.mkdir(parents=True, exist_ok=True); self.manifests.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _lock(self, key: str) -> Iterator[None]:
        path = self.root / f".{key}.lock"; deadline = time.monotonic() + 5; fd = None
        while fd is None:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                # A competing creator may release the lock between the failed
                # exclusive create and the existence check. Treat that race as
                # ordinary contention and retry until the bounded deadline.
                if time.monotonic() >= deadline: raise StrategyLabError("SNAPSHOT_LOCK_TIMEOUT")
                time.sleep(0.01)
            except PermissionError:
                # Windows can report a transient sharing/ACL error while a
                # competing creator owns the same lock path. Retain the
                # bounded retry semantics rather than converting contention
                # into an apparent corruption failure.
                if time.monotonic() >= deadline: raise StrategyLabError("SNAPSHOT_LOCK_TIMEOUT")
                time.sleep(0.01)
        try: yield
        finally: os.close(fd); path.unlink(missing_ok=True)

    def create(self, datasets: Mapping[str, HistoricalDataset], *, contracts: Mapping[str, dict[str, Any]] | None = None,
               last_completed_session: str | None = None, benchmark_symbol: str | None = None) -> dict[str, Any]:
        if not datasets: raise StrategyLabError("SNAPSHOT_DATA_REQUIRED")
        entries = []
        object_payloads: dict[str, bytes] = {}
        for symbol in sorted(datasets):
            dataset = datasets[symbol]; content = canonical_bytes(dataset.frame); digest = hashlib.sha256(content).hexdigest()
            object_payloads[digest] = content
            entries.append({"symbol": symbol, "timeframe": dataset.timeframe, "content_hash": digest,
                            "bars": len(dataset.frame), "start": pd.Timestamp(dataset.frame["date"].iloc[0]).isoformat(),
                            "end": pd.Timestamp(dataset.frame["date"].iloc[-1]).isoformat(),
                            "provider": dataset.provenance.get("source"), "contract": (contracts or {}).get(symbol),
                            "exchange": ((contracts or {}).get(symbol) or {}).get("exchange"), "timezone": dataset.provenance.get("timezone"),
                            "rth_policy": dataset.provenance.get("session_policy"), "adjustment_policy": dataset.provenance.get("adjustment_policy"),
                            "provider_request": dataset.provenance.get("request") or dataset.provenance.get("request_fingerprint"),
                            "source_manifest_version": dataset.provenance.get("schema_version", 1),
                            "source_provenance": dataset.provenance,
                            "role": "BENCHMARK" if symbol == benchmark_symbol else "DATA"})
        identity = {"schema_version": 1, "entries": entries, "last_completed_session": last_completed_session,
                    "selection_policy": "VALIDATED_PER_SYMBOL_COVERAGE_WITH_EXPLICIT_BOUNDS",
                    "common_first_timestamp": max(item["start"] for item in entries),
                    "common_last_timestamp": min(item["end"] for item in entries),
                    "total_bars": sum(int(item["bars"]) for item in entries)}
        identity_raw = json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str).encode()
        manifest_hash = hashlib.sha256(identity_raw).hexdigest(); snapshot_id = f"SNAP-{manifest_hash[:24]}"
        manifest_path = self.manifests / f"{snapshot_id}.json"
        with self._lock(snapshot_id):
            for digest, content in object_payloads.items():
                target = self.objects / f"{digest}.csv"
                if target.exists():
                    if hashlib.sha256(target.read_bytes()).hexdigest() != digest: raise StrategyLabError("SNAPSHOT_OBJECT_CORRUPTED")
                    continue
                temp = target.with_name(f"{target.name}.{uuid4().hex}.tmp"); temp.write_bytes(content); os.replace(temp, target)
            if not manifest_path.exists():
                manifest = {**identity, "snapshot_id": snapshot_id, "manifest_hash": manifest_hash,
                            "data_as_of": datetime.now(timezone.utc).isoformat(), "created_at": datetime.now(timezone.utc).isoformat(),
                            "storage_location": str(manifest_path), "immutable": True}
                temp = manifest_path.with_name(f"{manifest_path.name}.{uuid4().hex}.tmp")
                temp.write_text(json.dumps(manifest, sort_keys=True, default=str), encoding="utf-8"); os.replace(temp, manifest_path)
        return self.get(snapshot_id)

    def get(self, snapshot_id: str) -> dict[str, Any]:
        path = self.manifests / f"{snapshot_id}.json"
        if not path.exists(): raise StrategyLabError("SNAPSHOT_NOT_FOUND")
        try: manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc: raise StrategyLabError("SNAPSHOT_CORRUPTED") from exc
        identity_keys = ("schema_version", "entries", "last_completed_session", "selection_policy",
                         "common_first_timestamp", "common_last_timestamp", "total_bars")
        identity = {key: manifest.get(key) for key in identity_keys}
        expected_manifest_hash = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
        if manifest.get("snapshot_id") != snapshot_id or manifest.get("manifest_hash") != expected_manifest_hash:
            raise StrategyLabError("SNAPSHOT_CORRUPTED")
        for entry in manifest.get("entries", []):
            target = self.objects / f"{entry['content_hash']}.csv"
            if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != entry["content_hash"]:
                raise StrategyLabError("SNAPSHOT_CORRUPTED")
        return manifest

    def load(self, snapshot_id: str, symbol: str) -> HistoricalDataset:
        manifest = self.get(snapshot_id); selected = symbol.upper()
        entry = next((item for item in manifest["entries"] if item["symbol"].upper() == selected), None)
        if entry is None: raise StrategyLabError(f"SNAPSHOT_SYMBOL_NOT_FOUND: {selected}")
        frame = canonical_frame(pd.read_csv(self.objects / f"{entry['content_hash']}.csv"))
        return HistoricalDataset(selected, entry["timeframe"], frame, entry["content_hash"], ["FROZEN_IMMUTABLE_SNAPSHOT"],
                                 {"source": "IMMUTABLE_RESEARCH_SNAPSHOT", "snapshot_id": snapshot_id, "content_hash": entry["content_hash"],
                                  "start": entry["start"], "end": entry["end"], "adjustment_policy": entry.get("adjustment_policy"),
                                  "session_policy": entry.get("rth_policy"), "timezone": entry.get("timezone"), "validation_status": "VALIDATED"})

    def list(self) -> list[dict[str, Any]]:
        result = []
        for path in sorted(self.manifests.glob("SNAP-*.json"), reverse=True):
            try: result.append(self.get(path.stem))
            except StrategyLabError: result.append({"snapshot_id": path.stem, "status": "CORRUPTED"})
        return result

    def disk_usage(self) -> int:
        return sum(path.stat().st_size for path in self.root.rglob("*") if path.is_file())
