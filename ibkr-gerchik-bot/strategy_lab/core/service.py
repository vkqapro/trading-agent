"""Application service and bounded background queue for Strategy Lab."""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd

from .data import HistoricalDataset, ReadOnlyHistoricalDataAdapter
from .engine import buy_and_hold, simulate_portfolio, simulate_symbol
from .analytics import aggregate_symbol_metrics, align_benchmark, performance_metrics
from .models import StrategyLabError
from .research_cache import DEFAULT_ROOT as DEFAULT_RESEARCH_ROOT, ResearchCache
from .snapshots import DatasetSnapshotStore
from .calendar import NY, last_completed_session
from .store import StrategyLabStore
from .strategies import StrategyRegistry
from .universe import UniverseRegistry
from .optimization import SUPPORTED_OBJECTIVES, aggregate_metric_rows, chronological_split, objective_score, parameter_combinations, select_best, walk_forward_splits


MAX_OPTIMIZATION_SYMBOLS = 100

_CANONICAL_TIMEFRAMES = {
    "1d": "1D", "1h": "1H", "15m": "15m", "5m": "5m", "1m": "1m", "1w": "1W",
}


def _canonical_timeframe(value: Any) -> str:
    raw = str(value or "1D").strip()
    return _CANONICAL_TIMEFRAMES.get(raw.lower(), raw)


def _canonical_ingestion_symbols(value: Any) -> list[str]:
    """Freeze equivalent symbol spellings into one deterministic request value."""
    if isinstance(value, (list, tuple, set)):
        raw_items = value
    else:
        raw_items = re.split(r"[\s,;]+", str(value or ""))
    return sorted({str(item).strip().upper() for item in raw_items if str(item).strip()})


def _benchmark_summary(strategy_equity: list[dict[str, Any]], benchmark_equity: list[dict[str, Any]] | None, initial_capital: float) -> dict[str, Any]:
    """Return an exact-timestamp benchmark summary for a single symbol.

    Missing timestamps remain missing; no positional matching or forward fill
    is allowed. The payload is nested under a symbol's metrics so independent
    batch results retain per-symbol benchmark provenance without becoming a
    summed portfolio.
    """
    aligned = align_benchmark(strategy_equity, benchmark_equity)
    if aligned.get("status") != "AVAILABLE":
        return {"status": "UNAVAILABLE", "reason": aligned.get("reason", "BENCHMARK_DATA_MISSING"),
                "policy": "PRICE_RETURN_ONLY"}
    points = aligned.get("points") or []
    values = [float(point["benchmark_equity"]) for point in points]
    if not values or values[0] <= 0:
        return {"status": "UNAVAILABLE", "reason": "BENCHMARK_INVALID_INITIAL_EQUITY", "policy": "PRICE_RETURN_ONLY"}
    peak = values[0]
    max_drawdown = 0.0
    max_drawdown_pct = 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = value - peak
        max_drawdown = min(max_drawdown, drawdown)
        # Percentage drawdown is measured from the equity peak at the decline,
        # never from initial capital.  The latter can report impossible values
        # below -100% after a profitable benchmark run.
        max_drawdown_pct = min(max_drawdown_pct, drawdown / peak * 100.0 if peak > 0 else 0.0)
    benchmark_points = [{"timestamp": point["timestamp"], "equity": point["benchmark_equity"]} for point in points]
    # Benchmark metrics use the first comparable timestamp as the effective
    # initial capital.  This keeps a later-starting SPY series comparable to
    # the strategy window without importing prices from an earlier period.
    benchmark_metrics = performance_metrics(benchmark_points, initial_capital=values[0])
    return {
        "status": "AVAILABLE", "policy": "PRICE_RETURN_ONLY",
        "total_return_pct": (values[-1] / values[0] - 1.0) * 100.0,
        "max_drawdown": max_drawdown,
        "max_drawdown_pct": max_drawdown_pct,
        "cagr_pct": benchmark_metrics.get("cagr_pct"),
        "sharpe": benchmark_metrics.get("sharpe"),
        "sortino": benchmark_metrics.get("sortino"),
        "calmar": benchmark_metrics.get("calmar"),
        "volatility_pct": benchmark_metrics.get("volatility_pct"),
        "correlation": aligned.get("correlation"),
        "excess_return_pct": points[-1].get("excess_return_pct"),
        "relative_performance_pct": points[-1].get("excess_return_pct"),
        "coverage_status": aligned.get("coverage_status"),
        "matched_points": aligned.get("matched_points"),
        "strategy_points": aligned.get("strategy_points"),
        "coverage_ratio": aligned.get("coverage_ratio"),
        "coverage_warning": aligned.get("coverage_warning"),
        "initial_capital": float(initial_capital),
    }


