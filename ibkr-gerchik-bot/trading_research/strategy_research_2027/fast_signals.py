"""Fast canonical signal collector for LP1/LP2/PRB1/PRB2 daily strategies.

Design (see verify_equivalence.py for the proof obligations):
  * Frame construction mirrors the canonical adapter
    (backtest_engine_v24.4/scanner/adapters/lp_prb.py::_frame_for_web).
  * ``_add_metrics`` is causal => computed once per symbol on the full frame;
    the day-i truncation equals metrics computed on the truncated frame
    (verified empirically on samples).
  * Pivot detection is vectorized (identical window condition, float64).
  * Bucketing replicates ``_pivot_levels_without_attrs`` verbatim.
  * ``_passes_filters`` and ``_detect_signals`` are called VERBATIM from
    dashboard_react.market_screener (canonical evaluator).
  * entry_day_partial=True mirrors the canonical adapter's as-of semantics
    (adapter sets partial=(as_of == last bar date)); it never uses the entry
    day close, so there is no look-ahead for intraday-realizable fills.
"""
from __future__ import annotations

import bisect
import csv
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]  # trading_research/strategy_research_2027/ -> repo root
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from dashboard_react.market_screener import (  # noqa: E402
    ScreenerParams,
    _add_metrics,
    _detect_signals,
    _num,
    _passes_filters,
    _pivot_levels,
)

BARS = REPO / "memory" / "bars"
MINIMUM_BARS = 23  # canonical adapter _MINIMUM_BARS


def resolve_bar_path(symbol: str) -> Path | None:
    for candidate in (symbol, symbol.replace(".", "_"), symbol.replace(".", " ")):
        path = BARS / f"{candidate}__daily.csv"
        if path.exists():
            return path
    return None


