"""Trusted, repository-registered research strategies; no dynamic imports."""

from __future__ import annotations

import hashlib
import inspect
import math
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pandas.tseries.holiday import AbstractHolidayCalendar, GoodFriday, Holiday, MO, TH, nearest_workday
from pandas.tseries.offsets import DateOffset

from .models import ResearchStrategy, StrategyLabError, StrategyMetadata


def _code_hash(target: object) -> str:
    return hashlib.sha256(inspect.getsource(target).encode("utf-8")).hexdigest()


def gaussian_npole_iir(alpha: float, values: np.ndarray, poles: int) -> np.ndarray:
    """N-pole recursive IIR filter using the documented 1.414 alpha formula."""
    result = np.zeros(len(values), dtype=float)
    one_minus_alpha = 1.0 - alpha
    for index, value in enumerate(values):
        total = alpha ** poles * (0.0 if np.isnan(value) else value)
        for order in range(1, poles + 1):
            prior = result[index - order] if index >= order else 0.0
            total += ((-1) ** (order + 1)) * math.comb(poles, order) * one_minus_alpha ** order * prior
        result[index] = total
    return result


class _NyseCoreHolidayCalendar(AbstractHolidayCalendar):
    """Core NYSE full-day holidays used only to reject incomplete weekly bars.

    This is deliberately a small, explicit calendar rather than a dependency on
    a runtime market-data provider.  If a cached session is missing for a day
    that this calendar treats as open, the entire weekly observation is omitted
    rather than forward-filled or guessed.  Good Friday is included; Juneteenth
    is added separately from 2022 because it was not an NYSE holiday before.
    """

    rules = [
        Holiday("NewYearsDay", month=1, day=1, observance=nearest_workday),
        Holiday("MartinLutherKingJr", month=1, day=1, offset=DateOffset(weekday=MO(3))),
        Holiday("PresidentsDay", month=2, day=1, offset=DateOffset(weekday=MO(3))),
        GoodFriday,
        Holiday("MemorialDay", month=5, day=31, offset=DateOffset(weekday=MO(-1))),
        Holiday("IndependenceDay", month=7, day=4, observance=nearest_workday),
        Holiday("LaborDay", month=9, day=1, offset=DateOffset(weekday=MO(1))),
        Holiday("Thanksgiving", month=11, day=1, offset=DateOffset(weekday=TH(4))),
        Holiday("Christmas", month=12, day=25, observance=nearest_workday),
    ]


def _nyse_full_day_holidays(start: pd.Timestamp, end: pd.Timestamp) -> set[pd.Timestamp]:
    """Return known full-session dates, including post-2021 Juneteenth only."""
    days = set(_NyseCoreHolidayCalendar().holidays(start=start, end=end).normalize())
    for year in range(max(2022, start.year), end.year + 1):
        observed = pd.Timestamp(year=year, month=6, day=19)
        if observed.weekday() == 5:
            observed += pd.Timedelta(days=2)
        elif observed.weekday() == 6:
            observed += pd.Timedelta(days=1)
        days.add(observed)
    return days