class StrategyLabService:
    """A bounded, research-only job service.  It never starts broker work."""

    def __init__(self, database_path: Path | str, *, enabled: bool = False, max_concurrency: int = 1,
                 research_root: Path | str | None = None) -> None:
        self.enabled, self.max_concurrency = enabled, max(1, min(int(max_concurrency), 2))
        self.store = StrategyLabStore(database_path)
        self.research_cache = ResearchCache(research_root or DEFAULT_RESEARCH_ROOT)
        self.snapshots = DatasetSnapshotStore(research_root or DEFAULT_RESEARCH_ROOT)
        self.data = ReadOnlyHistoricalDataAdapter(loader=self.research_cache.load_store_bars, source="RESEARCH_OHLCV_CACHE")
        self.universes, self.strategies = UniverseRegistry(), StrategyRegistry()
        self._semaphore = threading.BoundedSemaphore(self.max_concurrency)
        self._threads: dict[str, threading.Thread] = {}
        self._indicator_cache: dict[tuple[str, str], dict[str, Any]] = {}

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "execution_isolation": "SIMULATION_ONLY", "data_adapter": self.data.source,
                "cache_mode": "OFFLINE_RESEARCH_CACHE", "snapshot_storage": str(self.snapshots.root),
                "max_concurrency": self.max_concurrency, "worker_model": "bounded in-process research queue"}

    def snapshots_status(self) -> dict[str, Any]:
        items = self.snapshots.list()
        for item in items:
            if item.get("snapshot_id"): item["referenced_by_runs"] = self.store.snapshot_references(item["snapshot_id"])
        return {"provider": "RESEARCH_OHLCV_CACHE", "mode": "CACHED_OFFLINE", "snapshots": items,
                "disk_bytes": self.snapshots.disk_usage(), "automatic_deletion": False}

    def create_snapshot_from_cache(self, request: dict[str, Any]) -> dict[str, Any]:
        """Promote one validated IBKR cache dataset into immutable research storage.

        This is deliberately cache-only. It never contacts TWS/IBKR, starts a
        historical request, or reads any production service. The worker owns
        acquisition; this endpoint only freezes an already validated result.
        """
        self._require_enabled()
        symbol = str(request.get("symbol") or "").strip().upper()
        timeframe = _canonical_timeframe(request.get("timeframe") or "1D")
        if not symbol:
            raise StrategyLabError("SNAPSHOT_SYMBOL_REQUIRED")
        if timeframe != "1D":
            raise StrategyLabError("SNAPSHOT_MATERIALIZATION_SUPPORTS_1D_ONLY")
        manifest = self.research_cache.manifest(symbol, timeframe)
        if not manifest:
            raise StrategyLabError(f"VALIDATED_CACHE_MANIFEST_NOT_FOUND: {symbol} {timeframe}")
        provider = str(manifest.get("provider") or manifest.get("provenance", {}).get("provider") or "").upper()
        validation = str(manifest.get("provenance", {}).get("validation_status") or "").upper()
        missing = manifest.get("missing_sessions") or []
        if "IBKR" not in provider:
            raise StrategyLabError(f"CACHE_PROVIDER_NOT_VALIDATED_IBKR: {symbol}")
        if not manifest.get("coverage_complete", False) or missing:
            raise StrategyLabError(f"CACHE_COVERAGE_INCOMPLETE: {symbol}")
        if validation and validation != "VALIDATED":
            raise StrategyLabError(f"CACHE_VALIDATION_NOT_PASSED: {symbol}")
        dataset = self.data.load(symbol, timeframe, None, None)
        provenance = dict(dataset.provenance)
        source_provenance = dict(manifest.get("provenance") or {})
        provenance.update({
            "source": manifest.get("provider") or "IBKR_TWS_RESEARCH_CLIENT",
            "provider": manifest.get("provider") or "IBKR_TWS_RESEARCH_CLIENT",
            "request": source_provenance.get("request"),
            "request_count": source_provenance.get("request_count"),
            "cache_manifest": manifest,
            "validation_status": "VALIDATED",
            "session_policy": manifest.get("rth_policy") or provenance.get("session_policy"),
            "adjustment_policy": manifest.get("adjustment_policy") or provenance.get("adjustment_policy"),
        })
        dataset = HistoricalDataset(dataset.symbol, dataset.timeframe, dataset.frame, dataset.fingerprint,
                                    list(dataset.quality_flags), provenance)
        contract = manifest.get("contract") or {
            "symbol": symbol, "security_type": "STK", "exchange": "SMART", "currency": "USD",
        }
        snapshot = self.snapshots.create(
            {symbol: dataset}, contracts={symbol: contract},
            last_completed_session=manifest.get("last_completed_session") or str(dataset.frame["date"].iloc[-1])[:10],
        )
        self.store.register_snapshot(snapshot)
        return {"status": "READY", "symbol": symbol, "timeframe": timeframe, "snapshot": snapshot,
                "network_attempted": False, "execution_isolation": "RESEARCH_SNAPSHOT_ONLY"}

    def data_status(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Return truthful cache/downloader state without contacting a provider."""
        observed = now or datetime.now(NY)
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=NY)
        eligible = last_completed_session(observed).isoformat()
        rows: list[dict[str, Any]] = []
        for path in sorted(self.research_cache.manifests.glob("*.json")):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rows.append({"key": path.stem, "status": "CORRUPTED_MANIFEST"})
                continue
            last_bar = str(item.get("end") or "")[:10] or None
            last_session = item.get("last_completed_session")
            complete_through = min(value for value in (last_bar, last_session) if value) if (last_bar or last_session) else None
            status = "CURRENT" if complete_through and complete_through >= eligible else "STALE"
            rows.append({**item, "status": status, "eligible_completed_session": eligible,
                         "stale_sessions_warning": None if status == "CURRENT" else "CACHE_NOT_CURRENT_THROUGH_LAST_COMPLETED_SESSION"})
        state_path = self.research_cache.root / "downloader-state.json"
        try:
            downloader = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        except (OSError, ValueError):
            downloader = {"status": "CORRUPTED_STATE"}
        return {"provider": "DEDICATED_IBKR_RESEARCH_SERVICE", "mode": "CACHED_OFFLINE",
                "network_attempted": False, "last_completed_session": eligible,
                "observed_at": observed.astimezone(timezone.utc).isoformat(), "coverage": rows,
                "downloader": {"enabled": False, "status": downloader.get("status", "DISABLED"),
                               "last_success": downloader.get("completed_at"), "next_update": "AFTER_HOURS_POLICY_CONTROLLED",
                               "errors": downloader.get("failures", [])},
                "warnings": ["OFFLINE_STATUS_ONLY", "STALE_DATA_DOES_NOT_AUTO_DISABLE_REPRODUCIBLE_RUNS"]}

    def snapshot_detail(self, snapshot_id: str) -> dict[str, Any]:
        item = self.snapshots.get(snapshot_id)
        return {**item, "referenced_by_runs": self.store.snapshot_references(snapshot_id)}

    def compare_run_snapshots(self, run_ids: list[str]) -> dict[str, Any]:
        selected = [str(item).strip() for item in run_ids if str(item).strip()]
        if len(selected) < 2 or len(selected) > 10:
            raise StrategyLabError("SNAPSHOT_COMPARISON_REQUIRES_2_TO_10_RUNS")
        rows = []
        for run_id in selected:
            run = self.store.get_run(run_id)
            if run is None: raise StrategyLabError(f"RUN_NOT_FOUND: {run_id}")
            snapshot_id = run.get("dataset_snapshot_id")
            rows.append({"run_id": run_id, "strategy_id": run.get("strategy_id"), "status": run.get("status"),
                         "snapshot_id": snapshot_id, "benchmark_snapshot_id": run.get("benchmark_snapshot_id"),
                         "result_fingerprint": run.get("result_fingerprint"), "metrics": run.get("metrics", {}),
                         "snapshot": self.snapshots.get(snapshot_id) if snapshot_id else None})
        snapshot_ids = {row["snapshot_id"] for row in rows}
        strategy_versions = {(self.store.get_run(run_id) or {}).get("strategy_version") for run_id in selected}
        parameters = {json.dumps((self.store.get_run(run_id) or {}).get("parameters", {}), sort_keys=True) for run_id in selected}
        execution_models = {(self.store.get_run(run_id) or {}).get("execution_model_version") for run_id in selected}
        warnings = []
        if len(snapshot_ids) != 1: warnings.append("RUNS_USE_DIFFERENT_IMMUTABLE_DATASETS")
        if len(strategy_versions) != 1: warnings.append("STRATEGY_VERSION_DIFFERS")
        if len(parameters) != 1: warnings.append("STRATEGY_PARAMETERS_DIFFER")
        if len(execution_models) != 1: warnings.append("EXECUTION_ASSUMPTIONS_DIFFER")
        return {"runs": rows, "same_dataset_snapshot": len(snapshot_ids) == 1,
                "differences": {"dataset": len(snapshot_ids) != 1, "strategy_version": len(strategy_versions) != 1,
                                "parameters": len(parameters) != 1, "execution_model": len(execution_models) != 1},
                "warnings": warnings, "warning": warnings[0] if warnings else None}

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise StrategyLabError("STRATEGY_LAB_DISABLED: set STRATEGY_LAB_ENABLED=true after migration/test approval")

    def preview_universe(self, request: dict[str, Any]) -> dict[str, Any]:
        self._require_enabled()
        preview = self.universes.preview(request)
        timeframe = _canonical_timeframe(request.get("timeframe") or "1D")
        coverage: dict[str, Any] = {}
        for contract in preview["contracts"]:
            symbol = contract["symbol"]
            try:
                dataset = self.data.load(symbol, timeframe, request.get("start"), request.get("end"))
                coverage[symbol] = {"status": "AVAILABLE", "bars": len(dataset.frame),
                                    "start": dataset.provenance["start"], "end": dataset.provenance["end"],
                                    "fingerprint": dataset.fingerprint}
            except Exception as exc:
                coverage[symbol] = {"status": "UNAVAILABLE", "reason": str(exc)}
        try:
            spy = self.data.load("SPY", timeframe, request.get("start"), request.get("end"))
            benchmark = {"SPY": {"status": "AVAILABLE", "bars": len(spy.frame), "start": spy.provenance["start"], "end": spy.provenance["end"]}}
        except Exception as exc:
            benchmark = {"SPY": {"status": "UNAVAILABLE", "reason": str(exc)}}
        preview["timeframe"] = timeframe
        preview["coverage"] = coverage
        preview["eligible_count"] = sum(row["status"] == "AVAILABLE" for row in coverage.values())
        preview["benchmark_coverage"] = benchmark
        preview["estimated_download"] = "0 bars: local cache read-only; network acquisition is disabled"
        return preview

    def preview_order_plans(self, strategy_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Return authoritative detector plans for audit, never simulated broker orders."""
        self._require_enabled()
        strategy = self.strategies.get(strategy_id)
        if not hasattr(strategy, "order_plan_rows"):
            raise StrategyLabError(f"ORDER_PLAN_PREVIEW_UNAVAILABLE: {strategy.metadata.strategy_id}")
        symbol = str(request.get("symbol") or "").strip().upper()
        if not symbol:
            raise StrategyLabError("ORDER_PLAN_PREVIEW_REQUIRES_SYMBOL")
        timeframe = _canonical_timeframe(request.get("timeframe") or "1D")
        if timeframe not in strategy.metadata.supported_timeframes:
            raise StrategyLabError(f"STRATEGY_TIMEFRAME_UNSUPPORTED: {timeframe}")
        params = strategy.validate_params(request.get("parameters"))
        dataset = self.data.load(symbol, timeframe, request.get("start"), request.get("end"))
        plans = strategy.order_plan_rows(dataset.frame, params)
        return {
            "strategy_id": strategy.metadata.strategy_id,
            "strategy_version": strategy.metadata.semantic_version,
            "readiness": strategy.metadata.readiness,
            "execution_status": "PARITY_BLOCKED",
            "reason": strategy.metadata.availability_reason,
            "symbol": symbol, "timeframe": timeframe,
            "data_provenance": dataset.provenance, "data_fingerprint": dataset.fingerprint,
            "plans": plans.to_dict(orient="records"),
        }

    def data_coverage(self, request: dict[str, Any]) -> dict[str, Any]:
        """Return cache-only coverage and fingerprints for an immutable request."""
        self._require_enabled()
        preview = self.preview_universe(request)
        return {"source": self.data.source, "network_enabled": False, "adjustment_policy": self.data.adjustment_policy,
                "return_policy": self.data.return_policy, "timeframe": preview.get("timeframe"),
                "symbols": preview.get("coverage", {}), "benchmark": preview.get("benchmark_coverage", {}),
                "warnings": ["LOCAL_CACHE_ONLY", "HISTORICAL_PROVIDER_UNAVAILABLE: no verified read-only IBKR ingestion interface is enabled"]}

    def provider_diagnostics(self) -> dict[str, Any]:
        """Describe only standalone capabilities without inspecting production files."""
        return {"local_cache": {"available": True, "adapter": self.data.source, "read_only": True},
                "ibkr_tws": {"interface_discovered": True, "method": "strategy_lab.collector.ibkr_client.IBKRHistoricalClient", "enabled_for_strategy_lab": False, "network_attempted": False, "reason": "Standalone historical-only adapter; explicit one-shot activation required."},
                "nasdaq": {"interface_discovered": False, "configured": False, "enabled_for_strategy_lab": False, "reason": "No Nasdaq provider is part of the standalone application."},
                "client_portal": {"interface_discovered": False, "enabled_for_strategy_lab": False, "reason": "No Client Portal adapter is part of the standalone application."},
                "chatgpt_connector": {"interface_discovered": False, "enabled_for_strategy_lab": False, "reason": "No external connector is part of the standalone application."},
                "status": "LOCAL_CACHE_ONLY"}

    def create_ingestion_job(self, request: dict[str, Any]) -> dict[str, Any]:
        """Persist a fail-closed ingestion request without touching broker services."""
        self._require_enabled()
        frozen = {"symbols": _canonical_ingestion_symbols(request.get("symbols")), "timeframe": _canonical_timeframe(request.get("timeframe", "1D")), "start": request.get("start"), "end": request.get("end"), "provider": "VERIFIED_PROVIDER_REQUIRED"}
        if not frozen["symbols"]:
            raise StrategyLabError("INGESTION_SYMBOLS_REQUIRED")
        if frozen["timeframe"] not in {"1D", "1H", "15m", "5m", "1m", "1W"}:
            raise StrategyLabError(f"UNSUPPORTED_TIMEFRAME: {frozen['timeframe']}")
        requested_key = str(request.get("idempotency_key") or "").strip()
        frozen["idempotency_key"] = requested_key or "request:" + hashlib.sha256(json.dumps(frozen, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        try:
            ingestion_id, created = self.store.create_ingestion_job(str(uuid4()), frozen)
        except ValueError as exc:
            if str(exc) == "IDEMPOTENCY_KEY_CONFLICT":
                raise StrategyLabError("IDEMPOTENCY_KEY_CONFLICT") from exc
            raise
        if not created:
            existing = self.store.get_ingestion_job(ingestion_id) or {}
            return {"ingestion_id": ingestion_id, "status": existing.get("status", "FAILED"), "error": existing.get("error", {}), "network_attempted": False, "created": False, "idempotent_replay": True}
        error = {"code": "HISTORICAL_PROVIDER_UNAVAILABLE", "message": "No verified read-only local IBKR/TWS historical interface is enabled; network acquisition was not attempted."}
        self.store.finish_ingestion_job(ingestion_id, "FAILED", result={"network_attempted": False, "cache_preserved": True}, error=error)
        return {"ingestion_id": ingestion_id, "status": "FAILED", "error": error, "network_attempted": False, "created": True, "idempotent_replay": False}

    @staticmethod
    def _validate_date_range(config: dict[str, Any]) -> None:
        """Reject malformed or reversed research windows before any data load."""
        start, end = config.get("start"), config.get("end")
        if start is None and end is None:
            return
        try:
            parsed_start = pd.Timestamp(start) if start is not None else None
            parsed_end = pd.Timestamp(end) if end is not None else None
        except (TypeError, ValueError) as exc:
            raise StrategyLabError("INVALID_DATE_RANGE") from exc
        if parsed_start is not None and parsed_end is not None:
            try:
                reversed_range = parsed_start > parsed_end
            except TypeError as exc:
                raise StrategyLabError("INVALID_DATE_RANGE") from exc
            if reversed_range:
                raise StrategyLabError("INVALID_DATE_RANGE")

    def _validate_config(self, request: dict[str, Any]) -> tuple[dict[str, Any], Any, dict[str, Any]]:
        mode = str(request.get("mode") or "single")
        if mode not in {"single", "independent_batch", "portfolio"}:
            raise StrategyLabError("INVALID_RUN_MODE")
        config = dict(request.get("config") or {})
        config["initial_capital"] = float(config.get("initial_capital", 10_000))
        config["commission_bps"] = float(config.get("commission_bps", 1))
        config["slippage_bps"] = float(config.get("slippage_bps", 0))
        config["allocation_pct"] = float(config.get("allocation_pct", 100 if mode != "portfolio" else 20))
        config["allow_long"] = bool(config.get("allow_long", True)); config["allow_short"] = bool(config.get("allow_short", False))
        if config["initial_capital"] <= 0 or config["commission_bps"] < 0 or config["slippage_bps"] < 0:
            raise StrategyLabError("INVALID_COST_OR_CAPITAL_CONFIGURATION")
        strategy = self.strategies.get(str(request.get("strategy_id") or "gaussian_channel"))
        if strategy.metadata.readiness != "RUNNABLE":
            reason = strategy.metadata.availability_reason or strategy.metadata.execution_model
            raise StrategyLabError(f"STRATEGY_NOT_RUNNABLE: {strategy.metadata.strategy_id}: {reason}")
        if config["allow_short"]:
            # There is no verified borrow/locate/financing/margin model in V1.
            # Refusing this is safer than turning cash proceeds into leverage.
            raise StrategyLabError("SHORT_BORROW_MODEL_UNAVAILABLE")
        params = strategy.validate_params(request.get("parameters"))
        timeframe = _canonical_timeframe(config.get("timeframe"))
        if timeframe not in strategy.metadata.supported_timeframes:
            raise StrategyLabError(f"STRATEGY_TIMEFRAME_UNSUPPORTED: {timeframe}")
        config["timeframe"] = timeframe
        return config, strategy, params

    def create_run(self, request: dict[str, Any]) -> dict[str, Any]:
        if not self.enabled:
            raise StrategyLabError("STRATEGY_LAB_DISABLED: set STRATEGY_LAB_ENABLED=true after migration/test approval")
        request = dict(request)
        snapshot_mode = str(request.get("snapshot_mode") or "LATEST_AVAILABLE_DATA").upper()
        if snapshot_mode == "ORIGINAL_SNAPSHOT":
            original = self.store.get_run(str(request.get("original_run_id") or ""))
            if not original or not original.get("dataset_snapshot_id"): raise StrategyLabError("ORIGINAL_RUN_SNAPSHOT_UNAVAILABLE")
            request.update({"mode": original["mode"], "strategy_id": original["strategy_id"],
                            "parameters": original["parameters"], "config": original["config"],
                            "universe": original["universe"], "snapshot_id": original["dataset_snapshot_id"],
                            "benchmark_snapshot_id": original.get("benchmark_snapshot_id")})
        elif snapshot_mode != "LATEST_AVAILABLE_DATA":
            raise StrategyLabError("SNAPSHOT_MODE_UNSUPPORTED")
        config, strategy, params = self._validate_config(request)
        if snapshot_mode == "ORIGINAL_SNAPSHOT":
            if original.get("strategy_version") != strategy.metadata.semantic_version:
                raise StrategyLabError("ORIGINAL_SNAPSHOT_COMPATIBILITY_UNAVAILABLE: strategy version changed")
            if original.get("engine_version") not in {None, "STRATEGY_LAB_V1.4.3B"}:
                raise StrategyLabError("ORIGINAL_SNAPSHOT_COMPATIBILITY_UNAVAILABLE: engine version changed")
        universe_request = dict(request.get("universe") or {})
        config["start"] = config.get("start") or universe_request.get("start")
        config["end"] = config.get("end") or universe_request.get("end")
        self._validate_date_range(config)
        universe = dict(universe_request) if snapshot_mode == "ORIGINAL_SNAPSHOT" else self.preview_universe(
            {**universe_request, "timeframe": config["timeframe"], "start": config.get("start"), "end": config.get("end")}
        )
        if str(request.get("mode") or "single") == "single" and universe["count"] != 1:
            raise StrategyLabError("SINGLE_MODE_REQUIRES_EXACTLY_ONE_RESOLVED_SYMBOL")
        if universe["count"] > 50 and not bool(request.get("confirm_large_run", False)):
            raise StrategyLabError("LARGE_RUN_CONFIRMATION_REQUIRED: explicit confirmation is required above 50 symbols")
        contracts_by_symbol = {item["symbol"]: item for item in universe["contracts"]}
        if snapshot_mode == "ORIGINAL_SNAPSHOT":
            snapshot = self.snapshots.get(str(request["snapshot_id"]))
            benchmark_snapshot = self.snapshots.get(str(request["benchmark_snapshot_id"])) if request.get("benchmark_snapshot_id") else None
        else:
            frozen_datasets = {}
            for contract in universe["contracts"]:
                frozen_datasets[contract["symbol"]] = self.data.load(contract["symbol"], config["timeframe"], config.get("start"), config.get("end"))
            last_session = max(pd.Timestamp(item.frame["date"].iloc[-1]).date() for item in frozen_datasets.values()).isoformat()
            snapshot = self.snapshots.create(frozen_datasets, contracts=contracts_by_symbol, last_completed_session=last_session)
            benchmark_snapshot = None
            try:
                spy = self.data.load("SPY", config["timeframe"], config.get("start"), config.get("end"))
                benchmark_snapshot = self.snapshots.create({"SPY": spy}, contracts={"SPY": {"symbol": "SPY"}},
                                                           last_completed_session=pd.Timestamp(spy.frame["date"].iloc[-1]).date().isoformat(), benchmark_symbol="SPY")
            except Exception:
                pass
        self.store.register_snapshot(snapshot)
        if benchmark_snapshot: self.store.register_snapshot(benchmark_snapshot)
        version = strategy.metadata.semantic_version
        code_hash = next(item["code_hash"] for item in self.strategies.infos() if item["strategy_id"] == strategy.metadata.strategy_id)
        frozen = {"mode": request.get("mode", "single"), "strategy": strategy.metadata.strategy_id, "version": version, "params": params, "config": config, "universe": universe,
                  "dataset_snapshot_id": snapshot["snapshot_id"], "benchmark_snapshot_id": benchmark_snapshot["snapshot_id"] if benchmark_snapshot else None}
        # ``snapshot_at`` is audit metadata, not request identity.  Exclude it
        # from the retry fingerprint so an identical request does not create a
        # duplicate run merely because preview was called milliseconds later.
        identity_universe = dict(universe)
        identity_universe.pop("snapshot_at", None)
        identity_frozen = {**frozen, "universe": identity_universe}
        idempotency_key = hashlib.sha256(json.dumps(identity_frozen, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        run_id = str(uuid4())
        row = {"run_id": run_id, "idempotency_key": idempotency_key, "mode": frozen["mode"], "progress_total": universe["count"],
               "strategy_id": strategy.metadata.strategy_id, "strategy_version": version, "strategy_hash": code_hash,
               "parameters": params, "config": config, "universe": universe,
               "provenance": {"software": "strategy-lab-v1", "data_adapter": self.data.source, "return_policy": self.data.return_policy,
                              "timezone": "America/New_York", "fill_policy": "BAR_CLOSE_SIGNAL_NEXT_BAR_OPEN", "orders": "SIMULATED_ONLY",
                              "dataset_snapshot_id": snapshot["snapshot_id"], "data_as_of": snapshot["data_as_of"],
                              "last_completed_session": snapshot.get("last_completed_session")},
               "warnings": list(universe.get("warnings", [])) + ["PRICE_RETURN_ONLY", "NO_LIVE_OR_PAPER_ORDER_PATH"],
               "created_at": datetime.now(timezone.utc).isoformat(), "dataset_snapshot_id": snapshot["snapshot_id"],
               "benchmark_snapshot_id": benchmark_snapshot["snapshot_id"] if benchmark_snapshot else None,
               "execution_model_version": "BAR_ENGINE_V1", "engine_version": "STRATEGY_LAB_V1.4.3B", "random_seed": 0}
        run_id, created = self.store.create_run(row)
        if created:
            self.store.link_run_snapshot(run_id, snapshot["snapshot_id"], "DATA")
            if benchmark_snapshot: self.store.link_run_snapshot(run_id, benchmark_snapshot["snapshot_id"], "BENCHMARK")
            thread = threading.Thread(target=self._run, args=(run_id, config, strategy, params, universe, frozen["mode"], snapshot["snapshot_id"], benchmark_snapshot["snapshot_id"] if benchmark_snapshot else None), name=f"strategy-lab-{run_id[:8]}", daemon=True)
            self._threads[run_id] = thread; thread.start()
        return {
            "run_id": run_id,
            "created": created,
            "idempotent_replay": not created,
            "status": self.store.get_run(run_id)["status"],
        }

    def _run(self, run_id: str, config: dict[str, Any], strategy: Any, params: dict[str, Any], universe: dict[str, Any], mode: str,
             snapshot_id: str, benchmark_snapshot_id: str | None) -> None:
        with self._semaphore:
            warnings = list(universe.get("warnings", [])) + ["PRICE_RETURN_ONLY", "NO_LIVE_OR_PAPER_ORDER_PATH"]
            results: dict[str, Any] = {}; all_trades: list[Any] = []; all_equity: list[dict[str, Any]] = []; datasets: dict[str, Any] = {}
            try:
                self.store.update_run(run_id, "FETCHING_DATA")
                for current, contract in enumerate(universe["contracts"], start=1):
                    if self.store.cancelled(run_id): raise RuntimeError("CANCELLED")
                    symbol = contract["symbol"]
                    try:
                        dataset = self.snapshots.load(snapshot_id, symbol)
                        if len(dataset.frame) <= strategy.metadata.warmup_bars + 1:
                            raise StrategyLabError(f"INSUFFICIENT_WARMUP: {len(dataset.frame)} bars, need > {strategy.metadata.warmup_bars + 1}")
                        signals = strategy.signals(dataset.frame, params)
                        datasets[symbol] = (dataset, signals, contract)
                        self.store.save_symbol(run_id, symbol, contract["contract_id"], "READY", fingerprint=dataset.fingerprint,
                                               start=dataset.provenance["start"], end=dataset.provenance["end"])
                    except Exception as exc:
                        self.store.save_symbol(run_id, symbol, contract["contract_id"], "FAILED", error=exc)
                        warnings.append(f"{symbol}: {exc}")
                    self.store.update_run(run_id, "FETCHING_DATA", progress_current=current, warnings=warnings)
                if not datasets:
                    raise StrategyLabError("NO_SYMBOLS_WITH_USABLE_CACHED_DATA")
                self.store.update_run(run_id, "RUNNING", progress_current=0, warnings=warnings)
                spy_frame = None
                try:
                    spy_frame = self.snapshots.load(benchmark_snapshot_id, "SPY").frame if benchmark_snapshot_id else None
                except Exception as exc:
                    warnings.append(f"SPY_BENCHMARK_UNAVAILABLE: {exc}")
                if mode == "portfolio":
                    compact = {symbol: (data.frame, signals) for symbol, (data, signals, _) in datasets.items()}
                    result = simulate_portfolio(compact, config, lambda: self.store.cancelled(run_id))
                    all_trades, all_equity = result["trades"], result["equity"]
                    portfolio_metrics = dict(result["metrics"])
                    portfolio_metrics["benchmarks"] = {
                        "SPY": _benchmark_summary(all_equity, buy_and_hold(spy_frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"]) if spy_frame is not None else None, config["initial_capital"]),
                    }
                    results["portfolio"] = portfolio_metrics
                    for symbol, (dataset, _, contract) in datasets.items(): self.store.save_symbol(run_id, symbol, contract["contract_id"], "COMPLETED", fingerprint=dataset.fingerprint, start=dataset.provenance["start"], end=dataset.provenance["end"])
                else:
                    for current, (symbol, (dataset, signals, contract)) in enumerate(sorted(datasets.items()), start=1):
                        result = simulate_symbol(symbol, dataset.frame, signals, config, lambda: self.store.cancelled(run_id))
                        symbol_metrics = dict(result["metrics"])
                        buy_curve = buy_and_hold(dataset.frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"])
                        symbol_metrics["benchmarks"] = {
                            "BUY_AND_HOLD": _benchmark_summary(result["equity"], buy_curve, config["initial_capital"]),
                            "SPY": _benchmark_summary(result["equity"], buy_and_hold(spy_frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"]) if spy_frame is not None else None, config["initial_capital"]),
                        }
                        results[symbol] = symbol_metrics; all_trades.extend(result["trades"])
                        if mode == "single": all_equity = result["equity"]
                        self.store.save_symbol(run_id, symbol, contract["contract_id"], "COMPLETED", fingerprint=dataset.fingerprint,
                                               start=dataset.provenance["start"], end=dataset.provenance["end"], metrics=result["metrics"])
                        self.store.update_run(run_id, "RUNNING", progress_current=current, warnings=warnings)
                    if mode == "independent_batch":
                        values = [item["total_return_pct"] for item in results.values()]
                        results = {"independent_batch": {"symbols_completed": len(values), "median_return_pct": float(np.median(values)),
                                   "profitable_symbol_pct": sum(value > 0 for value in values) / len(values) * 100,
                                   "warning": "Independent accounts are not a deployable combined portfolio."}, "per_symbol": results}
                # comparable benchmarks use only the single symbol's frozen cached bars.
                spy_curve = buy_curve = None
                if mode in {"single", "portfolio"}:
                    selected = next(iter(datasets.values()))[0]
                    if mode == "single":
                        buy_curve = buy_and_hold(selected.frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"])
                    if spy_frame is not None:
                        spy_curve = buy_and_hold(spy_frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"])
                self.store.update_run(run_id, "ANALYZING", warnings=warnings)
                self.store.save_results(run_id, all_trades, all_equity, spy_curve, buy_curve)
                final_status = "COMPLETED" if len(datasets) == universe["count"] else "PARTIAL"
                self.store.update_run(run_id, final_status, progress_current=len(datasets), metrics=results, warnings=warnings)
            except Exception as exc:
                if str(exc) == "CANCELLED": self.store.update_run(run_id, "CANCELLED", warnings=warnings)
                else: self.store.update_run(run_id, "FAILED", warnings=warnings, error={"code": type(exc).__name__, "message": str(exc)})

    def export_csv(self, run_id: str) -> str:
        rows = self.store.trades(run_id)
        if not rows: return "trade_id,symbol,side,entry_time,exit_time,net_pnl\n"
        columns = ["trade_id", "symbol", "side", "entry_time", "entry_price", "exit_time", "exit_price", "quantity", "gross_pnl", "net_pnl", "commission", "exit_reason"]
        return "\n".join([",".join(columns), *[",".join(str(row.get(column, "") or "") for column in columns) for row in rows]]) + "\n"

    def create_comparison(self, request: dict[str, Any]) -> dict[str, Any]:
        """Queue a deterministic multi-strategy comparison experiment.

        Comparisons reuse the existing Strategy Lab simulator and data adapter;
        they do not create broker objects or mutate production strategy state.
        """
        if not self.enabled:
            raise StrategyLabError("STRATEGY_LAB_DISABLED")
        mode = str(request.get("mode") or "same_symbol")
        if mode not in {"same_symbol", "same_strategy", "matrix", "portfolio"}:
            raise StrategyLabError("INVALID_COMPARISON_MODE")
        strategy_ids = [str(item).upper() for item in (request.get("strategy_ids") or [request.get("strategy_id", "GAUSSIAN_CHANNEL")])]
        strategy_ids = list(dict.fromkeys(strategy_ids))
        if not strategy_ids or len(strategy_ids) > 5:
            raise StrategyLabError("COMPARISON_STRATEGY_LIMIT_EXCEEDED: maximum is 5")
        strategies = [self.strategies.get(item) for item in strategy_ids]
        blocked = [item.metadata.strategy_id for item in strategies if item.metadata.readiness != "RUNNABLE"]
        if blocked:
            raise StrategyLabError(f"STRATEGY_NOT_RUNNABLE: {','.join(blocked)}")
        universe_request = dict(request.get("universe") or {})
        if request.get("symbols") and not universe_request:
            universe_request = {"source": "CUSTOM", "symbols": request["symbols"]}
        preview = self.preview_universe({**universe_request, "timeframe": (request.get("config") or {}).get("timeframe", "1D"), "start": request.get("start"), "end": request.get("end")})
        if mode == "same_symbol" and preview["count"] != 1:
            raise StrategyLabError("SAME_SYMBOL_COMPARISON_REQUIRES_EXACTLY_ONE_SYMBOL")
        if preview["count"] == 0 or preview["count"] > 100:
            raise StrategyLabError("COMPARISON_SYMBOL_LIMIT_OR_EMPTY_UNIVERSE")
        config = {"initial_capital": float((request.get("config") or {}).get("initial_capital", 10_000)),
                  "commission_bps": float((request.get("config") or {}).get("commission_bps", 1)),
                  "slippage_bps": float((request.get("config") or {}).get("slippage_bps", 0)),
                  "allocation_pct": float((request.get("config") or {}).get("allocation_pct", 20 if mode == "portfolio" else 100)),
                  "allow_long": bool((request.get("config") or {}).get("allow_long", True)),
                  "allow_short": bool((request.get("config") or {}).get("allow_short", False)),
                  "max_positions": int((request.get("config") or {}).get("max_positions", 5)),
                  "liquidate_at_end": bool((request.get("config") or {}).get("liquidate_at_end", True)),
                  "timeframe": _canonical_timeframe((request.get("config") or {}).get("timeframe", "1D")),
                  "start": request.get("start"), "end": request.get("end")}
        if config["initial_capital"] <= 0 or config["commission_bps"] < 0 or config["slippage_bps"] < 0:
            raise StrategyLabError("INVALID_COMPARISON_COST_OR_CAPITAL")
        if config["allow_short"]:
            raise StrategyLabError("SHORT_BORROW_MODEL_UNAVAILABLE")
        params_by_strategy = dict(request.get("parameters") or {})
        comparison_datasets = {item["symbol"]: self.data.load(item["symbol"], config["timeframe"], config.get("start"), config.get("end"))
                               for item in preview["contracts"]}
        comparison_last_session = max(pd.Timestamp(item.frame["date"].iloc[-1]).date() for item in comparison_datasets.values()).isoformat()
        comparison_snapshot = self.snapshots.create(comparison_datasets,
            contracts={item["symbol"]: item for item in preview["contracts"]}, last_completed_session=comparison_last_session)
        self.store.register_snapshot(comparison_snapshot)
        benchmark_snapshot = None
        try:
            spy_dataset = self.data.load("SPY", config["timeframe"], config.get("start"), config.get("end"))
            benchmark_snapshot = self.snapshots.create({"SPY": spy_dataset}, contracts={"SPY": {"symbol": "SPY"}},
                                                       last_completed_session=pd.Timestamp(spy_dataset.frame["date"].iloc[-1]).date().isoformat(),
                                                       benchmark_symbol="SPY")
            self.store.register_snapshot(benchmark_snapshot)
        except Exception:
            benchmark_snapshot = None
        frozen = {"mode": mode, "strategy_ids": strategy_ids, "parameters": params_by_strategy, "config": config, "universe": preview,
                  "dataset_snapshot_id": comparison_snapshot["snapshot_id"],
                  "benchmark_snapshot_id": benchmark_snapshot["snapshot_id"] if benchmark_snapshot else None,
                  "data_as_of": comparison_snapshot["data_as_of"]}
        key = hashlib.sha256(json.dumps(frozen, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        comparison_id, created = self.store.create_comparison(str(uuid4()), key, frozen)
        if created:
            thread = threading.Thread(target=self._comparison_worker_bounded, args=(comparison_id, frozen), name=f"strategy-lab-cmp-{comparison_id[:8]}", daemon=True)
            self._threads[comparison_id] = thread
            thread.start()
        return {"comparison_id": comparison_id, "created": created, "idempotent_replay": not created, "status": self.store.get_comparison(comparison_id)["status"]}

    def _comparison_worker(self, comparison_id: str, frozen: dict[str, Any]) -> None:
        try:
            self.store.finish_comparison(comparison_id, "RUNNING", result={"progress": 0, "total": len(frozen["strategy_ids"])})
            config = frozen["config"]
            symbols = [item["symbol"] for item in frozen["universe"]["contracts"]]
            datasets: dict[str, Any] = {}
            failures: list[dict[str, Any]] = []
            for symbol in symbols:
                try:
                    dataset = self.snapshots.load(frozen["dataset_snapshot_id"], symbol)
                    datasets[symbol] = dataset
                except Exception as exc:
                    failures.append({"symbol": symbol, "status": "FAILED", "reason": str(exc)})
            rows: list[dict[str, Any]] = []
            benchmarks: dict[str, Any] = {}
            spy_dataset = None
            try:
                if not frozen.get("benchmark_snapshot_id"):
                    raise StrategyLabError("SPY_BENCHMARK_UNAVAILABLE")
                spy_dataset = self.snapshots.load(frozen["benchmark_snapshot_id"], "SPY")
            except Exception as exc:
                benchmarks["SPY"] = {"status": "UNAVAILABLE", "reason": str(exc)}
            for strategy_id in frozen["strategy_ids"]:
                strategy = self.strategies.get(strategy_id)
                params = strategy.validate_params(frozen["parameters"].get(strategy_id) or frozen["parameters"].get(strategy_id.lower()) or {})
                prepared: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
                for symbol, dataset in datasets.items():
                    try:
                        if len(dataset.frame) <= strategy.metadata.warmup_bars + 1:
                            raise StrategyLabError(f"INSUFFICIENT_WARMUP: {len(dataset.frame)} bars")
                        prepared[symbol] = (dataset.frame, strategy.signals(dataset.frame, params))
                    except Exception as exc:
                        failures.append({"strategy_id": strategy_id, "symbol": symbol, "status": "FAILED", "reason": str(exc)})
                if frozen["mode"] == "portfolio":
                    result = simulate_portfolio(prepared, config) if prepared else {"trades": [], "equity": [], "metrics": {}}
                    advanced = performance_metrics(result["equity"], result["trades"], initial_capital=config["initial_capital"])
                    rows.append({"strategy_id": strategy_id, "mode": "portfolio", "symbols": list(prepared), "metrics": {**result["metrics"], "advanced": advanced}, "trades": len(result["trades"])})
                    continue
                for symbol, (frame, signals) in prepared.items():
                    result = simulate_symbol(symbol, frame, signals, config)
                    advanced = performance_metrics(result["equity"], result["trades"], initial_capital=config["initial_capital"])
                    row = {"strategy_id": strategy_id, "symbol": symbol, "mode": frozen["mode"], "metrics": {**result["metrics"], "advanced": advanced}, "trades": len(result["trades"])}
                    buy_curve = buy_and_hold(frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"])
                    row["buy_and_hold"] = performance_metrics(buy_curve, initial_capital=config["initial_capital"])
                    if spy_dataset is not None:
                        spy_curve = buy_and_hold(spy_dataset.frame, config["initial_capital"], config["commission_bps"], config["slippage_bps"])
                        row["spy"] = performance_metrics(spy_curve, initial_capital=config["initial_capital"])
                        row["benchmark_alignment"] = align_benchmark(result["equity"], spy_curve)
                    else:
                        row["spy"] = {"status": "UNAVAILABLE", "reason": benchmarks["SPY"]["reason"]}
                    rows.append(row)
            aggregate = aggregate_symbol_metrics([{"status": "COMPLETED", "metrics": row["metrics"]} for row in rows if row.get("symbol")])
            result = {"mode": frozen["mode"], "rows": rows, "failures": failures, "aggregate": aggregate,
                      "benchmarks": benchmarks or {"SPY": {"status": "AVAILABLE"}},
                      "provenance": {"data_adapter": self.data.source, "return_policy": self.data.return_policy, "fill_policy": "BAR_CLOSE_SIGNAL_NEXT_BAR_OPEN", "research_only": True}}
            self.store.finish_comparison(comparison_id, "COMPLETED" if not failures else "PARTIAL", result=result)
        except Exception as exc:
            self.store.finish_comparison(comparison_id, "FAILED", error={"code": type(exc).__name__, "message": str(exc)})

    def _comparison_worker_bounded(self, comparison_id: str, frozen: dict[str, Any]) -> None:
        """Run comparisons through the same bounded research semaphore as backtests."""
        with self._semaphore:
            self._comparison_worker(comparison_id, frozen)

    def export_comparison_csv(self, comparison_id: str) -> str:
        comparison = self.store.get_comparison(comparison_id)
        if comparison is None:
            raise StrategyLabError("COMPARISON_NOT_FOUND")
        rows = comparison.get("result", {}).get("rows", [])
        columns = ["strategy_id", "symbol", "mode", "total_return_pct", "max_drawdown_pct", "closed_trades", "win_rate_pct", "profit_factor"]
        output = [",".join(columns)]
        for row in rows:
            metrics = row.get("metrics", {}).get("advanced", row.get("metrics", {}))
            output.append(",".join(str(value if value is not None else "") for value in (
                row.get("strategy_id", ""), row.get("symbol", ""), row.get("mode", ""), metrics.get("total_return_pct", ""),
                metrics.get("max_drawdown_pct", ""), metrics.get("closed_trades", row.get("trades", "")), metrics.get("win_rate_pct", ""), metrics.get("profit_factor", ""),
            )))
        return "\n".join(output) + "\n"

    def chart_data(self, run_id: str, symbol: str, *, max_points: int = 1_000) -> dict[str, Any]:
        """Read back actual cached OHLC and persisted simulated trade markers.

        Display downsampling never changes persisted metrics or fills.  This
        endpoint is unavailable for a symbol outside the immutable run snapshot.
        """
        run = self.store.get_run(run_id)
        if run is None:
            raise StrategyLabError("RUN_NOT_FOUND")
        selected = str(symbol).strip().upper()
        contracts = run["universe"].get("contracts", [])
        if selected not in {str(item.get("symbol", "")).upper() for item in contracts}:
            raise StrategyLabError("SYMBOL_NOT_IN_RUN_SNAPSHOT")
        config = run["config"]
        if not run.get("dataset_snapshot_id"): raise StrategyLabError("RUN_SNAPSHOT_UNAVAILABLE")
        dataset = self.snapshots.load(run["dataset_snapshot_id"], selected)
        raw = dataset.frame
        step = max(1, int(np.ceil(len(raw) / max(1, min(int(max_points), 2_000)))))
        bars = raw.iloc[::step]
        trades = [item for item in self.store.trades(run_id) if item["symbol"].upper() == selected]
        indicator_payload = self.indicator_data(run_id, selected, max_points=max_points)
        return {
            "run_id": run_id, "symbol": selected, "timeframe": config["timeframe"],
            "display_downsample": step, "underlying_bars": len(raw),
            "bars": [{"timestamp": pd.Timestamp(row["date"]).isoformat(), "open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]), "close": float(row["close"]), "volume": float(row["volume"])} for _, row in bars.iterrows()],
            "trades": trades, "indicators": indicator_payload["indicators"], "data_provenance": dataset.provenance,
        }

    def indicator_data(self, run_id: str, symbol: str, *, max_points: int = 2_000) -> dict[str, Any]:
        """Return the authoritative Python strategy series for a frozen run.

        Results are cached by immutable run/symbol identity, so chart panning
        never invokes a second JavaScript implementation or repeats a full
        calculation for every viewport request.
        """
        run = self.store.get_run(run_id)
        if run is None:
            raise StrategyLabError("RUN_NOT_FOUND")
        selected = str(symbol).strip().upper()
        if selected not in {str(item.get("symbol", "")).upper() for item in run["universe"].get("contracts", [])}:
            raise StrategyLabError("SYMBOL_NOT_IN_RUN_SNAPSHOT")
        cache_key = (run_id, selected)
        cached = self._indicator_cache.get(cache_key)
        if cached is not None:
            return {**cached, "display_downsample": max(1, int(cached["underlying_points"] / max(1, min(int(max_points), 2_000))))}
        strategy = self.strategies.get(run["strategy_id"])
        params = strategy.validate_params(run.get("parameters") or {})
        if not run.get("dataset_snapshot_id"): raise StrategyLabError("RUN_SNAPSHOT_UNAVAILABLE")
        dataset = self.snapshots.load(run["dataset_snapshot_id"], selected)
        signals = strategy.signals(dataset.frame, params)
        fields = [field for field in signals.columns if field not in {"long_entry", "long_exit", "short_entry", "short_exit", "bmsb_observation_time"} and not field.endswith("reason") and not field.endswith("_time")]
        rows = []
        for index, row in dataset.frame.iterrows():
            signal = signals.iloc[index]
            values = {field: (float(signal[field]) if pd.notna(signal[field]) and isinstance(signal[field], (int, float, np.number)) else None) for field in fields}
            availability = signal.get("bmsb_observation_time") if "bmsb_observation_time" in signal and signal.get("bmsb_observation_time") else pd.Timestamp(row["date"]).isoformat()
            rows.append({"timestamp": pd.Timestamp(row["date"]).isoformat(), "availability_timestamp": availability, "values": values})
        payload = {"run_id": run_id, "strategy_id": strategy.metadata.strategy_id, "strategy_version": strategy.metadata.semantic_version,
                   "symbol": selected, "calculation_timeframe": run["config"]["timeframe"], "indicators": [{"name": field, "points": [
                       {"timestamp": item["timestamp"], "availability_timestamp": item["availability_timestamp"], "value": item["values"].get(field)} for item in rows if item["values"].get(field) is not None
                   ]} for field in fields], "underlying_points": len(rows), "data_provenance": dataset.provenance}
        self._indicator_cache[cache_key] = payload
        return {**payload, "display_downsample": max(1, int(len(rows) / max(1, min(int(max_points), 2_000))))}

    def run_analytics(self, run_id: str) -> dict[str, Any]:
        """Return persisted metrics plus chart-ready equity/drawdown series."""
        run = self.store.get_run(run_id)
        if run is None:
            raise StrategyLabError("RUN_NOT_FOUND")
        points = self.store.equity(run_id)
        metrics = run.get("metrics") or {}
        if run.get("mode") == "portfolio":
            benchmark_details = (metrics.get("portfolio") or {}).get("benchmarks") or {}
        elif run.get("mode") == "single":
            benchmark_details = (metrics.get(run.get("strategy_id")) or {}).get("benchmarks") or {}
        else:
            benchmark_details = {}
        return {"run_id": run_id, "status": run["status"], "metrics": metrics, "equity": points,
                "drawdown": [{"timestamp": item["timestamp"], "drawdown": item.get("drawdown", 0.0), "equity": item.get("equity")} for item in points],
                "benchmarks": {"SPY": "AVAILABLE" if any(item.get("benchmark_spy") is not None for item in points) else "SPY_BENCHMARK_UNAVAILABLE",
                               "BUY_AND_HOLD": "AVAILABLE" if any(item.get("benchmark_buy_hold") is not None for item in points) else "UNAVAILABLE"},
                "benchmark_details": benchmark_details}

    def create_optimization(self, request: dict[str, Any]) -> dict[str, Any]:
        """Queue a capped chronological parameter study.

        The held-out test interval is evaluated only once for the
        validation-selected parameter set. Trial ranking uses validation
        expectancy with a minimum closed-trade threshold, never raw profit.
        """
        if not self.enabled: raise StrategyLabError("STRATEGY_LAB_DISABLED")
        config, strategy, base_params = self._validate_config(request)
        try:
            train_pct = float(request.get("train_pct", 0.60))
            validation_pct = float(request.get("validation_pct", 0.20))
            timeout_seconds = float(request.get("timeout_seconds", 1800.0))
        except (TypeError, ValueError) as exc:
            raise StrategyLabError("INVALID_OPTIMIZATION_SPLIT") from exc
        if not (0.0 < train_pct < 1.0 and 0.0 < validation_pct < 1.0 and train_pct + validation_pct < 1.0):
            raise StrategyLabError("INVALID_OPTIMIZATION_SPLIT")
        if not (0.1 <= timeout_seconds <= 86_400.0):
            raise StrategyLabError("INVALID_OPTIMIZATION_TIMEOUT")
        objective = str(request.get("objective") or "expectancy").strip().lower()
        if objective not in SUPPORTED_OBJECTIVES:
            raise StrategyLabError(f"UNSUPPORTED_OPTIMIZATION_OBJECTIVE: {objective}")
        universe_request = dict(request.get("universe") or {})
        config["start"] = config.get("start") or universe_request.get("start")
        config["end"] = config.get("end") or universe_request.get("end")
        self._validate_date_range(config)
        universe = self.preview_universe({**universe_request, "timeframe": config["timeframe"], "start": config.get("start"), "end": config.get("end")})
        if not universe.get("contracts"): raise StrategyLabError("OPTIMIZATION_REQUIRES_RESOLVED_SYMBOLS")
        if int(universe.get("count", len(universe["contracts"]))) > MAX_OPTIMIZATION_SYMBOLS:
            raise StrategyLabError(f"OPTIMIZATION_SYMBOL_LIMIT_EXCEEDED: maximum {MAX_OPTIMIZATION_SYMBOLS} symbols")
        grid = request.get("grid") or {}
        method = str(request.get("method") or request.get("search_method") or "grid").lower()
        try:
            max_trials = int(request.get("max_trials", request.get("max_combinations", 50)))
            seed = int(request.get("seed", 0))
            minimum_trades = int(request.get("minimum_trades", 3))
        except (TypeError, ValueError) as exc:
            raise StrategyLabError("INVALID_OPTIMIZATION_INTEGER_PARAMETER") from exc
        if minimum_trades < 0:
            raise StrategyLabError("INVALID_MINIMUM_TRADES")
        combinations = parameter_combinations(grid, method=method, max_trials=max_trials, seed=seed)
        # Freeze the exact bytes only after all cheap request validation passes.
        # Trials and folds must not observe later mutable-cache updates.
        optimization_datasets = {item["symbol"]: self.data.load(item["symbol"], config["timeframe"], config.get("start"), config.get("end"))
                                 for item in universe["contracts"]}
        optimization_last_session = max(pd.Timestamp(item.frame["date"].iloc[-1]).date() for item in optimization_datasets.values()).isoformat()
        optimization_snapshot = self.snapshots.create(
            optimization_datasets, contracts={item["symbol"]: item for item in universe["contracts"]},
            last_completed_session=optimization_last_session)
        self.store.register_snapshot(optimization_snapshot)
        optimization_id = str(uuid4())
        frozen = {"strategy_id": strategy.metadata.strategy_id, "strategy_version": strategy.metadata.semantic_version, "base_parameters": base_params, "config": config, "universe": universe, "grid": grid, "method": method, "seed": seed, "objective": objective, "minimum_trades": minimum_trades, "train_pct": train_pct, "validation_pct": validation_pct, "timeout_seconds": timeout_seconds, "walk_forward": request.get("walk_forward") or {}, "optimization_mode": str(request.get("optimization_mode") or "universal"), "holdout_symbols": [str(item).upper() for item in (request.get("holdout_symbols") or [])], "estimated_trials": len(combinations), "ranking": "validation_only_then_untouched_test", "dataset_snapshot_id": optimization_snapshot["snapshot_id"], "data_as_of": optimization_snapshot["data_as_of"]}
        requested_idempotency_key = str(request.get("idempotency_key") or "").strip()
        frozen["idempotency_key"] = requested_idempotency_key or "request:" + hashlib.sha256(json.dumps(frozen, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        optimization_id, created = self.store.create_optimization(optimization_id, frozen)
        if not created:
            existing = self.store.get_optimization(optimization_id) or {}
            existing_request = existing.get("request") or {}
            if json.dumps(existing_request, sort_keys=True, default=str) != json.dumps(frozen, sort_keys=True, default=str):
                raise StrategyLabError("IDEMPOTENCY_KEY_CONFLICT")
            return {"optimization_id": optimization_id, "status": existing.get("status", "QUEUED"), "estimated_trials": existing.get("progress_total", 0), "ranking": existing.get("request", {}).get("ranking", frozen["ranking"]), "method": existing.get("request", {}).get("method", method), "symbols": [item.get("symbol") for item in existing.get("request", {}).get("universe", {}).get("contracts", [])], "created": False, "idempotent_replay": True}
        thread = threading.Thread(target=self._optimization_worker_bounded, args=(optimization_id, frozen, strategy, combinations), name=f"strategy-lab-opt-{optimization_id[:8]}", daemon=True)
        self._threads[optimization_id] = thread; thread.start()
        return {"optimization_id": optimization_id, "status": "QUEUED", "estimated_trials": len(combinations), "ranking": frozen["ranking"], "method": method, "symbols": [item["symbol"] for item in universe["contracts"]], "created": True, "idempotent_replay": False}

    def _optimization_worker_bounded(self, optimization_id: str, frozen: dict[str, Any], strategy: Any, combinations: list[dict[str, Any]]) -> None:
        """Wait in QUEUED state for a bounded research slot; cancellation remains terminal."""
        with self._semaphore:
            if self.store.optimization_cancelled(optimization_id):
                return
            self._optimize(optimization_id, frozen, strategy, combinations)

    def _optimize(self, optimization_id: str, frozen: dict[str, Any], strategy: Any, combinations: list[dict[str, Any]]) -> None:
        try:
            started_at = datetime.now(timezone.utc).isoformat()
            config = frozen["config"]
            train_pct = float(frozen.get("train_pct", 0.60))
            validation_pct = float(frozen.get("validation_pct", 0.20))
            timeout_seconds = float(frozen.get("timeout_seconds", 1800.0))
            deadline = time.monotonic() + timeout_seconds
            def check_timeout() -> None:
                if timeout_seconds <= 0 or time.monotonic() > deadline:
                    raise StrategyLabError("OPTIMIZATION_TIMEOUT")
            check_timeout()
            datasets = {}
            for contract in frozen["universe"]["contracts"]:
                check_timeout()
                datasets[contract["symbol"]] = (self.snapshots.load(frozen["dataset_snapshot_id"], contract["symbol"])
                                                 if frozen.get("dataset_snapshot_id") else
                                                 self.data.load(contract["symbol"], config["timeframe"], config.get("start"), config.get("end")))
            if not datasets: raise StrategyLabError("HISTORICAL_DATA_UNAVAILABLE")
            self.store.update_optimization_progress(optimization_id, 0, len(combinations), started_at=started_at, symbol="FETCHING_DATA")
            holdout = set(frozen.get("holdout_symbols") or [])
            selection_datasets = {symbol: dataset for symbol, dataset in datasets.items() if symbol.upper() not in holdout}
            if not selection_datasets:
                raise StrategyLabError("NO_SELECTION_SYMBOLS_AFTER_HOLDOUT")
            trial_rows = []
            failed_trials = 0
            failed_walk_forward_trials = 0
            for number, combination in enumerate(combinations, start=1):
                if self.store.optimization_cancelled(optimization_id):
                    return
                check_timeout()
                try:
                    per_symbol = []; train_all = []; validation_all = []
                    for symbol, dataset in selection_datasets.items():
                        split = chronological_split(dataset.frame, train_pct=train_pct, validation_pct=validation_pct, warmup=strategy.metadata.warmup_bars)
                        params = strategy.validate_params({**frozen["base_parameters"], **combination})
                        signals = strategy.signals(dataset.frame, params)
                        # Keep the complete dataset available to the strategy
                        # for causal indicator context, but do not score the
                        # warm-up prefix as if it were tradable history.
                        warmup = int(strategy.metadata.warmup_bars)
                        train_start = min(warmup, len(split.train) - 1)
                        train = simulate_symbol(symbol, split.train.iloc[train_start:], signals.iloc[train_start:len(split.train)], config)["metrics"]
                        validation = simulate_symbol(symbol, split.validation, signals.iloc[len(split.train):len(split.train)+len(split.validation)], config)["metrics"]
                        train_all.append(train); validation_all.append(validation)
                        per_symbol.append({"symbol": symbol, "train": train, "validation": validation})
                    def aggregate(rows):
                        aggregate_metrics = aggregate_metric_rows(rows)
                        finite = [objective_score(item, frozen["objective"]) for item in rows if objective_score(item, frozen["objective"]) is not None]
                        aggregate_metrics["objective_score"] = float(np.mean(finite)) if finite else None
                        return aggregate_metrics
                    train, validation = aggregate(train_all), aggregate(validation_all)
                    trial = {"parameters": strategy.validate_params({**frozen["base_parameters"], **combination}), "train": train, "validation": validation, "per_symbol": per_symbol}
                    trial_rows.append(trial)
                    self.store.save_trial(optimization_id, number, trial["parameters"], train, validation, {}, "COMPLETED")
                except Exception as exc:
                    failed_trials += 1
                    self.store.save_trial(optimization_id, number, dict(combination), {}, {}, {}, "FAILED", error=str(exc))
                    self.store.update_optimization_progress(optimization_id, number, len(combinations), symbol=",".join(sorted(selection_datasets)), parameters=combination, failed=failed_trials, started_at=started_at)
                    continue
                self.store.update_optimization_progress(optimization_id, number, len(combinations), symbol=",".join(sorted(selection_datasets)), parameters=combination, failed=failed_trials, started_at=started_at)
            best = select_best(trial_rows, frozen["objective"], frozen["minimum_trades"])
            if best is None: raise StrategyLabError("NO_TRIAL_MET_MINIMUM_VALIDATION_TRADE_THRESHOLD")
            selected = best["parameters"]
            selected_by_symbol = {}
            if frozen.get("optimization_mode") == "per_symbol":
                for symbol in selection_datasets:
                    candidates = [{"parameters": row["parameters"], "validation": next((item["validation"] for item in row.get("per_symbol", []) if item["symbol"] == symbol), {})} for row in trial_rows]
                    symbol_best = select_best(candidates, frozen["objective"], frozen["minimum_trades"])
                    if symbol_best:
                        selected_by_symbol[symbol] = symbol_best["parameters"]
            oos_rows = []
            for symbol, dataset in datasets.items():
                split = chronological_split(dataset.frame, train_pct=train_pct, validation_pct=validation_pct, warmup=strategy.metadata.warmup_bars)
                # Per-symbol optimization must carry its own validation-selected
                # parameters into OOS. Universal mode intentionally uses one
                # frozen configuration for every symbol.
                oos_parameters = selected_by_symbol.get(symbol, selected) if frozen.get("optimization_mode") == "per_symbol" else selected
                signals = strategy.signals(dataset.frame, oos_parameters)
                oos_rows.append({"symbol": symbol, **simulate_symbol(symbol, split.test, signals.iloc[len(split.train)+len(split.validation):], config)["metrics"]})
            oos = {"symbols": len(oos_rows), "per_symbol": oos_rows, "total_return_pct": float(np.mean([float(item.get("total_return_pct", 0) or 0) for item in oos_rows])) if oos_rows else None}
            warnings = ["MULTIPLE_TESTING_WARNING", "PARAMETERS_SELECTED_ON_VALIDATION_ONLY", "TEST_SET_UNTOUCHED_DURING_SELECTION"]
            if failed_trials:
                warnings.append(f"FAILED_TRIALS_RECORDED:{failed_trials}")
            if holdout:
                warnings.append("CROSS_SYMBOL_HOLDOUT_EXCLUDED_FROM_SELECTION")
            walk_forward_result = []
            wf = frozen.get("walk_forward") or {}
            if int(wf.get("folds", 0) or 0) > 0:
                for symbol, dataset in selection_datasets.items():
                    folds = walk_forward_splits(dataset.frame, folds=int(wf.get("folds", 3)), train_pct=float(wf.get("train_pct", train_pct)), expanding=bool(wf.get("expanding", True)), warmup=strategy.metadata.warmup_bars)
                    symbol_folds = []
                    signals_by_params = {}
                    for fold in folds:
                        if self.store.optimization_cancelled(optimization_id):
                            return
                        check_timeout()
                        fold_trials = []
                        fold_failed = 0
                        for combination in combinations:
                            try:
                                params = strategy.validate_params({**frozen["base_parameters"], **combination})
                                if tuple(sorted(params.items())) not in signals_by_params:
                                    signals_by_params[tuple(sorted(params.items()))] = strategy.signals(dataset.frame, params)
                                signals = signals_by_params[tuple(sorted(params.items()))]
                                train_start = max(int(fold["train_start"]), int(strategy.metadata.warmup_bars))
                                metrics = simulate_symbol(symbol, dataset.frame.iloc[train_start:fold["train_end"]], signals.iloc[train_start:fold["train_end"]], config)["metrics"]
                                fold_trials.append({"parameters": params, "validation": metrics})
                            except Exception:
                                fold_failed += 1
                                failed_walk_forward_trials += 1
                                continue
                        fold_best = select_best(fold_trials, frozen["objective"], frozen["minimum_trades"])
                        if fold_best is None:
                            symbol_folds.append({"fold": fold["fold"], "status": "NO_ELIGIBLE_TRIAL", "failed_trials": fold_failed, "test": {}})
                            continue
                        selected_fold = fold_best["parameters"]; signals = signals_by_params[tuple(sorted(selected_fold.items()))]
                        test_metrics = simulate_symbol(symbol, fold["test"], signals.iloc[fold["test_start"]:fold["test_end"]], config)["metrics"]
                        symbol_folds.append({"fold": fold["fold"], "train_start": fold["train_start"], "train_end": fold["train_end"], "test_start": fold["test_start"], "test_end": fold["test_end"], "selected_parameters": selected_fold, "failed_trials": fold_failed, "test": test_metrics})
                    walk_forward_result.append({"symbol": symbol, "folds": symbol_folds})
            if failed_walk_forward_trials:
                warnings.append(f"FAILED_WALK_FORWARD_TRIALS_RECORDED:{failed_walk_forward_trials}")
            if frozen["universe"].get("membership_provenance") == "CURRENT_CONSTITUENTS":
                warnings.append("CURRENT_CONSTITUENTS / SURVIVORSHIP_BIAS_WARNING")
            result = {"selected_parameters": selected, "selected_parameters_by_symbol": selected_by_symbol, "optimization_mode": frozen.get("optimization_mode", "universal"), "validation": best["validation"], "out_of_sample": oos, "holdout_symbols": sorted(holdout), "walk_forward": walk_forward_result,
                      "splits": {"train_pct": train_pct, "validation_pct": validation_pct, "test_pct": 1.0 - train_pct - validation_pct, "train": f"0:{train_pct:.4g}", "validation": f"{train_pct:.4g}:{train_pct + validation_pct:.4g}", "test": f"{train_pct + validation_pct:.4g}:1", "warmup_bars": strategy.metadata.warmup_bars},
                      "warnings": warnings}
            self.store.finish_optimization(optimization_id, "COMPLETED", result=result)
        except Exception as exc:
            if self.store.optimization_cancelled(optimization_id):
                return
            self.store.finish_optimization(optimization_id, "FAILED", error={"code": type(exc).__name__, "message": str(exc)})

    def export_optimization_csv(self, optimization_id: str) -> str:
        item = self.store.get_optimization(optimization_id)
        if item is None:
            raise StrategyLabError("OPTIMIZATION_NOT_FOUND")
        lines = ["trial_number,status,parameters,train,validation,oos,error"]
        for trial in item.get("trials", []):
            fields = [trial.get("trial_number"), trial.get("status"), json.dumps(trial.get("parameters", {}), sort_keys=True), json.dumps(trial.get("train_metrics", {}), sort_keys=True), json.dumps(trial.get("validation_metrics", {}), sort_keys=True), json.dumps(trial.get("oos_metrics", {}), sort_keys=True), trial.get("error_message") or ""]
            lines.append(",".join('"'+str(value).replace('"','""')+'"' for value in fields))
        return "\n".join(lines) + "\n"

    def compare_optimizations(self, optimization_ids: list[str]) -> dict[str, Any]:
        """Return a bounded, persisted-result comparison; never reruns or mutates experiments."""
        self._require_enabled()
        ids = list(dict.fromkeys(str(item).strip() for item in optimization_ids if str(item).strip()))
        if not ids:
            raise StrategyLabError("OPTIMIZATION_IDS_REQUIRED")
        if len(ids) > 10:
            raise StrategyLabError("OPTIMIZATION_COMPARISON_LIMIT_EXCEEDED")
        rows = []
        for optimization_id in ids:
            item = self.store.get_optimization(optimization_id)
            if item is None:
                raise StrategyLabError(f"OPTIMIZATION_NOT_FOUND: {optimization_id}")
            request = item.get("request") or {}
            result = item.get("result") or {}
            rows.append({
                "optimization_id": optimization_id,
                "created_at": item.get("created_at"),
                "completed_at": item.get("completed_at"),
                "status": item.get("status"),
                "strategy_id": request.get("strategy_id"),
                "strategy_version": request.get("strategy_version"),
                "method": request.get("method"),
                "objective": request.get("objective"),
                "optimization_mode": request.get("optimization_mode"),
                "symbols": [row.get("symbol") for row in (request.get("universe") or {}).get("contracts", [])],
                "selected_parameters": result.get("selected_parameters", {}),
                "validation": result.get("validation", {}),
                "out_of_sample": result.get("out_of_sample", {}),
                "warnings": result.get("warnings", []),
                "error": item.get("error", {}),
            })
        return {"comparisons": rows, "count": len(rows), "read_only": True, "basis": "PERSISTED_OPTIMIZATION_RESULTS"}
