"""Deterministic, chronological research optimization primitives.

This module is deliberately independent from broker/execution code.  It only
creates slices and deterministic parameter order; the service supplies the
trusted strategy/simulation callback.
"""

from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass
from typing import Any, Callable, Iterable

import pandas as pd


SUPPORTED_OBJECTIVES = frozenset({
    "expectancy", "net_profit", "cagr", "profit_factor", "sharpe", "sortino",
    "calmar", "max_drawdown", "minimum_drawdown", "risk_adjusted_composite",
    # Backward-compatible names accepted by objective_score().
    "risk_adjusted", "composite",
})


@dataclass(frozen=True)
class ChronologicalSplit:
    train: pd.DataFrame
    validation: pd.DataFrame
    test: pd.DataFrame
    boundaries: dict[str, int]


def chronological_split(frame: pd.DataFrame, train_pct: float = 0.6, validation_pct: float = 0.2, warmup: int = 0) -> ChronologicalSplit:
    """Return non-overlapping chronological slices with indicator warmup.

    Warmup rows precede the scored train interval and are supplied to each
    slice only as context; callers must score only rows in the returned range.
    """
    if len(frame) < 3 or not (0 < train_pct < 1) or not (0 < validation_pct < 1) or train_pct + validation_pct >= 1:
        raise ValueError("INVALID_CHRONOLOGICAL_SPLIT")
    n = len(frame)
    train_end = max(int(n * train_pct), warmup + 1)
    validation_end = max(int(n * (train_pct + validation_pct)), train_end + 1)
    if validation_end >= n:
        raise ValueError("INVALID_CHRONOLOGICAL_SPLIT")
    # Each scored segment starts at its boundary; the strategy implementation
    # is expected to calculate indicators on the full context frame.
    return ChronologicalSplit(
        train=frame.iloc[:train_end].copy(),
        validation=frame.iloc[train_end:validation_end].copy(),
        test=frame.iloc[validation_end:].copy(),
        boundaries={"train_end": train_end, "validation_end": validation_end, "total": n, "warmup": int(warmup)},
    )


def parameter_combinations(grid: dict[str, Any], *, method: str = "grid", max_trials: int = 500, seed: int = 0) -> list[dict[str, Any]]:
    """Create bounded, reproducible parameter dictionaries."""
    if not isinstance(grid, dict) or not grid:
        raise ValueError("OPTIMIZATION_GRID_REQUIRED")
    method = str(method).lower()
    try:
        requested_trials = int(max_trials)
    except (TypeError, ValueError) as exc:
        raise ValueError("INVALID_MAX_TRIALS") from exc
    if requested_trials <= 0:
        raise ValueError("INVALID_MAX_TRIALS")
    keys = sorted(str(key) for key in grid)
    values = [grid[key] if isinstance(grid[key], (list, tuple, range)) else [] for key in keys]
    if any(not value for value in values):
        raise ValueError("OPTIMIZATION_GRID_VALUES_REQUIRED")
    total = math.prod(len(item) for item in values)
    cap = min(requested_trials, 500)
    if total > cap and method == "grid":
        raise ValueError(f"GRID_COMBINATION_CAP_EXCEEDED: requested {total}, cap {cap}")
    if method == "random":
        # Sample mixed-radix product indices directly.  This keeps random
        # search bounded even when the theoretical product is enormous.
        rng = random.Random(int(seed))
        indices = rng.sample(range(total), k=min(cap, total))
        combinations: list[dict[str, Any]] = []
        for index in indices:
            selected: list[Any] = [None] * len(values)
            remainder = index
            for position in range(len(values) - 1, -1, -1):
                width = len(values[position])
                remainder, offset = divmod(remainder, width)
                selected[position] = values[position][offset]
            combinations.append(dict(zip(keys, selected)))
        return combinations
    if method != "grid":
        raise ValueError(f"UNSUPPORTED_SEARCH_METHOD: {method}")
    return [dict(zip(keys, combo)) for combo in itertools.islice(itertools.product(*values), cap)]


