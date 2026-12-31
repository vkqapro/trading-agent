"""Market-cap reference cache for the Finviz-style cap-weighted heatmap.

IBKR exposes no market-cap field through this stack: ContractDetails carries
none, and ib_insync drops the snapshot-only generic ticks where a cap would
arrive (verified 2026-12-24: no snapshot API on the client, no cap attribute
on Ticker).  Tile sizing for the cap-weighted map therefore uses an explicit,
dated reference CSV ingested by ``scripts/refresh_market_caps.py``.

This is reference data, never broker data: every payload built from it states
its source and as-of date so the dashboard can be honest about the basis.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CAP_CACHE_PATH = Path(__file__).resolve().parents[2] / "runtime" / "market_cap_cache.json"


def load_market_caps(path: Path = CAP_CACHE_PATH) -> dict[str, Any]:
    """Return ``{by_symbol, source, as_of, updated_at}``; empty cache on missing/corrupt input."""
    empty: dict[str, Any] = {"by_symbol": {}, "source": "", "as_of": "", "updated_at": ""}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return empty
    if not isinstance(payload, dict):
        return empty
    symbols = payload.get("symbols")
    if not isinstance(symbols, dict):
        return empty
    by_symbol: dict[str, float] = {}
    for symbol, record in symbols.items():
        cap = record.get("market_cap") if isinstance(record, dict) else record
        try:
            value = float(cap)
        except (TypeError, ValueError):
            continue
        if value > 0:
            by_symbol[str(symbol).strip().upper()] = value
    return {
        "by_symbol": by_symbol,
        "source": str(payload.get("source") or ""),
        "as_of": str(payload.get("as_of") or ""),
        "updated_at": str(payload.get("updated_at") or ""),
    }


def save_market_caps(
    by_symbol: dict[str, float],
    source: str,
    as_of: str,
    path: Path = CAP_CACHE_PATH,
) -> None:
    """Atomically persist the reference cap snapshot (tmp + os.replace)."""
    payload = {
        "schema_version": 1,
        "source": source,
        "as_of": as_of,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "symbols": {symbol: {"market_cap": value} for symbol, value in sorted(by_symbol.items())},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temp_path, path)