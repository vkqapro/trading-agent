from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from strategy_lab.app.config import StrategyLabConfig
from strategy_lab.core.calendar import is_session
from strategy_lab.core.data import HistoricalDataset
from strategy_lab.core.engine import simulate_symbol
from strategy_lab.core.research_cache import ResearchCache
from strategy_lab.core.snapshots import DatasetSnapshotStore
from strategy_lab.core.strategies import StrategyRegistry


START = pd.Timestamp("2021-11-03", tz="UTC")
END_EXCLUSIVE = pd.Timestamp("2026-11-03", tz="UTC")


def validate(frame: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    frame = frame.copy()
    frame["date"] = pd.to_datetime(frame["date"], utc=True)
    selected = frame[(frame["date"] >= START) & (frame["date"] < END_EXCLUSIVE)].sort_values("date").reset_index(drop=True)
    dates = list(selected["date"].dt.date)
    missing: list[str] = []
    cursor = START.date()
    last = (END_EXCLUSIVE - pd.Timedelta(days=1)).date()
    actual = set(dates)
    while cursor <= last:
        if is_session(cursor) and cursor not in actual:
            missing.append(cursor.isoformat())
        cursor += timedelta(days=1)
    if selected.empty or selected["date"].duplicated().any() or missing:
        raise RuntimeError(f"SPY_WINDOW_VALIDATION_FAILED missing={missing}")
    numeric = ["open", "high", "low", "close", "volume"]
    if selected[numeric].isna().any().any() or (selected[["open", "high", "low", "close"]] <= 0).any().any() or (selected["volume"] < 0).any():
        raise RuntimeError("SPY_OHLCV_VALIDATION_FAILED")
    return selected, missing


def backtest(frame: pd.DataFrame) -> dict:
    strategy = StrategyRegistry().get("GAUSSIAN_CHANNEL")
    params = strategy.validate_params({"poles": 4, "sampling_period": 144, "tr_multiplier": 1.414, "reduced_lag": False, "fast_response": False})
    result = simulate_symbol("SPY", frame, strategy.signals(frame, params), {"initial_capital": 10000, "liquidate_at_end": True})
    return {"parameters": params, "metrics": result["metrics"], "date_range": {"first": str(frame["date"].iloc[0]), "last": str(frame["date"].iloc[-1])}}


def main() -> int:
    config = StrategyLabConfig.from_env(); cache = ResearchCache(config.data_root); source = cache.load("SPY", "1D"); manifest = cache.manifest("SPY", "1D")
    if not manifest or manifest.get("provider") != "IBKR_TWS_RESEARCH_CLIENT": raise RuntimeError("SPY_PROVENANCE_INVALID")
    selected, missing = validate(source)
    contract = manifest.get("contract") or {"symbol": "SPY", "security_type": "STK", "exchange": "SMART", "currency": "USD", "con_id": 756733}
    provenance = {"source": "IBKR_TWS_RESEARCH_CLIENT", "schema_version": 1, "session_policy": "RTH", "adjustment_policy": "IBKR_SOURCE_AS_RETURNED", "timezone": "UTC_STORAGE", "validation_status": "VALIDATED", "request": {"symbol": "SPY", "security_type": "STK", "exchange": "SMART", "currency": "USD", "what_to_show": "TRADES", "bar_size": "1 day", "duration": "5 Y bounded into 365 D requests", "start": "2021-11-03", "end": "2026-11-02", "use_rth": True}, "primary_request_count": 6, "bounded_recovery_request_count": 2, "mutable_cache_fingerprint": manifest["fingerprint"]}
    dataset = HistoricalDataset("SPY", "1D", selected, manifest["fingerprint"], [], provenance)
    snapshot = DatasetSnapshotStore(config.data_root).create({"SPY": dataset}, contracts={"SPY": contract}, last_completed_session="2026-11-02")
    reloaded = DatasetSnapshotStore(config.data_root).load(snapshot["snapshot_id"], "SPY")
    if not reloaded.frame.equals(selected): raise RuntimeError("SNAPSHOT_RELOAD_MISMATCH")
    five_year = backtest(selected)
    old_store = DatasetSnapshotStore(config.data_root); old = old_store.load("SNAP-bf61e5a143bf3959ba55c85c", "SPY"); one_year = backtest(old.frame)
    payload = {"validated_at": datetime.now(timezone.utc).isoformat(), "source_cache": str(cache.path("SPY", "1D")), "source_cache_manifest": manifest, "requested_window": {"start": "2021-11-03", "end": "2026-11-02"}, "validated_candle_count": len(selected), "missing_sessions": missing, "snapshot": snapshot, "snapshot_reloaded_sha256": hashlib.sha256((config.data_root / "frozen" / "objects" / f"{snapshot['entries'][0]['content_hash']}.csv").read_bytes()).hexdigest(), "five_year_backtest": five_year, "previous_one_year_snapshot": "SNAP-bf61e5a143bf3959ba55c85c", "one_year_backtest": one_year, "historical_requests_v171": 0, "broker_orders": 0}
    reports = config.data_root / "validation_reports"; reports.mkdir(parents=True, exist_ok=True); tmp = reports / "spy-v171.json.tmp"; tmp.write_text(json.dumps(payload, sort_keys=True, indent=2, default=str), encoding="utf-8"); tmp.replace(reports / "spy-v171.json")
    print(json.dumps({"status": "SPY_SNAPSHOT_AND_BACKTEST_COMPLETE", "snapshot_id": snapshot["snapshot_id"], "bars": len(selected), "five_year": five_year, "one_year": one_year}, default=str))
    return 0


if __name__ == "__main__": raise SystemExit(main())
