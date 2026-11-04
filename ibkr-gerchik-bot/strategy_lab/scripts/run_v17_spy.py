from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from strategy_lab.app.config import StrategyLabConfig
from strategy_lab.collector.historical_collector import HistoricalCollector
from strategy_lab.collector.ibkr_client import IBKRHistoricalClient
from strategy_lab.core.data import HistoricalDataset
from strategy_lab.core.research_cache import ResearchCache
from strategy_lab.core.snapshots import DatasetSnapshotStore
from strategy_lab.core.engine import simulate_symbol
from strategy_lab.core.strategies import StrategyRegistry


def main() -> int:
    config = StrategyLabConfig.from_env()
    if config.ibkr_client_id != 101 or not config.historical_enabled:
        raise RuntimeError("SPY_RUN_REQUIRES_EXPLICIT_HISTORICAL_ENABLEMENT_CLIENT_101")
    root = config.data_root
    client = IBKRHistoricalClient(config.ibkr_host, config.ibkr_port, 101)
    collector = HistoricalCollector(client, root, interval_seconds=30)
    checkpoint = collector.checkpoints.read("spy-5y-v17")
    result = {"requests": checkpoint.get("requests", 0)} if checkpoint.get("status") == "COMPLETED" else collector.collect_range("SPY", start="2021-11-03", end="2026-11-03", job_id="spy-5y-v17", use_rth=True)
    cache = ResearchCache(root); manifest = cache.manifest("SPY", "1D")
    if not manifest or manifest.get("provider") != "IBKR_TWS_RESEARCH_CLIENT" or not manifest.get("coverage_complete"):
        raise RuntimeError(f"SPY_VALIDATION_FAILED:{manifest}")
    frame = cache.load("SPY", "1D")
    dataset = HistoricalDataset("SPY", "1D", frame, manifest["fingerprint"], [], {"source": "IBKR_TWS_RESEARCH_CLIENT", "schema_version": 1, "request": manifest["provenance"].get("request"), "session_policy": "RTH", "adjustment_policy": "IBKR_SOURCE_AS_RETURNED", "timezone": "UTC_STORAGE", "validation_status": "VALIDATED"})
    snapshot = DatasetSnapshotStore(root).create({"SPY": dataset}, contracts={"SPY": manifest.get("contract") or {"symbol": "SPY", "exchange": "SMART", "currency": "USD"}}, last_completed_session=manifest.get("last_completed_session"))
    strategy = StrategyRegistry().get("GAUSSIAN_CHANNEL")
    params = strategy.validate_params({"poles": 4, "sampling_period": 144, "tr_multiplier": 1.414, "reduced_lag": False, "fast_response": False})
    backtest = simulate_symbol("SPY", frame, strategy.signals(frame, params), {"initial_capital": 10000, "liquidate_at_end": True})
    payload = {"completed_at": datetime.now(timezone.utc).isoformat(), "request_count": result["requests"], "manifest": manifest, "snapshot": snapshot, "backtest": backtest["metrics"], "params": params, "broker_orders": 0}
    out = root / "validation_reports"; out.mkdir(parents=True, exist_ok=True); temp = out / "spy-v17.json.tmp"; temp.write_text(json.dumps(payload, sort_keys=True, indent=2, default=str), encoding="utf-8"); temp.replace(out / "spy-v17.json")
    print(json.dumps({"status": "SPY_VALIDATED", "snapshot_id": snapshot["snapshot_id"], "bars": len(frame), "requests": result["requests"], "start": manifest["start"], "end": manifest["end"], "backtest": backtest["metrics"]}, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
