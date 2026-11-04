from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from strategy_lab.core import StrategyLabService
from strategy_lab.core.engine import simulate_symbol
from strategy_lab.core.models import StrategyLabError
from strategy_lab.core.optimization import objective_score, parameter_combinations

from .config import StrategyLabConfig
from .lifecycle import StrategyLabLifecycle

config = StrategyLabConfig.from_env()
config.initialize()
lifecycle = StrategyLabLifecycle(config.runtime_root, config.port)
service = StrategyLabService(config.data_root / "research.sqlite", enabled=True, research_root=config.data_root)


@asynccontextmanager
async def lifespan(_: FastAPI):
    lifecycle.start()
    lifecycle.heartbeat("READY")
    try:
        yield
    finally:
        lifecycle.stop()


app = FastAPI(title="Strategy Lab V1.6", version="1.6.0", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=Path(__file__).resolve().parents[1] / "frontend" / "assets"), name="assets")


def _error(exc: Exception) -> HTTPException:
    return HTTPException(400 if isinstance(exc, StrategyLabError) else 500, str(exc))


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text(encoding="utf-8"))


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/api/status")
def status() -> dict[str, Any]:
    return {"application": "strategy_lab", "version": "1.6.0", "host": config.host, "port": config.port, "production_interaction": False, "historical_enabled": config.historical_enabled, "storage_root": str(config.data_root), "service": service.status()}


def _backfill_state(job_id: str) -> dict[str, Any]:
    path = config.data_root / "backfill_jobs" / f"{job_id}.json"
    if not path.exists():
        raise HTTPException(404, "BACKFILL_JOB_NOT_FOUND")
    import json
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "BACKFILL_JOB_STATE_CORRUPTED") from exc


@app.get("/api/research/backfill/{job_id}")
def backfill_status(job_id: str) -> dict[str, Any]:
    state = _backfill_state(job_id)
    return {"job_id": job_id, "status": state.get("status"), "total_symbols": len(state.get("symbols", [])),
            "completed_symbols": len(state.get("completed", [])), "pending_symbols": len(state.get("pending", [])),
            "failed_symbols": len(state.get("failed", [])), "current_symbol": state.get("current_symbol"),
            "historical_request_count": state.get("request_count", 0), "last_request_time": state.get("last_request_at"),
            "recent_errors": state.get("recent_errors", []), "resume_available": state.get("resume_available", False),
            "manifest_hash": state.get("manifest_hash"), "pacing": state.get("pacing")}


@app.get("/api/research/backfill")
def backfill_jobs() -> dict[str, Any]:
    import json
    rows = []
    for path in sorted((config.data_root / "backfill_jobs").glob("*.json")):
        try: rows.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError): rows.append({"job_id": path.stem, "status": "CORRUPTED"})
    return {"jobs": rows, "production_interaction": False}


@app.get("/api/strategy-lab/status")
def strategy_status(): return service.status()


@app.get("/api/strategy-lab/strategies")
def strategies(): return {"strategies": service.strategies.infos()}


@app.get("/api/strategy-lab/universes/sources")
def universe_sources(): return {"sources": service.universes.sources()}


@app.get("/api/strategy-lab/universes/themes")
def themes(): return {"themes": [], "available": False, "code": "PROVIDER_CAPABILITY_UNAVAILABLE"}


@app.get("/api/strategy-lab/universes/watchlists")
def watchlists(): return {"watchlists": [], "available": False, "code": "PROVIDER_CAPABILITY_UNAVAILABLE"}


@app.post("/api/strategy-lab/universes/preview")
async def universe_preview(request: Request):
    try: return service.preview_universe(await request.json())
    except Exception as exc: raise _error(exc) from exc


@app.post("/api/strategy-lab/runs")
async def create_run(request: Request):
    try: return service.create_run(await request.json())
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/runs")
def runs(limit: int = Query(100, ge=1, le=300)): return {"runs": service.store.list_runs(limit)}


@app.get("/api/strategy-lab/runs/{run_id}")
def run(run_id: str):
    value = service.store.get_run(run_id)
    if value is None: raise HTTPException(404, "Strategy Lab run not found")
    return value


@app.get("/api/strategy-lab/runs/{run_id}/trades")
def trades(run_id: str, offset: int = 0, limit: int = 200):
    bounded = min(max(limit, 1), 500)
    return {"trades": service.store.trades(run_id, offset=max(offset, 0), limit=bounded), "offset": max(offset, 0), "limit": bounded}


@app.get("/api/strategy-lab/runs/{run_id}/equity")
def equity(run_id: str): return {"points": service.store.equity(run_id)}


