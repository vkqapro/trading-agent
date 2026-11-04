"""Pure analytics and comparison helpers for Strategy Lab V1.2.

All functions consume persisted/simulated research values only.  They never
load data, call a service, or mutate the execution engine, which keeps the
comparison layer deterministic and easy to test independently.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import timezone
from typing import Any

import numpy as np
import pandas as pd


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _timestamp_key(value: Any) -> str:
    """Canonicalize equivalent timestamp spellings to UTC for joins."""
    try:
        timestamp = pd.Timestamp(value)
        if timestamp.tzinfo is not None:
            timestamp = timestamp.tz_convert(timezone.utc)
        return timestamp.isoformat()
    except (TypeError, ValueError):
        return str(value)


def _annualized_years(points: list[dict[str, Any]]) -> float:
    if len(points) < 2:
        return 0.0
    start = pd.Timestamp(points[0]["timestamp"])
    end = pd.Timestamp(points[-1]["timestamp"])
    return max((end - start).total_seconds() / (365.25 * 86400.0), 0.0)


def performance_metrics(
    equity: Iterable[dict[str, Any]],
    trades: Iterable[Any] = (),
    *,
    initial_capital: float,
    bars_per_year: int = 252,
) -> dict[str, Any]:
    """Return JSON-safe metrics with explicit N/A values for thin samples."""

    points = [dict(item) for item in equity]
    values = np.asarray([float(item.get("equity", initial_capital)) for item in points], dtype=float)
    if not len(values):
        values = np.asarray([float(initial_capital)], dtype=float)
        points = [{"timestamp": None, "equity": float(initial_capital)}]
    returns = np.diff(values) / values[:-1] if len(values) > 1 else np.asarray([], dtype=float)
    peak = np.maximum.accumulate(values)
    drawdowns = values - peak
    drawdown_pct = np.divide(drawdowns, peak, out=np.zeros_like(drawdowns), where=peak != 0)
    years = _annualized_years(points)
    final_equity = float(values[-1])
    total_return = (final_equity / initial_capital - 1.0) if initial_capital else None
    cagr = (final_equity / initial_capital) ** (1.0 / years) - 1.0 if years >= 1.0 and final_equity > 0 and initial_capital > 0 else None
    volatility = float(np.std(returns, ddof=1) * math.sqrt(bars_per_year)) if len(returns) > 1 else None
    downside = returns[returns < 0]
    downside_volatility = float(np.std(downside, ddof=1) * math.sqrt(bars_per_year)) if len(downside) > 1 else None
    sharpe = float(np.mean(returns) / np.std(returns, ddof=1) * math.sqrt(bars_per_year)) if len(returns) > 1 and np.std(returns, ddof=1) > 0 else None
    sortino = float(np.mean(returns) / np.std(downside, ddof=1) * math.sqrt(bars_per_year)) if len(downside) > 1 and np.std(downside, ddof=1) > 0 else None
    completed = [trade for trade in trades if getattr(trade, "net_pnl", lambda: None)() is not None]
    pnls = [float(trade.net_pnl()) for trade in completed]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_profit = float(sum(wins))
    gross_loss = float(abs(sum(losses)))
    profit_factor: float | str | None = gross_profit / gross_loss if gross_loss else ("INF" if gross_profit else None)
    durations: list[float] = []
    for trade in completed:
        if getattr(trade, "entry_time", None) and getattr(trade, "exit_time", None):
            durations.append(max((pd.Timestamp(trade.exit_time) - pd.Timestamp(trade.entry_time)).total_seconds() / 86400.0, 0.0))
    drawdown_duration = 0
    current_duration = 0
    for value in drawdowns:
        if value < 0:
            current_duration += 1
            drawdown_duration = max(drawdown_duration, current_duration)
        else:
            current_duration = 0
    monthly: dict[str, float] = {}
    timestamps = [pd.Timestamp(item["timestamp"]) for item in points if item.get("timestamp")]
    if timestamps and len(values) == len(timestamps):
        series = pd.Series(values, index=pd.DatetimeIndex(timestamps))
        monthly = {str(key)[:7]: float(value * 100.0) for key, value in series.resample("ME").last().pct_change().dropna().items()}
    total_cost = float(sum(getattr(trade, "entry_commission", 0.0) + getattr(trade, "exit_commission", 0.0) for trade in completed))
    return {
        "initial_capital": float(initial_capital),
        "final_equity": final_equity,
        "net_profit": final_equity - float(initial_capital),
        "total_return_pct": total_return * 100.0 if total_return is not None else None,
        "cagr_pct": cagr * 100.0 if cagr is not None else None,
        "closed_trades": len(completed),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(pnls) - len(wins) - len(losses),
        "win_rate_pct": len(wins) / len(pnls) * 100.0 if pnls else None,
        "gross_profit": gross_profit,
        "gross_loss": -gross_loss,
        "profit_factor": profit_factor,
        "average_win": float(np.mean(wins)) if wins else None,
        "average_loss": float(np.mean(losses)) if losses else None,
        "payoff_ratio": float(np.mean(wins) / abs(np.mean(losses))) if wins and losses and np.mean(losses) else None,
        "expectancy": float(np.mean(pnls)) if pnls else None,
        "max_drawdown": float(drawdowns.min()) if len(drawdowns) else 0.0,
        "max_drawdown_pct": float(drawdown_pct.min() * 100.0) if len(drawdown_pct) else 0.0,
        "max_drawdown_duration_bars": int(drawdown_duration),
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": float(cagr / abs(drawdown_pct.min())) if cagr is not None and len(drawdown_pct) and drawdown_pct.min() < 0 else None,
        "volatility_pct": volatility * 100.0 if volatility is not None else None,
        "downside_volatility_pct": downside_volatility * 100.0 if downside_volatility is not None else None,
        "average_holding_days": float(np.mean(durations)) if durations else None,
        "commission": total_cost,
        "monthly_returns_pct": monthly,
        "metric_warnings": [
            warning for warning, condition in (
                ("INSUFFICIENT_RETURN_SAMPLES", len(returns) < 2),
                ("INSUFFICIENT_TRADES", len(pnls) < 5),
                ("NO_LOSING_TRADES_PROFIT_FACTOR_UNBOUNDED", not losses and bool(wins)),
            ) if condition
        ],
    }


def align_benchmark(strategy_equity: Iterable[dict[str, Any]], benchmark_equity: Iterable[dict[str, Any]] | None) -> dict[str, Any]:
    """Align a benchmark to the exact strategy timestamps without filling data."""

    strategy = [dict(item) for item in strategy_equity]
    benchmark = [dict(item) for item in (benchmark_equity or [])]
    if not strategy or not benchmark:
        return {"status": "UNAVAILABLE", "reason": "BENCHMARK_DATA_MISSING", "points": []}
    by_time = {_timestamp_key(item.get("timestamp")): item for item in benchmark}
    points = []
    for item in strategy:
        source = by_time.get(_timestamp_key(item.get("timestamp")))
        if source is None:
            continue
        points.append({"timestamp": item.get("timestamp"), "strategy_equity": float(item.get("equity", 0.0)), "benchmark_equity": float(source.get("equity", 0.0))})
    if not points:
        return {"status": "UNAVAILABLE", "reason": "BENCHMARK_NO_COMPARABLE_TIMESTAMPS", "points": []}
    strategy_start = points[0]["strategy_equity"] or 1.0
    # The first comparable timestamp defines the effective comparison window.
    # Do not measure the benchmark from an earlier date that the strategy did
    # not trade/mark; that would inflate or deflate excess return.
    benchmark_start = points[0]["benchmark_equity"]
    if benchmark_start <= 0:
        return {"status": "UNAVAILABLE", "reason": "BENCHMARK_INVALID_INITIAL_EQUITY", "points": []}
    for point in points:
        point["strategy_return_pct"] = (point["strategy_equity"] / strategy_start - 1.0) * 100.0
        point["benchmark_return_pct"] = (point["benchmark_equity"] / benchmark_start - 1.0) * 100.0
        point["excess_return_pct"] = point["strategy_return_pct"] - point["benchmark_return_pct"]
    strategy_values = np.asarray([point["strategy_equity"] for point in points], dtype=float)
    benchmark_values = np.asarray([point["benchmark_equity"] for point in points], dtype=float)
    strategy_returns = np.diff(strategy_values) / strategy_values[:-1] if len(strategy_values) > 1 else np.asarray([])
    benchmark_returns = np.diff(benchmark_values) / benchmark_values[:-1] if len(benchmark_values) > 1 else np.asarray([])
    correlation = None
    if len(strategy_returns) >= 2 and np.std(strategy_returns, ddof=1) > 0 and np.std(benchmark_returns, ddof=1) > 0:
        correlation = _finite(np.corrcoef(strategy_returns, benchmark_returns)[0, 1])
    matched_count = len(points)
    strategy_count = len(strategy)
    coverage_status = "FULL" if matched_count == strategy_count else "PARTIAL"
    result = {"status": "AVAILABLE", "points": points, "policy": "PRICE_RETURN_ONLY",
              "correlation": correlation, "correlation_basis": "COMPARABLE_TIMESTAMP_RETURNS",
              "coverage_status": coverage_status, "matched_points": matched_count,
              "strategy_points": strategy_count,
              "coverage_ratio": matched_count / strategy_count if strategy_count else None}
    if coverage_status == "PARTIAL":
        result["coverage_warning"] = "BENCHMARK_PARTIAL_TIMESTAMP_COVERAGE: missing points were not forward-filled"
    return result


def aggregate_symbol_metrics(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    values = [dict(row) for row in rows]
    returns = [float(row["metrics"]["total_return_pct"]) for row in values if row.get("metrics", {}).get("total_return_pct") is not None]
    return {
        "symbols_total": len(values),
        "symbols_completed": sum(row.get("status") == "COMPLETED" for row in values),
        "symbols_failed": sum(row.get("status") == "FAILED" for row in values),
        "profitable_symbol_pct": sum(value > 0 for value in returns) / len(returns) * 100.0 if returns else None,
        "median_return_pct": float(np.median(returns)) if returns else None,
        "mean_return_pct": float(np.mean(returns)) if returns else None,
        "return_percentiles_pct": {str(p): float(np.percentile(returns, p)) for p in (10, 25, 50, 75, 90)} if returns else {},
        "warning": "Independent accounts are not a deployable combined portfolio.",
    }