def objective_score(metrics: dict[str, Any], objective: str) -> float | None:
    """Return a finite score, or None when the selected metric is undefined."""
    objective_name = str(objective).lower()
    if objective_name in {"risk_adjusted", "risk_adjusted_composite", "composite"}:
        # Keep the composite auditable and fail closed when a component is not
        # meaningful (for example, no downside observations or no drawdown).
        components = []
        for name, weight in (("sharpe", 0.5), ("sortino", 0.3), ("calmar", 0.2)):
            try:
                value = float(metrics.get(name))
            except (TypeError, ValueError):
                return None
            if not pd.notna(value) or value in (float("inf"), float("-inf")):
                return None
            components.append(value * weight)
        return float(sum(components))
    aliases = {"net_profit": "net_profit", "cagr": "cagr_pct", "profit_factor": "profit_factor", "sharpe": "sharpe", "sortino": "sortino", "calmar": "calmar", "max_drawdown": "max_drawdown_pct", "minimum_drawdown": "max_drawdown_pct", "expectancy": "expectancy"}
    value = metrics.get(aliases.get(objective_name, objective_name))
    if value is None and objective_name == "expectancy":
        value = metrics.get("objective_score")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if pd.notna(value) and value not in (float("inf"), float("-inf")) else None


def select_best(trials: Iterable[dict[str, Any]], objective: str, minimum_trades: int = 3) -> dict[str, Any] | None:
    eligible = []
    for trial in trials:
        metrics = trial.get("validation") or {}
        if int(metrics.get("closed_trades", 0) or 0) < int(minimum_trades):
            continue
        score = objective_score(metrics, objective)
        if score is not None:
            eligible.append((score, trial))
    return max(eligible, key=lambda item: item[0])[1] if eligible else None


def aggregate_metric_rows(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-symbol metrics without dropping objective fields.

    Universal optimization ranks the arithmetic mean of each symbol's metric,
    so a single high-return symbol cannot dominate the basket.  Undefined or
    non-finite values are omitted from the mean and remain ``None`` when no
    symbol supplies a valid value; no zero is fabricated for missing metrics.
    """
    values = [dict(row or {}) for row in rows]
    result: dict[str, Any] = {
        "symbols": len(values),
        "closed_trades": sum(int(row.get("closed_trades", 0) or 0) for row in values),
    }
    metric_names = (
        "net_profit", "total_return_pct", "cagr_pct", "profit_factor",
        "sharpe", "sortino", "calmar", "max_drawdown", "max_drawdown_pct",
        "expectancy", "volatility_pct", "downside_volatility_pct",
    )
    for name in metric_names:
        finite: list[float] = []
        for row in values:
            try:
                number = float(row.get(name))
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                finite.append(number)
        result[name] = sum(finite) / len(finite) if finite else None
    return result


def walk_forward_splits(frame: pd.DataFrame, *, folds: int = 3, train_pct: float = 0.6, expanding: bool = True, warmup: int = 0) -> list[dict[str, Any]]:
    """Build chronological train/OOS folds; no fold sees future rows."""
    folds = max(1, min(int(folds), 20))
    n = len(frame)
    first_train = max(int(n * train_pct), warmup + 1)
    remaining = n - first_train
    if remaining < folds:
        raise ValueError("INSUFFICIENT_DATA_FOR_WALK_FORWARD")
    step = max(1, remaining // folds)
    result = []
    for index in range(folds):
        test_start = first_train + index * step
        test_end = n if index == folds - 1 else min(n, test_start + step)
        train_start = 0 if expanding else max(0, test_start - first_train)
        if test_start >= test_end:
            continue
        result.append({"fold": index + 1, "train_start": train_start, "train_end": test_start, "test_start": test_start, "test_end": test_end, "train": frame.iloc[train_start:test_start].copy(), "test": frame.iloc[test_start:test_end].copy()})
    return result