def load_frame(path: Path) -> pd.DataFrame:
    """Canonical frame construction (adapter _frame_for_web semantics)."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    data = pd.DataFrame(rows)[["date", "open", "high", "low", "close", "volume"]].copy()
    for col in ("open", "high", "low", "close", "volume"):
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data = data.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
    return data


def build_pivots(prepared: pd.DataFrame, k: int) -> tuple[list, list]:
    """Vectorized pivot detection in canonical insertion order.

    Returns (pivots, idx_list) where pivots are (idx, kind, price, date)
    tuples: per idx ascending, resistance appended before support (exactly
    like _pivot_levels_without_attrs).
    """
    n = len(prepared)
    if n < (k * 2 + 5):
        return [], []
    high = prepared["high"].to_numpy(np.float64)
    low = prepared["low"].to_numpy(np.float64)
    dates = prepared["date"].tolist()
    if np.isnan(high).any() or np.isnan(low).any():
        raise ValueError("NaN in high/low; canonical pandas max/min skip NaN, "
                         "vectorized max does not — refuse to guess")
    w = 2 * k + 1
    from numpy.lib.stride_tricks import sliding_window_view
    hwin = sliding_window_view(high, w)  # hwin[j] = high[j : j+w]
    lwin = sliding_window_view(low, w)
    rmax = hwin.max(axis=1)
    rmin = lwin.min(axis=1)
    pivots = []
    idx_list = []
    for idx in range(k, n - k):
        j = idx - k
        if high[idx] >= rmax[j]:
            pivots.append((idx, "resistance", float(high[idx]), dates[idx]))
            idx_list.append(idx)
        if low[idx] <= rmin[j]:
            pivots.append((idx, "support", float(low[idx]), dates[idx]))
            idx_list.append(idx)
    return pivots, idx_list


def bucket_levels(prefix: list, tolerance: float, min_touches: int) -> list[dict]:
    """Verbatim replica of the bucketing tail of _pivot_levels_without_attrs."""
    levels: list[dict] = []
    for _, kind, price, date in sorted(prefix, key=lambda item: item[2]):
        bucket = next(
            (
                level
                for level in levels
                if level["kind"] == kind and abs(level["price"] - price) <= tolerance
            ),
            None,
        )
        if bucket is None:
            levels.append({"price": price, "kind": kind, "touches": 1, "dates": [date]})
        else:
            bucket["price"] = (bucket["price"] * bucket["touches"] + price) / (bucket["touches"] + 1)
            bucket["touches"] += 1
            bucket["dates"].append(date)
    active = []
    for level in levels:
        if level["touches"] < min_touches:
            continue
        level_price = float(level["price"])
        strength = min(1.0, 0.35 + 0.12 * level["touches"])
        active.append(
            {
                "price": level_price,
                "kind": level["kind"],
                "touches": level["touches"],
                "strength": strength,
                "tolerance": tolerance,
                "last_touch": str(pd.Timestamp(level["dates"][-1]).date()),
            }
        )
    return active


def tolerance_for(prepared: pd.DataFrame, i: int, tolerance_atr: float) -> float:
    """Verbatim replica of the canonical tolerance computation at row i."""
    latest_atr = _num(prepared["atr_clean_14"].iloc[i]) or max(float(prepared["close"].iloc[i]) * 0.01, 0.01)
    return max(latest_atr * tolerance_atr, float(prepared["close"].iloc[i]) * 0.0005)


KEEP_FIELDS = (
    "ticker", "strategy", "side", "level_type", "level_price", "signal_bar_date",
    "entry_day", "entry_day_status", "entry_price", "planned_entry_price",
    "stop_price", "stop_variant", "take_profit_price", "rr", "score", "status",
    "lifecycle_status", "lifecycle_reason", "entry_triggered", "trade_occurred",
    "invalidation_breached", "entry_gap_atr", "entry_chase_atr", "atr_clean_14",
    "position_size_shares", "volume_filter_pass", "pattern_bar_dates",
)


def scan_symbol(symbol: str, params: ScreenerParams, path: Path | None = None) -> dict:
    """Scan every entry day of one symbol. Returns records + stats."""
    path = path or resolve_bar_path(symbol)
    if path is None:
        return {"symbol": symbol, "error": "no_bar_file", "records": [], "stats": {}}
    raw = load_frame(path)
    prepared = _add_metrics(raw)
    n = len(prepared)
    stats = {"bars": n, "first": str(raw['date'].iloc[0]), "last": str(raw['date'].iloc[-1]),
             "days_scanned": 0, "days_filtered": 0, "signals_long": 0, "signals_ready": 0}
    records = []
    if n < MINIMUM_BARS:
        stats["error"] = "insufficient_bars"
        return {"symbol": symbol, "records": records, "stats": stats}
    pivots, idx_list = build_pivots(prepared, params.pivot_k)
    k = params.pivot_k
    for i in range(MINIMUM_BARS - 1, n):
        stats["days_scanned"] += 1
        trunc = prepared.iloc[: i + 1]
        ok, reasons, metrics = _passes_filters(trunc, {}, params)
        if not ok:
            stats["days_filtered"] += 1
            continue
        hi = i - k
        cut = bisect.bisect_right(idx_list, hi)
        prefix = pivots[:cut]
        if len(trunc) < (k * 2 + 5):
            levels = []
        else:
            levels = bucket_levels(prefix, tolerance_for(prepared, i, params.level_tolerance_atr),
                                   params.min_touches)
        signals = _detect_signals(symbol, trunc, levels, params, metrics=metrics,
                                  entry_day_partial=True)
        for sig in signals:
            stats["signals_long"] += 1
            record = {key: sig.get(key) for key in KEEP_FIELDS}
            if record["status"] == "READY":
                stats["signals_ready"] += 1
            records.append(record)
    return {"symbol": symbol, "records": records, "stats": stats}


def worker_scan(payload: tuple) -> dict:
    symbol, param_kwargs = payload
    return scan_symbol(symbol, ScreenerParams(**param_kwargs))


def make_params(rr: float = 2.0, equity: float = 5_000.0) -> dict:
    """ScreenerParams for the $5K-sleeve research run (documented choices)."""
    return {
        "strategies": ("LP1", "LP2", "PRB1", "PRB2"),
        "side_filter": "LONG",
        "equity": equity,
        "risk_pct": 0.005,
        "rr": rr,
    }