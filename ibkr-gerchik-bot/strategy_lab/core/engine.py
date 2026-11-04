"""Deterministic bar-close / next-open research simulator.

This module models simulated fills only.  It has deliberately no broker or
execution imports; a returned order is an audit record, not an executable one.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Any, Callable

import numpy as np
import pandas as pd


@dataclass
class SimTrade:
    trade_id: str
    symbol: str
    side: str
    entry_time: str
    entry_price: float
    quantity: float
    entry_commission: float
    exit_time: str | None = None
    exit_price: float | None = None
    exit_commission: float = 0.0
    exit_reason: str | None = None

    def close(self, timestamp: datetime, price: float, commission: float, reason: str) -> None:
        self.exit_time, self.exit_price, self.exit_commission, self.exit_reason = timestamp.isoformat(), price, commission, reason

    def gross_pnl(self) -> float | None:
        if self.exit_price is None:
            return None
        multiplier = 1.0 if self.side == "LONG" else -1.0
        return (self.exit_price - self.entry_price) * self.quantity * multiplier

    def net_pnl(self) -> float | None:
        gross = self.gross_pnl()
        return None if gross is None else gross - self.entry_commission - self.exit_commission


def _cost(price: float, quantity: float, commission_bps: float, slippage_bps: float, side: int) -> tuple[float, float]:
    adjusted = price * (1 + (slippage_bps / 10_000.0) * side)
    return adjusted, abs(adjusted * quantity) * commission_bps / 10_000.0


def _metrics(initial_capital: float, equity: list[dict[str, float]], trades: list[SimTrade], bars_per_year: int = 252) -> dict[str, Any]:
    completed = [item for item in trades if item.net_pnl() is not None]
    pnls = [float(item.net_pnl()) for item in completed]
    wins = [item for item in pnls if item > 0]
    losses = [item for item in pnls if item < 0]
    final_equity = equity[-1]["equity"] if equity else initial_capital
    values = np.array([point["equity"] for point in equity], dtype=float)
    returns = np.diff(values) / values[:-1] if len(values) > 1 else np.array([])
    peak = np.maximum.accumulate(values) if len(values) else np.array([initial_capital])
    dd = (values / peak - 1) if len(values) else np.array([0.0])
    if len(equity) >= 2:
        first_at = pd.Timestamp(equity[0]["timestamp"])
        last_at = pd.Timestamp(equity[-1]["timestamp"])
        years = max((last_at - first_at).total_seconds() / (365.25 * 86_400), 0.0)
    else:
        years = 0.0
    cagr = (final_equity / initial_capital) ** (1 / years) - 1 if years >= 1 and final_equity > 0 else None
    volatility = float(np.std(returns, ddof=1) * np.sqrt(bars_per_year)) if len(returns) > 1 else 0.0
    downside = returns[returns < 0]
    downside_volatility = float(np.std(downside, ddof=1) * np.sqrt(bars_per_year)) if len(downside) > 1 else 0.0
    sharpe = float(np.mean(returns) / volatility * np.sqrt(bars_per_year)) if volatility else None
    sortino = float(np.mean(returns) / downside_volatility * np.sqrt(bars_per_year)) if downside_volatility else None
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss else ("INF" if gross_profit else None)
    total_commission = sum(item.entry_commission + item.exit_commission for item in trades)
    return {
        "initial_capital": initial_capital, "final_equity": final_equity,
        "net_profit": final_equity - initial_capital, "total_return_pct": (final_equity / initial_capital - 1) * 100,
        "closed_trades": len(completed), "open_trades": len(trades) - len(completed), "total_trades": len(trades),
        "wins": len(wins), "losses": len(losses), "breakeven": len(pnls) - len(wins) - len(losses),
        "win_rate_pct": len(wins) / len(completed) * 100 if completed else None,
        "gross_profit": gross_profit, "gross_loss": -gross_loss, "profit_factor": profit_factor,
        "average_win": statistics.mean(wins) if wins else None, "average_loss": statistics.mean(losses) if losses else None,
        "expectancy": statistics.mean(pnls) if pnls else None, "max_drawdown_pct": float(dd.min() * 100),
        "max_drawdown": float((values - peak).min()) if len(values) else 0.0,
        "cagr_pct": cagr * 100 if cagr is not None else None, "sharpe": sharpe, "sortino": sortino,
        "calmar": (cagr / abs(float(dd.min()))) if cagr is not None and float(dd.min()) < 0 else None,
        "volatility_pct": volatility * 100.0 if volatility else None,
        "downside_volatility_pct": downside_volatility * 100.0 if downside_volatility else None,
        "commission": total_commission, "return_sampling": "bar_close", "risk_free_rate": 0.0,
        "annualization_basis": {"bars_per_year": bars_per_year, "cagr_calendar_days": True},
        "metric_warnings": ["INSUFFICIENT_RETURN_SAMPLES"] if len(returns) < 2 else [],
    }


def simulate_symbol(symbol: str, frame: pd.DataFrame, signals: pd.DataFrame, config: dict[str, Any], cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """One-account, one-symbol simulation: signal at close, fill next bar open."""
    initial = float(config.get("initial_capital", 10_000))
    commission_bps, slippage_bps = float(config.get("commission_bps", 1)), float(config.get("slippage_bps", 0))
    allow_long, allow_short = bool(config.get("allow_long", True)), bool(config.get("allow_short", False))
    allocation = min(max(float(config.get("allocation_pct", 100)), 1), 100) / 100
    cash, position, equity = initial, None, []
    trades: list[SimTrade] = []
    pending: tuple[str, str] | None = None
    for index, (_, row) in enumerate(frame.iterrows()):
        if cancelled and cancelled():
            raise RuntimeError("CANCELLED")
        now = pd.Timestamp(row["date"]).to_pydatetime()
        if pending:
            action, reason = pending
            if action.startswith("EXIT") and position:
                fill, fee = _cost(float(row["open"]), position.quantity, commission_bps, slippage_bps, -1 if position.side == "LONG" else 1)
                position.close(now, fill, fee, reason)
                cash += fill * position.quantity - fee if position.side == "LONG" else -(fill * position.quantity + fee)
                position = None
            elif action == "ENTER_LONG" and position is None and allow_long:
                value = cash * allocation / (1 + commission_bps / 10_000)
                fill, _ = _cost(float(row["open"]), value / float(row["open"]), commission_bps, slippage_bps, 1)
                quantity = value / fill
                fee = fill * quantity * commission_bps / 10_000
                cash -= fill * quantity + fee
                position = SimTrade(f"{symbol}-LONG-{len(trades) + 1}", symbol, "LONG", now.isoformat(), fill, quantity, fee)
                trades.append(position)
            elif action == "ENTER_SHORT" and position is None and allow_short:
                value = cash * allocation
                fill, _ = _cost(float(row["open"]), value / float(row["open"]), commission_bps, slippage_bps, -1)
                quantity, fee = value / fill, value * commission_bps / 10_000
                cash += fill * quantity - fee
                position = SimTrade(f"{symbol}-SHORT-{len(trades) + 1}", symbol, "SHORT", now.isoformat(), fill, quantity, fee)
                trades.append(position)
            pending = None
        if position is None:
            mark = cash
        elif position.side == "LONG":
            mark = cash + position.quantity * float(row["close"])
        else:
            mark = cash - position.quantity * float(row["close"])
        equity.append({"timestamp": now.isoformat(), "equity": mark, "cash": cash})
        signal = signals.iloc[index]
        if position is None:
            if bool(signal["long_entry"]) and allow_long:
                pending = ("ENTER_LONG", "GAUSSIAN_UPPER_BREAK")
            elif bool(signal["short_entry"]) and allow_short:
                pending = ("ENTER_SHORT", "GAUSSIAN_LOWER_BREAK")
        elif position.side == "LONG" and bool(signal["long_exit"]):
            pending = ("EXIT_LONG", "FILTER_EXIT")
        elif position.side == "SHORT" and bool(signal["short_exit"]):
            pending = ("EXIT_SHORT", "FILTER_EXIT")
    if position is not None and bool(config.get("liquidate_at_end", True)):
        last = frame.iloc[-1]
        now = pd.Timestamp(last["date"]).to_pydatetime()
        fill, fee = _cost(float(last["close"]), position.quantity, commission_bps, slippage_bps, -1 if position.side == "LONG" else 1)
        position.close(now, fill, fee, "END_OF_TEST_LIQUIDATION")
        cash += fill * position.quantity - fee if position.side == "LONG" else -(fill * position.quantity + fee)
        equity[-1] = {"timestamp": now.isoformat(), "equity": cash, "cash": cash}
    peak = initial
    for point in equity:
        peak = max(peak, point["equity"])
        point["drawdown"] = point["equity"] - peak
    metrics = _metrics(initial, equity, trades)
    ending_equity = equity[-1]["equity"] if equity else initial
    realized = sum(float(item.net_pnl() or 0.0) for item in trades)
    metrics["accounting_reconciliation"] = {
        "initial_equity": initial,
        "ending_equity": ending_equity,
        "ledger_net_pnl": realized,
        "equity_delta": ending_equity - initial,
        "difference": (ending_equity - initial) - realized,
        "status": "RECONCILED" if abs((ending_equity - initial) - realized) < 1e-6 else "OPEN_POSITION_OR_RECONCILIATION_DIFFERENCE",
    }
    return {"trades": trades, "equity": equity, "metrics": metrics}


def buy_and_hold(frame: pd.DataFrame, initial: float, commission_bps: float, slippage_bps: float = 0.0) -> list[dict[str, float]]:
    """Comparable fractional-share long buy-and-hold from first eligible open.

    The curve includes residual cash and an acquisition commission, matching
    the long-entry accounting convention used by the simulator.  It is price
    return only because the local bar cache has no verified dividend stream.
    """
    first = frame.iloc[0]
    gross_budget = initial / (1 + commission_bps / 10_000)
    fill, _ = _cost(float(first["open"]), gross_budget / float(first["open"]), commission_bps, slippage_bps, 1)
    qty = gross_budget / fill
    entry_fee = fill * qty * commission_bps / 10_000
    residual_cash = initial - fill * qty - entry_fee
    return [{"timestamp": pd.Timestamp(row["date"]).isoformat(), "equity": residual_cash + qty * float(row["close"])} for _, row in frame.iterrows()]


def simulate_portfolio(datasets: dict[str, tuple[pd.DataFrame, pd.DataFrame]], config: dict[str, Any], cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Shared-cash portfolio simulation with deterministic symbol tie-breaking.

    Signals are calculated on a completed bar and are eligible on that symbol's
    next bar. At an equal timestamp, exits occur first, then entries sorted by
    symbol. This is intentionally not a sum of independent account results.
    """
    initial = float(config.get("initial_capital", 10_000)); cash = initial
    commission_bps, slippage_bps = float(config.get("commission_bps", 1)), float(config.get("slippage_bps", 0))
    allow_long, allow_short = bool(config.get("allow_long", True)), bool(config.get("allow_short", False))
    allocation = min(max(float(config.get("allocation_pct", 20)), 1), 100) / 100
    max_positions = max(1, int(config.get("max_positions", 5)))
    events: dict[str, list[tuple[str, pd.Series, pd.Series | None]]] = {}
    for symbol, (frame, signals) in datasets.items():
        for index, row in frame.iterrows():
            prior = signals.iloc[index - 1] if index else None
            events.setdefault(pd.Timestamp(row["date"]).isoformat(), []).append((symbol, row, prior))
    positions: dict[str, SimTrade] = {}; last_closes: dict[str, float] = {}; trades: list[SimTrade] = []; equity: list[dict[str, float]] = []
    for timestamp in sorted(events):
        if cancelled and cancelled(): raise RuntimeError("CANCELLED")
        rows = sorted(events[timestamp], key=lambda item: item[0])
        exits: list[tuple[str, pd.Series, str]] = []
        entries: list[tuple[str, pd.Series, str]] = []
        for symbol, row, prior in rows:
            last_closes[symbol] = float(row["close"])
            if prior is None: continue
            pos = positions.get(symbol)
            if pos and ((pos.side == "LONG" and bool(prior["long_exit"])) or (pos.side == "SHORT" and bool(prior["short_exit"]))):
                exits.append((symbol, row, "FILTER_EXIT"))
            elif not pos:
                if bool(prior["long_entry"]) and allow_long: entries.append((symbol, row, "LONG"))
                elif bool(prior["short_entry"]) and allow_short: entries.append((symbol, row, "SHORT"))
        for symbol, row, reason in exits:
            pos = positions.pop(symbol)
            fill, fee = _cost(float(row["open"]), pos.quantity, commission_bps, slippage_bps, -1 if pos.side == "LONG" else 1)
            pos.close(pd.Timestamp(row["date"]).to_pydatetime(), fill, fee, reason)
            cash += fill * pos.quantity - fee if pos.side == "LONG" else -(fill * pos.quantity + fee)
        for symbol, row, side in entries:
            if len(positions) >= max_positions: continue
            value = cash * allocation / (1 + commission_bps / 10_000)
            if value <= 0: continue
            direction = 1 if side == "LONG" else -1
            quantity = value / float(row["open"])
            fill, fee = _cost(float(row["open"]), quantity, commission_bps, slippage_bps, direction)
            quantity = value / fill
            if side == "LONG": cash -= fill * quantity + fee
            else: cash += fill * quantity - fee
            trade = SimTrade(f"{symbol}-{side}-{len(trades) + 1}", symbol, side, pd.Timestamp(row["date"]).isoformat(), fill, quantity, fee)
            positions[symbol] = trade; trades.append(trade)
        marked = cash
        for symbol, pos in positions.items():
            marked += pos.quantity * last_closes.get(symbol, pos.entry_price) * (1 if pos.side == "LONG" else -1)
        equity.append({"timestamp": timestamp, "equity": marked, "cash": cash})
    if positions and bool(config.get("liquidate_at_end", True)):
        for symbol, pos in list(positions.items()):
            close = last_closes[symbol]; fill, fee = _cost(close, pos.quantity, commission_bps, slippage_bps, -1 if pos.side == "LONG" else 1)
            pos.close(datetime.fromisoformat(equity[-1]["timestamp"]), fill, fee, "END_OF_TEST_LIQUIDATION")
            cash += fill * pos.quantity - fee if pos.side == "LONG" else -(fill * pos.quantity + fee)
        equity[-1]["equity"] = cash; equity[-1]["cash"] = cash
    peak = initial
    for point in equity:
        peak = max(peak, point["equity"]); point["drawdown"] = point["equity"] - peak
    metrics = _metrics(initial, equity, trades)
    ending_equity = equity[-1]["equity"] if equity else initial
    realized = sum(float(item.net_pnl() or 0.0) for item in trades)
    metrics["accounting_reconciliation"] = {
        "initial_equity": initial, "ending_equity": ending_equity,
        "ledger_net_pnl": realized, "equity_delta": ending_equity - initial,
        "difference": (ending_equity - initial) - realized,
        "status": "RECONCILED" if abs((ending_equity - initial) - realized) < 1e-6 else "OPEN_POSITION_OR_RECONCILIATION_DIFFERENCE",
    }
    return {"trades": trades, "equity": equity, "metrics": metrics}