def completed_weekly_from_daily(frame: pd.DataFrame) -> pd.DataFrame:
    """Aggregate validated 1D RTH bars into complete exchange-local weeks.

    A weekly bar is retained only when every expected NYSE full session from
    Monday through its Friday boundary is present.  Friday holidays are handled
    as completed Thursday weeks; unknown missing cache dates fail closed.  The
    final partial week is never emitted.  Output keeps the source daily index
    and observation timestamp so a strategy can schedule a *later* daily fill.
    """
    if frame.empty:
        return pd.DataFrame(columns=["source_index", "observation_time", "week_end", "open", "high", "low", "close", "volume", "sessions"])
    source = frame.copy()
    timestamps = pd.to_datetime(source["date"], utc=True)
    # The local daily bar store convention is commonly a UTC-midnight *session
    # date*, not an exchange-close instant.  Treat an all-midnight series as
    # that session date before applying the NYSE calendar.  Intraday/real
    # timestamps continue to be converted by their actual instant.
    if bool((timestamps.dt.hour.eq(0) & timestamps.dt.minute.eq(0) & timestamps.dt.second.eq(0)).all()):
        local = timestamps.dt.tz_localize(None).dt.tz_localize("America/New_York")
    else:
        local = timestamps.dt.tz_convert("America/New_York")
    local_days = local.dt.normalize()
    start, end = local_days.min().tz_localize(None), local_days.max().tz_localize(None)
    holidays = _nyse_full_day_holidays(start, end)
    source["_local_day"] = local_days
    source["_week_end"] = local_days.dt.tz_localize(None).dt.to_period("W-FRI").dt.end_time.dt.normalize()
    rows: list[dict[str, Any]] = []
    for week_end, part in source.groupby("_week_end", sort=True):
        expected = pd.date_range(week_end - pd.Timedelta(4, unit="D"), week_end, freq="D")
        expected = [day for day in expected if day.weekday() < 5 and day not in holidays]
        actual = [pd.Timestamp(day).tz_localize(None) for day in part["_local_day"].sort_values().unique()]
        if not expected or actual != expected:
            continue
        final = part.iloc[-1]
        rows.append({
            "source_index": int(final.name), "observation_time": pd.Timestamp(final["date"]), "week_end": week_end,
            "open": float(part.iloc[0]["open"]), "high": float(part["high"].max()), "low": float(part["low"].min()),
            "close": float(final["close"]), "volume": float(part["volume"].sum()), "sessions": len(part),
        })
    return pd.DataFrame(rows, columns=["source_index", "observation_time", "week_end", "open", "high", "low", "close", "volume", "sessions"])


class BMSBStrategy:
    """BMSB_V1_DEFAULT, an independently specified weekly trend hypothesis.

    This is not a Pine conversion.  It uses a 20-week SMA / 21-week EMA of
    completed exchange-local weekly closes, maps each weekly observation to its
    final daily close, and lets the shared engine fill on the next daily open.
    """

    metadata = StrategyMetadata(
        strategy_id="BMSB", display_name="Bull Market Support Band (BMSB)",
        description="BMSB_V1_DEFAULT: completed-week SMA/EMA regime hypothesis; long only, cash while flat.",
        semantic_version="bmsb-v1-default-1.0.0", supported_timeframes=("1D",), warmup_bars=130,
        long_short=False,
        parameter_schema={"type": "object", "properties": {
            "sma_length": {"type": "integer", "minimum": 2, "maximum": 260, "default": 20},
            "ema_length": {"type": "integer", "minimum": 2, "maximum": 260, "default": 21},
            "signal_mode": {"type": "string", "enum": ["CROSS_ONLY", "REGIME_ON_FIRST_ELIGIBLE_WEEK"], "default": "CROSS_ONLY"},
        }, "additionalProperties": False},
        required_timeframes=("1D",), execution_model="COMPLETED_WEEK_CLOSE_NEXT_ELIGIBLE_DAILY_OPEN",
        availability_reason="BMSB_V1_DEFAULT is an independently specified Python research hypothesis, not a claimed TradingView/Pine port. Requires complete cached daily weeks.",
    )

    def validate_params(self, supplied: dict[str, Any] | None) -> dict[str, Any]:
        defaults = {key: value["default"] for key, value in self.metadata.parameter_schema["properties"].items()}
        params = {**defaults, **(supplied or {})}
        if set(params) != set(defaults):
            raise StrategyLabError("INVALID_PARAMETERS: unsupported BMSB parameter")
        try:
            params["sma_length"] = int(params["sma_length"])
            params["ema_length"] = int(params["ema_length"])
        except (TypeError, ValueError) as exc:
            raise StrategyLabError("INVALID_PARAMETERS: BMSB lengths must be integers") from exc
        if not 2 <= params["sma_length"] <= 260 or not 2 <= params["ema_length"] <= 260:
            raise StrategyLabError("INVALID_PARAMETERS: BMSB lengths outside declared bounds")
        if params["signal_mode"] not in {"CROSS_ONLY", "REGIME_ON_FIRST_ELIGIBLE_WEEK"}:
            raise StrategyLabError("INVALID_PARAMETERS: BMSB signal_mode")
        return params

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
        weekly = completed_weekly_from_daily(frame)
        required = max(params["sma_length"], params["ema_length"])
        if len(weekly) < required:
            raise StrategyLabError(f"INSUFFICIENT_WEEKLY_WARMUP: {len(weekly)} complete weeks, need {required}")
        close = weekly["close"].astype(float)
        weekly["sma"] = close.rolling(params["sma_length"], min_periods=params["sma_length"]).mean()
        ema = np.full(len(weekly), np.nan, dtype=float)
        alpha = 2.0 / (params["ema_length"] + 1.0)
        seed_index = params["ema_length"] - 1
        ema[seed_index] = float(close.iloc[:params["ema_length"]].mean())
        for index in range(seed_index + 1, len(weekly)):
            ema[index] = alpha * float(close.iloc[index]) + (1.0 - alpha) * ema[index - 1]
        weekly["ema"] = ema
        weekly["above"] = (close > weekly["sma"]) & (close > weekly["ema"])
        weekly["below"] = (close < weekly["sma"]) & (close < weekly["ema"])
        out = pd.DataFrame(False, index=frame.index, columns=["long_entry", "long_exit", "short_entry", "short_exit"])
        out["bmsb_sma"] = np.nan; out["bmsb_ema"] = np.nan; out["bmsb_observation_time"] = None; out["bmsb_reason"] = None
        prior_above: bool | None = None
        prior_below: bool | None = None
        for _, row in weekly.iterrows():
            source_index = int(row["source_index"])
            if pd.isna(row["sma"]) or pd.isna(row["ema"]):
                continue
            out.loc[source_index, ["bmsb_sma", "bmsb_ema"]] = [float(row["sma"]), float(row["ema"])]
            out.loc[source_index, "bmsb_observation_time"] = pd.Timestamp(row["observation_time"]).isoformat()
            if bool(row["above"]) and (prior_above is False or (prior_above is None and params["signal_mode"] == "REGIME_ON_FIRST_ELIGIBLE_WEEK")):
                out.loc[source_index, "long_entry"] = True
                out.loc[source_index, "bmsb_reason"] = "BMSB_COMPLETED_WEEK_ABOVE_BOTH"
            elif bool(row["below"]) and prior_below is False:
                out.loc[source_index, "long_exit"] = True
                out.loc[source_index, "bmsb_reason"] = "BMSB_COMPLETED_WEEK_BELOW_BOTH"
            prior_above, prior_below = bool(row["above"]), bool(row["below"])
        return out


