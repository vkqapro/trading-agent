"""Typed, deterministic contracts for research-only historical simulations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

import pandas as pd


class StrategyLabError(ValueError):
    """User-visible validation or research-data error."""


@dataclass(frozen=True)
class Bar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Signal:
    action: Literal["ENTER_LONG", "EXIT_LONG", "ENTER_SHORT", "EXIT_SHORT"]
    timestamp: datetime
    reason: str


@dataclass(frozen=True)
class StrategyMetadata:
    strategy_id: str
    display_name: str
    description: str
    semantic_version: str
    supported_timeframes: tuple[str, ...]
    warmup_bars: int
    long_short: bool
    parameter_schema: dict[str, Any]
    readiness: Literal["RUNNABLE", "DETECTION_ONLY", "PARTIAL", "PARITY_BLOCKED", "UNAVAILABLE"] = "RUNNABLE"
    required_timeframes: tuple[str, ...] = ()
    execution_model: str = "BAR_CLOSE_SIGNAL_NEXT_BAR_OPEN"
    availability_reason: str | None = None


class ResearchStrategy(Protocol):
    """Trusted strategy boundary used by the research service.

    Implementations are repository modules only.  They produce causal
    observations; the engine owns fills, accounting and position state.
    """

    metadata: StrategyMetadata

    def validate_params(self, supplied: dict[str, Any] | None) -> dict[str, Any]: ...

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame: ...


@dataclass(frozen=True)
class ResolvedContract:
    contract_id: str
    symbol: str
    exchange: str = "SMART"
    currency: str = "USD"
    security_type: str = "STK"
    con_id: int | None = None
    source_id: str = ""
    classification: str = "CUSTOM"

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id, "symbol": self.symbol,
            "exchange": self.exchange, "currency": self.currency,
            "security_type": self.security_type, "con_id": self.con_id,
            "source_id": self.source_id, "classification": self.classification,
        }
