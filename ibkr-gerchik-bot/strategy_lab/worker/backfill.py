from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from strategy_lab.app.config import StrategyLabConfig
from strategy_lab.collector.historical_collector import HistoricalCollector
from strategy_lab.collector.ibkr_client import IBKRHistoricalClient
from strategy_lab.core.data import HistoricalDataset
from strategy_lab.core.research_cache import ResearchCache, canonical_frame
from strategy_lab.core.snapshots import DatasetSnapshotStore
from strategy_lab.core.universe import normalize_stock_symbol


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BackfillJob:
    def __init__(self, root: Path, job_id: str, symbols: list[str] | None = None):
        self.root = root
        self.jobs = root / "backfill_jobs"
        self.jobs.mkdir(parents=True, exist_ok=True)
        self.path = self.jobs / f"{job_id}.json"
        self.lock = self.jobs / f"{job_id}.worker.lock"
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            values = [normalize_stock_symbol(item) for item in (symbols or [])]
            values = list(dict.fromkeys(values))
            self.state = {"job_id": job_id, "status": "NEW", "created_at": now(), "symbols": values,
                          "completed": [], "pending": values, "failed": [], "results": {}, "request_count": 0,
                          "current_symbol": None, "last_request_at": None, "recent_errors": [], "resume_available": True,
                          "pacing": {"concurrent_requests": 1, "minimum_interval_seconds": 30, "automatic_retry": False}}

    def save(self, **changes):
        self.state.update(changes); self.state["updated_at"] = now()
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.state, sort_keys=True, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def acquire(self):
        try:
            fd = os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps({"pid": os.getpid(), "created_at": now()}).encode())
            os.close(fd)
            return True
        except FileExistsError:
            return False

    def release(self):
        self.lock.unlink(missing_ok=True)


def manifest(root: Path) -> dict:
    path = root / "universe" / "stock-universe-v1.7.2.json"
    if not path.exists():
        raise RuntimeError("BLOCKED_UNIVERSE_SOURCE: V1.7.2 manifest is missing")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not payload.get("confirmed") or payload.get("manifest_version") != "v1.7.2":
        raise RuntimeError("BLOCKED_UNIVERSE_SOURCE: manifest is not confirmed V1.7.2")
    records = payload.get("records") or []
    if not records or payload.get("counts", {}).get("total_unique_instruments") != len(records):
        raise RuntimeError("BLOCKED_UNIVERSE_SOURCE: manifest count mismatch")
    return payload


def run(job_id: str, *, resume: bool = False):
    config = StrategyLabConfig.from_env()
    if config.ibkr_client_id != 101 or config.historical_enabled is not True:
        raise RuntimeError("RESEARCH_WORKER_REQUIRES_EXPLICIT_HISTORICAL_ENABLEMENT_AND_CLIENT_101")
    mf = manifest(config.data_root)
    if not mf.get("confirmed"):
        raise RuntimeError("BLOCKED_UNIVERSE_SOURCE: independent authoritative universe export is required")
    symbols = [normalize_stock_symbol(str(item["symbol"])) for item in mf["records"]]
    job = BackfillJob(config.data_root, job_id, symbols)
    if job.state.get("status") == "PAUSED_PROVIDER_LIMIT" and not resume:
        raise RuntimeError("PAUSED_PROVIDER_LIMIT_REQUIRES_EXPLICIT_RESUME")
    if not job.acquire():
        raise RuntimeError("BACKFILL_WORKER_ALREADY_RUNNING")
    job.save(status="RUNNING", manifest_hash=mf["content_hash"], manifest_path=str(config.data_root / "universe" / "stock-universe-v1.7.2.json"))
    client = IBKRHistoricalClient(config.ibkr_host, config.ibkr_port, 101)
    collector = HistoricalCollector(client, config.data_root, interval_seconds=30)
    try:
        for symbol in symbols:
            if symbol in job.state.get("completed", []):
                continue
            job.save(current_symbol=symbol, status="RUNNING")
            try:
                result = collector.collect_range(symbol, start="2021-11-03", end="2026-11-03", job_id=f"{job_id}-{symbol}", use_rth=True)
                count = int(result.get("requests", 0)); job.state["request_count"] = int(job.state.get("request_count", 0)) + count
                job.state["results"][symbol] = {"status": "COMPLETED", "requests": count, "manifest": result.get("manifest", {})}
                job.state["completed"] = sorted(set(job.state.get("completed", [])) | {symbol})
                job.state["pending"] = [item for item in symbols if item not in job.state["completed"]]
                job.save(current_symbol=None, status="RUNNING")
            except Exception as exc:
                text = str(exc)
                job.state["recent_errors"] = ([{"symbol": symbol, "at": now(), "error": text}] + job.state.get("recent_errors", []))[:20]
                job.state["failed"] = sorted(set(job.state.get("failed", [])) | {symbol})
                lowered = text.lower()
                state = "PAUSED_PROVIDER_LIMIT" if any(token in lowered for token in ("pacing", "historical data request pacing", "error 162")) else ("PAUSED_CONNECTION" if any(token in lowered for token in ("connect", "connection", "socket")) else "PARTIAL")
                job.save(status=state, current_symbol=symbol, resume_available=True)
                raise
        job.save(status="COMPLETE", current_symbol=None, pending=[], resume_available=False)
    finally:
        job.release()


def main() -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("job_id"); parser.add_argument("--resume", action="store_true"); args = parser.parse_args()
    try: run(args.job_id, resume=args.resume); return 0
    except Exception as exc: print(f"BACKFILL_STOPPED: {exc}", file=sys.stderr); return 2


if __name__ == "__main__": raise SystemExit(main())
