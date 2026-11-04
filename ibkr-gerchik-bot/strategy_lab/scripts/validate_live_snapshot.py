"""Offline validation and Gaussian replay for one frozen research snapshot.

This module deliberately imports no broker client and never mutates cache or
snapshot storage.  It is suitable after a one-shot ingestion has disconnected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from strategy_lab.core.calendar import is_session
from strategy_lab.core.engine import simulate_symbol
from strategy_lab.core.snapshots import DatasetSnapshotStore
from strategy_lab.core.strategies import StrategyRegistry


def _validation(snapshot_id: str, root: Path) -> tuple[dict[str, Any], Any]:
    store = DatasetSnapshotStore(root)
    manifest = store.get(snapshot_id)
    dataset = store.load(snapshot_id, "SPY")
    frame = dataset.frame
    dates = [item.date() for item in frame["date"]]
    expected: list[Any] = []
    cursor, final = min(dates), max(dates)
    while cursor <= final:
        if is_session(cursor):
            expected.append(cursor)
        cursor += timedelta(days=1)
    entry = manifest["entries"][0]
    object_path = store.objects / f"{entry['content_hash']}.csv"
    invalid_ohlc = (frame["high"] < frame[["open", "close", "low"]].max(axis=1)) | (frame["low"] > frame[["open", "close", "high"]].min(axis=1))
    return {
        "snapshot_id": snapshot_id,
        "manifest_hash": manifest["manifest_hash"],
        "content_hash": entry["content_hash"],
        "object_sha256": hashlib.sha256(object_path.read_bytes()).hexdigest(),
        "bars": len(frame),
        "first": frame["date"].iloc[0].isoformat(),
        "last": frame["date"].iloc[-1].isoformat(),
        "expected_sessions": len(expected),
        "missing_sessions": [item.isoformat() for item in expected if item not in set(dates)],
        "duplicate_sessions": int(frame["date"].duplicated().sum()),
        "invalid_ohlc": int(invalid_ohlc.sum()),
        "invalid_volume": int((frame["volume"] < 0).sum()),
        "contract": entry["contract"],
        "provenance": entry["source_provenance"],
        "snapshot_reload_provider": dataset.provenance,
    }, dataset


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline snapshot integrity and Gaussian replay")
    parser.add_argument("snapshot_id")
    parser.add_argument("--root", default="strategy_lab/data")
    args = parser.parse_args()
    validation, dataset = _validation(args.snapshot_id, Path(args.root))
    strategy = StrategyRegistry().get("GAUSSIAN_CHANNEL")
    parameters = strategy.validate_params({"poles": 4, "sampling_period": 144, "tr_multiplier": 1.414, "reduced_lag": False, "fast_response": False})
    signals = strategy.signals(dataset.frame, parameters)
    result = simulate_symbol("SPY", dataset.frame, signals, {
        "initial_capital": 10_000, "commission_bps": 1, "slippage_bps": 0,
        "allocation_pct": 100, "allow_long": True, "allow_short": False,
        "liquidate_at_end": True,
    })
    output = {
        "validation": validation,
        "gaussian": {
            "parameters": parameters,
            "metrics": result["metrics"],
            "trades": [{
                "trade_id": item.trade_id, "entry_time": item.entry_time,
                "entry_price": item.entry_price, "exit_time": item.exit_time,
                "exit_price": item.exit_price, "quantity": item.quantity,
                "net_pnl": item.net_pnl(), "exit_reason": item.exit_reason,
            } for item in result["trades"]],
            "equity": result["equity"],
        },
    }
    print(json.dumps(output, default=str, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
