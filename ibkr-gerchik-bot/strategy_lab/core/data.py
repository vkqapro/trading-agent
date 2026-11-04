"""Read-only historical data adapter for Strategy Lab.

The adapter only reads the shared CSV cache.  It never asks TWS for bars and
therefore cannot interfere with execution, collector pacing, or credentials.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

import pandas as pd

def load_bars(symbol: str, timeframe: str) -> pd.DataFrame:
    # Standalone fallback; the application injects its research-cache loader.
    return pd.DataFrame(columns=['date', 'open', 'high', 'low', 'close', 'volume'])
from .models import StrategyLabError


TIMEFRAME_STORE_NAMES = {
    "1D": "daily", "1H": "intraday_1h", "15m": "intraday_15m",
    "5m": "intraday_5m", "1m": "intraday_1m", "1W": "weekly",
}


@dataclass(frozen=True)
class HistoricalDataset:
    symbol: str
    timeframe: str
    frame: pd.DataFrame
    fingerprint: str
    quality_flags: list[str]
    provenance: dict[str, Any]


def _fingerprint(frame: pd.DataFrame) -> str:
    values = frame[["date", "open", "high", "low", "close", "volume"]].to_csv(index=False).encode("utf-8")
    return hashlib.sha256(values).hexdigest()


def _utc_timestamp(value: str | datetime) -> pd.Timestamp:
    """Normalize date-range inputs without double-applying a timezone."""
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        return timestamp.tz_localize("UTC")
    return timestamp.tz_convert("UTC")


class ReadOnlyHistoricalDataAdapter:
    """Validates cached bars without fetching, changing, or completing them."""

    adjustment_policy = "SOURCE_AS_STORED"
    return_policy = "PRICE_RETURN_ONLY"

    def __init__(self, *, loader: Callable[[str, str], pd.DataFrame] | None = None,
                 source: str = "LOCAL_BAR_STORE") -> None:
        # StrategyLabService injects the isolated research-cache loader.  The
        # legacy default remains solely for backwards-compatible pure adapter
        # tests and does not perform any network access.
        self._loader = loader or load_bars
        self.source = source

    def load(self, symbol: str, timeframe: str, start: str | None, end: str | None) -> HistoricalDataset:
        raw_timeframe = str(timeframe or "1D").strip().lower()
        normalized_tf = {
            "1d": "1D", "1h": "1H", "15m": "15m", "5m": "5m", "1m": "1m", "1w": "1W",
        }.get(raw_timeframe, str(timeframe or "1D").strip())
        stored_tf = TIMEFRAME_STORE_NAMES.get(normalized_tf)
        if not stored_tf:
            raise StrategyLabError(f"UNSUPPORTED_TIMEFRAME: {normalized_tf}")
        raw = self._loader(symbol, stored_tf)
        if raw.empty:
            raise StrategyLabError(f"HISTORICAL_DATA_UNAVAILABLE: no cached {normalized_tf} bars for {symbol}")
        required = ["date", "open", "high", "low", "close", "volume"]
        if any(name not in raw.columns for name in required):
            raise StrategyLabError(f"INVALID_BAR_SCHEMA: {symbol}")
        raw_rows = len(raw)
        frame = raw[required].copy()
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce", utc=True)
        for name in required[1:]:
            frame[name] = pd.to_numeric(frame[name], errors="coerce")
        frame = frame.dropna(subset=required).sort_values("date")
        duplicate_count = int(frame["date"].duplicated(keep="last").sum())
        frame = frame.drop_duplicates("date", keep="last")
        if start:
            frame = frame[frame["date"] >= _utc_timestamp(start)]
        if end:
            # End date is inclusive through the requested UTC calendar day.
            end_day = _utc_timestamp(end).normalize()
            frame = frame[frame["date"] < end_day + pd.Timedelta(days=1)]
        if frame.empty:
            raise StrategyLabError(f"INSUFFICIENT_DATA: {symbol} has no bars in requested range")
        if (frame[["open", "high", "low", "close"]] <= 0).any().any():
            raise StrategyLabError(f"INVALID_PRICES: non-positive OHLC found for {symbol}")
        if (frame["volume"] < 0).any():
            raise StrategyLabError(f"INVALID_VOLUME: negative volume found for {symbol}")
        if ((frame["high"] < frame[["open", "close", "low"]].max(axis=1)) |
                (frame["low"] > frame[["open", "close", "high"]].min(axis=1))).any():
            raise StrategyLabError(f"INVALID_OHLC_CONSTRAINT: {symbol}")
        flags = ["PRICE_RETURN_ONLY", "SOURCE_AS_STORED", "NO_INCOMPLETE_BAR_GUARANTEE_FROM_PROVIDER",
                 "CORPORATE_ACTIONS_UNVERIFIED", "DIVIDENDS_UNAVAILABLE"]
        if duplicate_count:
            flags.append(f"DUPLICATES_REMOVED:{duplicate_count}")
        missing_intervals: list[dict[str, str]] = []
        if len(frame) > 1:
            deltas = frame["date"].diff().dropna()
            # Daily weekends/holidays naturally create multi-day gaps; flag
            # only extended gaps so quality is visible without calling normal
            # exchange closures data errors.
            threshold = pd.Timedelta(days=5) if normalized_tf in {"1D", "1W"} else pd.Timedelta(days=2)
            for position, (index, delta) in enumerate(deltas.items(), start=1):
                if delta > threshold:
                    prior = frame.iloc[position - 1]["date"]
                    missing_intervals.append({"from": pd.Timestamp(prior).isoformat(), "to": pd.Timestamp(frame.loc[index, "date"]).isoformat(), "gap_seconds": str(int(delta.total_seconds()))})
            if missing_intervals:
                flags.append(f"MISSING_INTERVALS:{len(missing_intervals)}")
        if normalized_tf != "1D":
            flags.append("INTRADAY_COVERAGE_PROVIDER_LIMITED")
        return HistoricalDataset(
            symbol=symbol.upper(), timeframe=normalized_tf, frame=frame.reset_index(drop=True),
            fingerprint=_fingerprint(frame), quality_flags=flags,
            provenance={"source": self.source, "adjustment_policy": self.adjustment_policy,
                        "return_policy": self.return_policy, "fetched_at": None,
                        "timezone": "UTC_STORAGE", "session_policy": "SOURCE_AS_STORED",
                        "corporate_action_policy": "UNVERIFIED", "dividend_policy": "UNAVAILABLE_PRICE_RETURN_ONLY",
                        "completeness_policy": "PROVIDER_COMPLETENESS_UNVERIFIED",
                        "start": frame["date"].iloc[0].isoformat(), "end": frame["date"].iloc[-1].isoformat(),
                        "raw_rows": raw_rows, "normalized_rows": len(frame), "duplicate_count": duplicate_count,
                        "missing_intervals": missing_intervals, "validation_status": "VALIDATED"},
        )