class GaussianChannelStrategy:
    metadata = StrategyMetadata(
        strategy_id="GAUSSIAN_CHANNEL", display_name="Gaussian Channel (research example)",
        description="N-pole IIR Gaussian channel with bar-close signals and next-open simulated fills.",
        semantic_version="1.0.0", supported_timeframes=("1D", "1H", "15m", "5m", "1m"), warmup_bars=100,
        # The V1 simulator intentionally has no borrow, locate, margin or
        # financing model.  Its Gaussian implementation is therefore
        # long-only rather than advertising unsupported short performance.
        long_short=False,
        parameter_schema={"type": "object", "properties": {
            "poles": {"type": "integer", "minimum": 1, "maximum": 9, "default": 4},
            "sampling_period": {"type": "integer", "minimum": 10, "maximum": 200, "default": 144},
            "tr_multiplier": {"type": "number", "minimum": 0.1, "maximum": 10, "default": 1.414},
            "reduced_lag": {"type": "boolean", "default": False},
            "fast_response": {"type": "boolean", "default": False},
        }, "additionalProperties": False},
    )

    def validate_params(self, supplied: dict[str, Any] | None) -> dict[str, Any]:
        defaults = {key: spec["default"] for key, spec in self.metadata.parameter_schema["properties"].items()}
        params = {**defaults, **(supplied or {})}
        try:
            params["poles"] = int(params["poles"])
            params["sampling_period"] = int(params["sampling_period"])
            params["tr_multiplier"] = float(params["tr_multiplier"])
        except (TypeError, ValueError) as exc:
            raise StrategyLabError(f"INVALID_PARAMETERS: {exc}") from exc
        if not 1 <= params["poles"] <= 9 or not 10 <= params["sampling_period"] <= 200 or not 0.1 <= params["tr_multiplier"] <= 10:
            raise StrategyLabError("INVALID_PARAMETERS: Gaussian parameters outside declared bounds")
        params["reduced_lag"] = bool(params["reduced_lag"])
        params["fast_response"] = bool(params["fast_response"])
        return params

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
        period, poles = params["sampling_period"], params["poles"]
        beta = (1 - math.cos(2 * math.pi / period)) / (1.414 ** (2.0 / poles) - 1)
        alpha = -beta + math.sqrt(beta * beta + 2 * beta)
        close = frame["close"].to_numpy(dtype=float)
        source = close.copy()
        if params["reduced_lag"]:
            lag = max(1, int((period - 1) / (2 * poles)))
            source[lag:] = source[lag:] + (source[lag:] - source[:-lag])
        filt = gaussian_npole_iir(alpha, source, poles)
        previous_close = np.roll(close, 1); previous_close[0] = close[0]
        true_range = np.maximum(frame["high"].to_numpy() - frame["low"].to_numpy(),
                                np.maximum(np.abs(frame["high"].to_numpy() - previous_close), np.abs(frame["low"].to_numpy() - previous_close)))
        tr_filter = gaussian_npole_iir(alpha, true_range, poles)
        if params["fast_response"]:
            filt = (filt + np.roll(filt, 1)) / 2; filt[0] = filt[1] if len(filt) > 1 else filt[0]
        upper = filt + tr_filter * params["tr_multiplier"]
        lower = filt - tr_filter * params["tr_multiplier"]
        out = pd.DataFrame({"filter": filt, "upper": upper, "lower": lower}, index=frame.index)
        out["long_entry"] = (frame["close"] > out["upper"]) & (frame["close"].shift(1) <= out["upper"].shift(1))
        out["short_entry"] = (frame["close"] < out["lower"]) & (frame["close"].shift(1) >= out["lower"].shift(1))
        out["long_exit"] = frame["close"] < filt
        out["short_exit"] = frame["close"] > filt
        out.loc[:self.metadata.warmup_bars - 1, ["long_entry", "short_entry", "long_exit", "short_exit"]] = False
        return out.fillna(False)