@app.get("/api/strategy-lab/runs/{run_id}/symbols")
def symbols(run_id: str): return {"symbols": service.store.symbols(run_id)}


@app.get("/api/strategy-lab/runs/{run_id}/chart/{symbol}")
def chart(run_id: str, symbol: str, max_points: int = 1000):
    try: return service.chart_data(run_id, symbol, max_points=max_points)
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/runs/{run_id}/indicators/{symbol}")
def indicators(run_id: str, symbol: str, max_points: int = 2000):
    try: return service.indicator_data(run_id, symbol, max_points=max_points)
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/runs/{run_id}/analytics")
def analytics(run_id: str):
    try: return service.run_analytics(run_id)
    except Exception as exc: raise _error(exc) from exc


@app.post("/api/strategy-lab/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    if not service.store.request_cancel(run_id): raise HTTPException(409, "Run is not cancellable")
    return {"run_id": run_id, "cancel_requested": True}


@app.get("/api/strategy-lab/runs/{run_id}/export.csv")
def export_run(run_id: str):
    from fastapi.responses import Response
    try: return Response(service.export_csv(run_id), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="strategy-lab-{run_id}.csv"'})
    except Exception as exc: raise _error(exc) from exc


@app.post("/api/strategy-lab/comparisons")
async def create_comparison(request: Request):
    try: return service.create_comparison(await request.json())
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/comparisons")
def comparisons(limit: int = Query(100, ge=1, le=100)): return {"comparisons": service.store.list_comparisons(limit)}


@app.get("/api/strategy-lab/comparisons/{comparison_id}")
def comparison(comparison_id: str):
    value = service.store.get_comparison(comparison_id)
    if value is None: raise HTTPException(404, "Strategy Lab comparison not found")
    return value


@app.get("/api/strategy-lab/data/status")
def data_status(): return service.data_status()


@app.get("/api/strategy-lab/data/coverage")
def coverage(symbols: str = "", timeframe: str = "1D", start: str | None = None, end: str | None = None):
    try: return service.data_coverage({"symbols": symbols, "timeframe": timeframe, "start": start, "end": end})
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/data/snapshots")
def snapshots(): return service.snapshots_status()


@app.post("/api/strategy-lab/data/snapshots/from-cache")
async def snapshot_from_cache(request: Request):
    """Freeze one already validated research-cache dataset; never fetches data."""
    try: return service.create_snapshot_from_cache(await request.json())
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/data/snapshots/{snapshot_id}")
def snapshot(snapshot_id: str):
    try: return service.snapshot_detail(snapshot_id)
    except Exception as exc: raise _error(exc) from exc


@app.post("/api/strategy-lab/backtests")
async def snapshot_backtest(request: Request):
    """Run a reproducible offline simulation directly from a frozen snapshot."""
    try:
        body = await request.json()
        snapshot_id = str(body.get("snapshot_id") or "")
        symbol = str(body.get("symbol") or "SPY").upper()
        strategy_id = str(body.get("strategy_id") or "GAUSSIAN_CHANNEL")
        strategy = service.strategies.get(strategy_id)
        dataset = service.snapshots.load(snapshot_id, symbol)
        params = strategy.validate_params(body.get("parameters") or {})
        config_body = {"initial_capital": 10000, "commission_bps": 1, "slippage_bps": 0, "allocation_pct": 100, "allow_long": True, "allow_short": False, "liquidate_at_end": True, **(body.get("config") or {})}
        signals = strategy.signals(dataset.frame, params)
        result = simulate_symbol(symbol, dataset.frame, signals, config_body)
        trades = []
        for item in result["trades"]:
            trades.append({"trade_id": item.trade_id, "symbol": item.symbol, "side": item.side, "entry_time": item.entry_time, "entry_price": item.entry_price, "exit_time": item.exit_time, "exit_price": item.exit_price, "quantity": item.quantity, "net_pnl": item.net_pnl(), "exit_reason": item.exit_reason})
        candles = dataset.frame.assign(date=dataset.frame["date"].astype(str)).to_dict(orient="records")
        overlays = signals.copy()
        overlays["date"] = dataset.frame["date"].astype(str)
        overlay_rows = overlays.replace({float("nan"): None}).where(overlays.notna(), None).to_dict(orient="records")
        return {"status": "COMPLETED", "snapshot_id": snapshot_id, "symbol": symbol, "strategy_id": strategy.metadata.strategy_id, "strategy_version": strategy.metadata.semantic_version, "parameters": params, "metrics": result["metrics"], "trades": trades, "equity": result["equity"], "candles": candles, "indicators": overlay_rows, "provenance": dataset.provenance, "execution_isolation": "SIMULATION_ONLY"}
    except Exception as exc:
        raise _error(exc) from exc


@app.post("/api/strategy-lab/optimizations/from-snapshot")
async def snapshot_optimization(request: Request):
    """Run bounded grid optimization on one immutable snapshot offline."""
    try:
        body = await request.json()
        snapshot_id = str(body.get("snapshot_id") or "")
        symbol = str(body.get("symbol") or "SPY").upper()
        strategy = service.strategies.get(str(body.get("strategy_id") or "GAUSSIAN_CHANNEL"))
        dataset = service.snapshots.load(snapshot_id, symbol)
        grid = body.get("grid") or {"poles": [4], "sampling_period": [144], "tr_multiplier": [1.414], "reduced_lag": [False], "fast_response": [False]}
        combinations = parameter_combinations(grid, method="grid", max_trials=100)
        config_body = {"initial_capital": 10000, "commission_bps": 1, "slippage_bps": 0, "allocation_pct": 100, "allow_long": True, "allow_short": False, "liquidate_at_end": True, **(body.get("config") or {})}
        trials = []
        for raw in combinations:
            params = strategy.validate_params(raw)
            result = simulate_symbol(symbol, dataset.frame, strategy.signals(dataset.frame, params), config_body)
            score = objective_score(result["metrics"], str(body.get("objective") or "net_profit"))
            trials.append({"parameters": params, "metrics": result["metrics"], "objective_score": score})
        eligible = [item for item in trials if item["objective_score"] is not None]
        best = max(eligible, key=lambda item: item["objective_score"]) if eligible else None
        return {"status": "COMPLETED", "snapshot_id": snapshot_id, "symbol": symbol, "trials": trials, "best": best, "execution_isolation": "SIMULATION_ONLY"}
    except Exception as exc:
        raise _error(exc) from exc


@app.get("/api/strategy-lab/data/snapshot-comparison")
def snapshot_comparison(run_ids: str = ""):
    try: return service.compare_run_snapshots(run_ids.split(","))
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/data/provider-diagnostics")
def provider_diagnostics():
    return {"status": "STANDALONE_RESEARCH_ONLY", "ibkr_tws": {"enabled": config.historical_enabled, "host": config.ibkr_host, "port": config.ibkr_port, "client_id": config.ibkr_client_id, "network_attempted": False}, "production_collector": {"inspected": False, "telemetry_required": False}, "production_dashboard": {"contacted": False}}


@app.post("/api/strategy-lab/data/ingestion-jobs")
async def ingestion_job(request: Request):
    try: return service.create_ingestion_job(await request.json())
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/data/ingestion-jobs/{ingestion_id}")
def ingestion_job_status(ingestion_id: str):
    value = service.store.get_ingestion_job(ingestion_id)
    if value is None: raise HTTPException(404, "Strategy Lab ingestion job not found")
    return value


@app.post("/api/strategy-lab/optimizations")
async def create_optimization(request: Request):
    try: return service.create_optimization(await request.json())
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/optimizations")
def optimizations(limit: int = Query(100, ge=1, le=500)): return {"optimizations": service.store.list_optimizations(limit)}


@app.get("/api/strategy-lab/optimizations/compare")
def optimization_compare(ids: str = ""):
    try: return service.compare_optimizations([item for item in ids.split(",") if item.strip()])
    except Exception as exc: raise _error(exc) from exc


@app.get("/api/strategy-lab/optimizations/{optimization_id}")
def optimization(optimization_id: str):
    value = service.store.get_optimization(optimization_id)
    if value is None: raise HTTPException(404, "Strategy Lab optimization not found")
    return value


@app.get("/api/strategy-lab/optimizations/{optimization_id}/results")
def optimization_results(optimization_id: str):
    value = service.store.get_optimization(optimization_id)
    if value is None: raise HTTPException(404, "Strategy Lab optimization not found")
    return {"optimization_id": optimization_id, "status": value["status"], "trials": value.get("trials", []), "result": value.get("result", {}), "error": value.get("error", {}), "progress_current": value.get("progress_current", 0), "progress_total": value.get("progress_total", 0), "progress_symbol": value.get("progress_symbol"), "progress_updated_at": value.get("progress_updated_at")}


@app.get("/api/strategy-lab/health")
def health(): return {"status": "ok", "application": "strategy_lab", "production_interaction": False, "storage": str(config.data_root)}


@app.get("/api/health")
def app_health(): return health()