class LPPRBDetectionStrategy:
    """Causal read-only adapter for the locally authoritative LP/PRB module.

    It deliberately exposes scanner detections, not tradable Strategy Lab
    fills.  The source module uses same-session stop-entry orders with attached
    exits; mapping those to a generic next-open market order would create a
    different strategy and falsely claim production parity.
    """

    _DEFAULTS = {
        "pivot_k": 5, "min_touches": 2, "touch_lookback": 120,
        "atr_length": 14, "volume_length": 20, "entry_atr_pct": 0.50,
        "rr": 2.0, "stop_buffer_atr": 0.25, "gap_max_atr": 1.2,
        "chase_max_atr": 0.30, "min_score": 0.0,
    }

    def __init__(self, strategy_id: str, display_name: str, description: str) -> None:
        self._enabled_key = strategy_id.lower()
        self.metadata = StrategyMetadata(
            strategy_id=strategy_id,
            display_name=display_name,
            description=description,
            semantic_version="local-scanner-adapter-1.0.0",
            supported_timeframes=("1D",), warmup_bars=23, long_short=False,
            parameter_schema={"type": "object", "properties": {
                "pivot_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                "min_touches": {"type": "integer", "minimum": 1, "maximum": 20, "default": 2},
                "touch_lookback": {"type": "integer", "minimum": 20, "maximum": 500, "default": 120},
                "atr_length": {"type": "integer", "minimum": 2, "maximum": 100, "default": 14},
                "volume_length": {"type": "integer", "minimum": 2, "maximum": 100, "default": 20},
                "entry_atr_pct": {"type": "number", "minimum": 0.01, "maximum": 5, "default": 0.5},
                "rr": {"type": "number", "minimum": 0.1, "maximum": 10, "default": 2},
                "stop_buffer_atr": {"type": "number", "minimum": 0, "maximum": 5, "default": 0.25},
                "gap_max_atr": {"type": "number", "minimum": 0, "maximum": 10, "default": 1.2},
                "chase_max_atr": {"type": "number", "minimum": 0, "maximum": 10, "default": 0.3},
                "min_score": {"type": "number", "minimum": 0, "maximum": 100, "default": 0},
            }, "additionalProperties": False},
            readiness="PARITY_BLOCKED", required_timeframes=("1D",),
            execution_model="AUTHORITATIVE_SCANNER_STOP_ENTRY_BRACKET_REQUIRED",
            availability_reason="Authoritative detector and order-plan fields are available, but promotion requires parity fixtures for pending-order replacement, same-bar stop-entry/bracket ambiguity and full lifecycle accounting. Performance simulation remains fail-closed.",
        )

    def validate_params(self, supplied: dict[str, Any] | None) -> dict[str, Any]:
        params = {**self._DEFAULTS, **(supplied or {})}
        unknown = set(params) - set(self._DEFAULTS)
        if unknown:
            raise StrategyLabError(f"INVALID_PARAMETERS: unsupported LP/PRB keys {sorted(unknown)}")
        integer_keys = {"pivot_k", "min_touches", "touch_lookback", "atr_length", "volume_length"}
        for key, value in list(params.items()):
            try:
                params[key] = int(value) if key in integer_keys else float(value)
            except (TypeError, ValueError) as exc:
                raise StrategyLabError(f"INVALID_PARAMETERS: {key}") from exc
        schema = self.metadata.parameter_schema["properties"]
        for key, specification in schema.items():
            if not specification["minimum"] <= params[key] <= specification["maximum"]:
                raise StrategyLabError(f"INVALID_PARAMETERS: {key} outside declared bounds")
        return params

    @staticmethod
    def _authoritative_module() -> Any:
        root = Path(__file__).resolve().parents[2] / "backtest_engine_v24.4"
        if not root.is_dir():
            raise StrategyLabError("AUTHORITATIVE_LP_PRB_MODULE_UNAVAILABLE")
        path = str(root)
        if path not in sys.path:
            sys.path.insert(0, path)
        try:
            from strategies import market_screener_lp_prb_strategy_2 as authoritative
        except Exception as exc:  # pragma: no cover - environment-specific import errors are surfaced to UI.
            raise StrategyLabError(f"AUTHORITATIVE_LP_PRB_MODULE_UNAVAILABLE: {type(exc).__name__}") from exc
        return authoritative

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
        """Return causal detector output for audit and parity tests only."""
        authoritative = self._authoritative_module()
        source = frame.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"}).copy()
        source.index = pd.DatetimeIndex(pd.to_datetime(source["date"], utc=True))
        source = source[["Open", "High", "Low", "Close", "Volume"]]
        switches = {name: name == self._enabled_key for name in ("lp1", "lp2", "prb1", "prb2")}
        prepared = authoritative.prepare(source, authoritative.replace(authoritative.BASELINE, **switches, **params, side="Long Only"))
        result = pd.DataFrame(False, index=frame.index, columns=["long_entry", "long_exit", "short_entry", "short_exit"])
        # This is an observation that the scanner's same-bar stop trigger was
        # present, *not* a generic fill instruction.  Extra columns preserve
        # the plan for diagnostics and future compatible order modelling.
        matches = prepared["signal"].astype(bool) & prepared["pattern"].eq(self._enabled_key.upper()) & prepared["side"].eq(1)
        result["long_entry"] = matches.to_numpy()
        for column in ("pattern", "planned_entry", "stop", "target", "qty", "triggered", "reject", "signal_date"):
            result[column] = prepared[column].to_numpy()
        return result

    def order_plan_rows(self, frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
        """Expose authoritative scanner plans without converting them to fills.

        A row is an immutable audit artifact: the completed signal timestamp,
        stop-entry trigger, attached stop/target and authoritative quantity.
        The service intentionally refuses to trade this plan until lifecycle
        replacement/ambiguity parity is independently proven.
        """
        signals = self.signals(frame, params)
        rows = signals[signals["long_entry"]].copy()
        if rows.empty:
            return pd.DataFrame(columns=["signal_index", "signal_time", "pattern", "entry_stop", "stop_loss", "target", "quantity", "order_type", "execution_status"])
        rows["signal_index"] = rows.index
        rows["signal_time"] = pd.to_datetime(frame.loc[rows.index, "date"], utc=True).astype(str).to_numpy()
        rows["entry_stop"] = rows["planned_entry"]
        rows["stop_loss"] = rows["stop"]
        rows["quantity"] = rows["qty"]
        rows["order_type"] = "STOP_MARKET"
        rows["execution_status"] = "PARITY_BLOCKED"
        return rows[["signal_index", "signal_time", "pattern", "entry_stop", "stop_loss", "target", "quantity", "order_type", "execution_status"]].reset_index(drop=True)


class InefficiencyReclaimStrategy:
    """Registry entry for the local IRS design, deliberately fail-closed.

    The source implementation requires daily + completed 1H and 15m context
    (with optional lower-resolution replay).  V1's single-frame strategy
    contract cannot represent that safely; the adapter never imports the IRS
    executor or broker-facing modules.
    """

    metadata = StrategyMetadata(
        strategy_id="INEFFICIENCY_RECLAIM", display_name="Inefficiency Reclaim (IRS)",
        description="Local multi-timeframe displacement/reclaim strategy; research integration pending compatible multi-timeframe replay.",
        semantic_version="local-irs-design-1.0.0", supported_timeframes=("15m",), warmup_bars=200,
        long_short=False,
        parameter_schema={"type": "object", "properties": {
            "profile": {"type": "string", "enum": ["CONSERVATIVE", "BALANCED", "AGGRESSIVE"], "default": "BALANCED"},
            "target_r": {"type": "number", "minimum": 0.5, "maximum": 10.0, "default": 2.0},
        }, "additionalProperties": False},
        readiness="PARTIAL", required_timeframes=("1D", "1H", "15m"),
        execution_model="LOCAL_IRS_MULTITIMEFRAME_STOP_LIMIT_REPLAY_REQUIRED",
        availability_reason="Exact user-provided IRS specification files were not found; local IRS code exists but requires completed multi-timeframe context and stop-limit replay not represented by the V1 generic engine.",
    )

    def validate_params(self, supplied: dict[str, Any] | None) -> dict[str, Any]:
        params = {"profile": "BALANCED", "target_r": 2.0, **(supplied or {})}
        if set(params) != {"profile", "target_r"} or params["profile"] not in {"CONSERVATIVE", "BALANCED", "AGGRESSIVE"}:
            raise StrategyLabError("INVALID_PARAMETERS: IRS profile or parameter name")
        try:
            params["target_r"] = float(params["target_r"])
        except (TypeError, ValueError) as exc:
            raise StrategyLabError("INVALID_PARAMETERS: target_r") from exc
        if not .5 <= params["target_r"] <= 10:
            raise StrategyLabError("INVALID_PARAMETERS: target_r outside declared bounds")
        return params

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
        raise StrategyLabError("IRS_MULTITIMEFRAME_REPLAY_UNAVAILABLE: V1 generic engine cannot safely simulate local IRS stop-limit plans")


class StrategyRegistry:
    def __init__(self) -> None:
        self._strategies: dict[str, ResearchStrategy] = {
            "GAUSSIAN_CHANNEL": GaussianChannelStrategy(),
            "BMSB": BMSBStrategy(),
            "LP1": LPPRBDetectionStrategy("LP1", "LP1 â€” false breakout", "Local authoritative LP1 detector; stop-entry/bracket performance model pending."),
            "LP2": LPPRBDetectionStrategy("LP2", "LP2 â€” two-bar false breakout", "Local authoritative LP2 detector; stop-entry/bracket performance model pending."),
            "PRB1": LPPRBDetectionStrategy("PRB1", "PRB1 â€” one-bar breakout", "Local authoritative PRB1 detector; stop-entry/bracket performance model pending."),
            "PRB2": LPPRBDetectionStrategy("PRB2", "PRB2 â€” two-bar breakout", "Local authoritative PRB2 detector; stop-entry/bracket performance model pending."),
            "INEFFICIENCY_RECLAIM": InefficiencyReclaimStrategy(),
        }

    def get(self, strategy_id: str) -> ResearchStrategy:
        strategy = self._strategies.get(str(strategy_id).upper())
        if strategy is None:
            raise StrategyLabError(f"STRATEGY_NOT_INSTALLED: {strategy_id}")
        return strategy

    def infos(self) -> list[dict[str, Any]]:
        return [{**asdict(item.metadata), "code_hash": _code_hash(item.__class__)}
                for item in self._strategies.values()]
