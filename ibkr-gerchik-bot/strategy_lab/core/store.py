"""SQLite persistence for audit-friendly simulated research results."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


SCHEMA_PATH = Path(__file__).resolve().parents[2] / "migrations" / "002_strategy_lab_up.sql"
V11_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "migrations" / "003_strategy_lab_v11_up.sql"
V12_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "migrations" / "004_strategy_lab_v12_up.sql"
V14_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "migrations" / "005_strategy_lab_v14_up.sql"
V143B_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "migrations" / "006_strategy_lab_v143b_up.sql"


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _timestamp_key(value: Any) -> str:
    """Canonicalize equivalent UTC timestamp spellings for benchmark joins."""
    try:
        timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if timestamp.tzinfo is not None:
            timestamp = timestamp.astimezone(timezone.utc)
        return timestamp.isoformat()
    except (TypeError, ValueError):
        return str(value)


class StrategyLabStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA journal_mode = WAL")
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def initialize(self) -> None:
        with self.connection() as con:
            con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            con.executescript(V11_SCHEMA_PATH.read_text(encoding="utf-8"))
            con.executescript(V12_SCHEMA_PATH.read_text(encoding="utf-8"))
            con.executescript(V14_SCHEMA_PATH.read_text(encoding="utf-8"))
            con.executescript(V143B_SCHEMA_PATH.read_text(encoding="utf-8"))
            # SQLite migrations in older checkouts already contain the
            # optimization table.  Add V1.4 lifecycle columns idempotently so
            # existing experiments are preserved.
            for column, definition in (("progress_current", "INTEGER NOT NULL DEFAULT 0"), ("progress_total", "INTEGER NOT NULL DEFAULT 0"), ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"), ("progress_symbol", "TEXT"), ("progress_parameters_json", "TEXT"), ("progress_started_at", "TEXT"), ("progress_updated_at", "TEXT"), ("progress_failed", "INTEGER NOT NULL DEFAULT 0"), ("idempotency_key", "TEXT")):
                try:
                    con.execute(f"ALTER TABLE strategy_lab_optimizations ADD COLUMN {column} {definition}")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        raise
            try:
                con.execute("ALTER TABLE strategy_lab_ingestion_jobs ADD COLUMN idempotency_key TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
            con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_strategy_lab_ingestion_idempotency ON strategy_lab_ingestion_jobs(idempotency_key) WHERE idempotency_key IS NOT NULL")
            con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_strategy_lab_optimizations_idempotency ON strategy_lab_optimizations(idempotency_key) WHERE idempotency_key IS NOT NULL")
            for column, definition in (("dataset_snapshot_id", "TEXT"), ("benchmark_snapshot_id", "TEXT"),
                                       ("execution_model_version", "TEXT"), ("engine_version", "TEXT"),
                                       ("random_seed", "INTEGER"), ("result_fingerprint", "TEXT")):
                try:
                    con.execute(f"ALTER TABLE strategy_lab_runs ADD COLUMN {column} {definition}")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower(): raise
            recovery_error = _json({"code": "PROCESS_RESTART_RECOVERY", "message": "Dashboard process restarted; retry this immutable configuration."})
            now = datetime.now(timezone.utc).isoformat()
            con.execute("UPDATE strategy_lab_runs SET status='FAILED', error_json=?, completed_at=? WHERE status IN ('QUEUED','FETCHING_DATA','RUNNING','ANALYZING')", (recovery_error, now))
            con.execute("UPDATE strategy_lab_optimizations SET status='FAILED', error_json=?, completed_at=?, progress_updated_at=? WHERE status IN ('QUEUED','RUNNING')", (recovery_error, now, now))
            con.execute("UPDATE strategy_lab_comparisons SET status='FAILED', error_json=?, completed_at=? WHERE status IN ('QUEUED','RUNNING')", (recovery_error, now))
            con.execute("UPDATE strategy_lab_ingestion_jobs SET status='FAILED', error_json=?, completed_at=? WHERE status IN ('QUEUED','RUNNING','FETCHING_DATA')", (recovery_error, now))

    def create_run(self, row: dict[str, Any]) -> tuple[str, bool]:
        with self.connection() as con:
            existing = con.execute("SELECT run_id FROM strategy_lab_runs WHERE idempotency_key=?", (row["idempotency_key"],)).fetchone()
            if existing:
                return str(existing["run_id"]), False
            con.execute("""INSERT INTO strategy_lab_runs(run_id,idempotency_key,mode,status,progress_total,strategy_id,strategy_version,strategy_hash,parameters_json,config_json,universe_snapshot_json,provenance_json,warnings_json,created_at,dataset_snapshot_id,benchmark_snapshot_id,execution_model_version,engine_version,random_seed)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (row["run_id"], row["idempotency_key"], row["mode"], "QUEUED", row["progress_total"], row["strategy_id"], row["strategy_version"], row["strategy_hash"], _json(row["parameters"]), _json(row["config"]), _json(row["universe"]), _json(row["provenance"]), _json(row["warnings"]), row["created_at"], row.get("dataset_snapshot_id"), row.get("benchmark_snapshot_id"), row.get("execution_model_version"), row.get("engine_version"), row.get("random_seed")))
            for contract in row["universe"]["contracts"]:
                con.execute("INSERT INTO strategy_lab_run_symbols(run_id,symbol,contract_id,status) VALUES(?,?,?,?)", (row["run_id"], contract["symbol"], contract["contract_id"], "QUEUED"))
            return row["run_id"], True

    def register_snapshot(self, manifest: dict[str, Any]) -> None:
        with self.connection() as con:
            con.execute("INSERT OR IGNORE INTO strategy_lab_dataset_snapshots(snapshot_id,manifest_hash,manifest_path,schema_version,last_completed_session,data_as_of,created_at,disk_bytes) VALUES(?,?,?,?,?,?,?,?)",
                        (manifest["snapshot_id"], manifest["manifest_hash"], manifest["storage_location"], manifest["schema_version"], manifest.get("last_completed_session"), manifest["data_as_of"], manifest["created_at"], 0))
            for entry in manifest.get("entries", []):
                con.execute("INSERT OR IGNORE INTO strategy_lab_dataset_snapshot_entries(snapshot_id,symbol,timeframe,role,content_hash,bars,data_start,data_end,metadata_json) VALUES(?,?,?,?,?,?,?,?,?)",
                            (manifest["snapshot_id"], entry["symbol"], entry["timeframe"], entry.get("role", "DATA"), entry["content_hash"], entry["bars"], entry["start"], entry["end"], _json(entry)))

    def link_run_snapshot(self, run_id: str, snapshot_id: str, role: str = "DATA") -> None:
        with self.connection() as con:
            con.execute("INSERT OR REPLACE INTO strategy_lab_run_snapshot_refs(run_id,snapshot_id,role) VALUES(?,?,?)", (run_id, snapshot_id, role))

    def snapshot_references(self, snapshot_id: str) -> list[str]:
        with self.connection() as con:
            return [str(row["run_id"]) for row in con.execute("SELECT run_id FROM strategy_lab_run_snapshot_refs WHERE snapshot_id=? ORDER BY run_id", (snapshot_id,)).fetchall()]

    def update_run(self, run_id: str, status: str, *, progress_current: int | None = None, metrics: dict[str, Any] | None = None, warnings: list[str] | None = None, error: dict[str, Any] | None = None) -> None:
        changes, values = ["status=?"], [status]
        if status == "RUNNING": changes.append("started_at=COALESCE(started_at,?)"); values.append(datetime.now(timezone.utc).isoformat())
        if status in {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}: changes.append("completed_at=?"); values.append(datetime.now(timezone.utc).isoformat())
        if progress_current is not None: changes.append("progress_current=?"); values.append(progress_current)
        if metrics is not None: changes.append("metrics_json=?"); values.append(_json(metrics))
        if warnings is not None: changes.append("warnings_json=?"); values.append(_json(warnings))
        if error is not None: changes.append("error_json=?"); values.append(_json(error))
        if metrics is not None and status in {"COMPLETED", "PARTIAL"}:
            fingerprint = __import__("hashlib").sha256(_json(metrics).encode("utf-8")).hexdigest()
            changes.append("result_fingerprint=?"); values.append(fingerprint)
        values.append(run_id)
        with self.connection() as con: con.execute(f"UPDATE strategy_lab_runs SET {', '.join(changes)} WHERE run_id=?", values)

    def save_symbol(self, run_id: str, symbol: str, contract_id: str, status: str, *, fingerprint: str | None = None, start: str | None = None, end: str | None = None, metrics: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        with self.connection() as con:
            con.execute("""UPDATE strategy_lab_run_symbols SET status=?,data_fingerprint=?,data_start=?,data_end=?,metrics_json=?,error_code=?,error_message=? WHERE run_id=? AND contract_id=?""",
                        (status, fingerprint, start, end, _json(metrics) if metrics else None, type(error).__name__ if error else None, str(error) if error else None, run_id, contract_id))

    def save_results(self, run_id: str, trades: list[Any], equity: list[dict[str, Any]], spy: list[dict[str, Any]] | None = None, buy_hold: list[dict[str, Any]] | None = None) -> None:
        with self.connection() as con:
            con.execute("DELETE FROM strategy_lab_trades WHERE run_id=?", (run_id,))
            con.execute("DELETE FROM strategy_lab_equity_points WHERE run_id=?", (run_id,))
            seen_ids: set[str] = set()
            for trade in trades:
                # The original schema uses a global primary key.  A simulator
                # trade ID is deterministic only within a frozen run (for
                # example ``NVDA-LONG-1``), so persist a run namespace rather
                # than allowing one research experiment to collide with an
                # earlier one.  This is database identity, not a broker ID.
                # Preserve the established run-scoped identity for the common
                # single-symbol case.  If a batch contains duplicate local
                # ordinals, add a deterministic symbol/occurrence suffix so
                # the database key remains unique without changing the
                # simulator's auditable local trade id.
                base_trade_id = f"{run_id}:{trade.trade_id}"
                stored_trade_id = base_trade_id
                if stored_trade_id in seen_ids:
                    occurrence = sum(1 for item in trades[:len(seen_ids)] if item.trade_id == trade.trade_id and item.symbol == trade.symbol) + 1
                    stored_trade_id = f"{base_trade_id}:{trade.symbol}:{occurrence}"
                    while stored_trade_id in seen_ids:
                        occurrence += 1
                        stored_trade_id = f"{base_trade_id}:{trade.symbol}:{occurrence}"
                seen_ids.add(stored_trade_id)
                con.execute("""INSERT INTO strategy_lab_trades(trade_id,run_id,symbol,side,entry_time,entry_price,exit_time,exit_price,quantity,gross_pnl,net_pnl,commission,exit_reason,flags_json)
                               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (stored_trade_id, run_id, trade.symbol, trade.side, trade.entry_time, trade.entry_price, trade.exit_time, trade.exit_price, trade.quantity, trade.gross_pnl(), trade.net_pnl(), trade.entry_commission + trade.exit_commission, trade.exit_reason, "[]"))
            # Benchmarks are sparse/possibly non-identical calendars. Align by
            # the persisted timestamp, never by positional index; missing
            # timestamps remain NULL rather than being forward-filled or
            # silently paired with a different session.
            spy_by_timestamp = {_timestamp_key(item.get("timestamp")): item for item in (spy or []) if item.get("timestamp") is not None}
            buy_hold_by_timestamp = {_timestamp_key(item.get("timestamp")): item for item in (buy_hold or []) if item.get("timestamp") is not None}
            for point in equity:
                timestamp = str(point["timestamp"])
                key = _timestamp_key(point["timestamp"])
                spy_point = spy_by_timestamp.get(key) or {}
                buy_hold_point = buy_hold_by_timestamp.get(key) or {}
                con.execute("INSERT INTO strategy_lab_equity_points(run_id,timestamp,equity,cash,drawdown,benchmark_spy,benchmark_buy_hold) VALUES(?,?,?,?,?,?,?)",
                            (run_id, timestamp, point["equity"], point.get("cash", point["equity"]), point.get("drawdown", 0), spy_point.get("equity"), buy_hold_point.get("equity")))

    def save_order_events(self, run_id: str, lifecycle: dict[str, list[Any]]) -> None:
        """Persist research-only order lifecycle audit records when used.

        Nothing here maps to a production broker order.  The method accepts the
        generic simulator's dataclasses/dicts and is deliberately separate from
        the existing simulated trade ledger for backward compatibility.
        """
        sequence = 0
        with self.connection() as con:
            con.execute("DELETE FROM strategy_lab_order_events WHERE run_id=?", (run_id,))
            for order in lifecycle.get("orders", []):
                sequence += 1
                con.execute("INSERT INTO strategy_lab_order_events(run_id,order_id,event_sequence,event_type,timestamp,payload_json) VALUES(?,?,?,?,?,?)", (run_id, str(order.order_id), sequence, "ORDER_FINAL_STATE", None, _json(vars(order))))
            for fill in lifecycle.get("fills", []):
                sequence += 1
                con.execute("INSERT INTO strategy_lab_order_events(run_id,order_id,event_sequence,event_type,timestamp,payload_json) VALUES(?,?,?,?,?,?)", (run_id, str(fill.order_id), sequence, "SIMULATED_FILL", fill.timestamp, _json(vars(fill))))
            for event in lifecycle.get("events", []):
                sequence += 1
                con.execute("INSERT INTO strategy_lab_order_events(run_id,order_id,event_sequence,event_type,timestamp,payload_json) VALUES(?,?,?,?,?,?)", (run_id, str(event.get("order_id", "RUN")), sequence, str(event.get("event", "EVENT")), event.get("timestamp"), _json(event)))

    def request_cancel(self, run_id: str) -> bool:
        with self.connection() as con:
            return con.execute("UPDATE strategy_lab_runs SET cancel_requested=1 WHERE run_id=? AND status IN ('QUEUED','FETCHING_DATA','RUNNING','ANALYZING')", (run_id,)).rowcount == 1

    def cancelled(self, run_id: str) -> bool:
        with self.connection() as con:
            row = con.execute("SELECT cancel_requested FROM strategy_lab_runs WHERE run_id=?", (run_id,)).fetchone()
            return bool(row and row["cancel_requested"])

    def _decode(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for name in ("parameters_json", "config_json", "universe_snapshot_json", "provenance_json", "metrics_json", "warnings_json", "error_json"):
            if name in item: item[name[:-5]] = json.loads(item.pop(name) or ("[]" if name == "warnings_json" else "{}"))
        # ``universe_snapshot`` is the durable database name.  ``universe``
        # is retained as the application-level alias used by run consumers.
        # Keeping both prevents a read-side schema detail from bypassing the
        # immutable-snapshot check used by chart and comparison endpoints.
        if "universe_snapshot" in item:
            item["universe"] = item["universe_snapshot"]
        return item

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM strategy_lab_runs WHERE run_id=?", (run_id,)).fetchone()
            return self._decode(row) if row else None

    def list_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as con:
            return [self._decode(row) for row in con.execute("SELECT * FROM strategy_lab_runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()]

    def symbols(self, run_id: str) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = [dict(item) for item in con.execute("SELECT * FROM strategy_lab_run_symbols WHERE run_id=? ORDER BY symbol", (run_id,)).fetchall()]
        for row in rows: row["metrics"] = json.loads(row.pop("metrics_json") or "{}")
        return rows

    def trades(self, run_id: str, *, offset: int = 0, limit: int | None = None) -> list[dict[str, Any]]:
        with self.connection() as con:
            if limit is None:
                rows = con.execute("SELECT * FROM strategy_lab_trades WHERE run_id=? ORDER BY entry_time", (run_id,)).fetchall()
            else:
                rows = con.execute("SELECT * FROM strategy_lab_trades WHERE run_id=? ORDER BY entry_time LIMIT ? OFFSET ?", (run_id, max(1, int(limit)), max(0, int(offset)))).fetchall()
            return [dict(item) for item in rows]

    def equity(self, run_id: str) -> list[dict[str, Any]]:
        with self.connection() as con: return [dict(item) for item in con.execute("SELECT * FROM strategy_lab_equity_points WHERE run_id=? ORDER BY timestamp", (run_id,)).fetchall()]

    def order_events(self, run_id: str) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = [dict(item) for item in con.execute("SELECT * FROM strategy_lab_order_events WHERE run_id=? ORDER BY event_sequence", (run_id,)).fetchall()]
        for row in rows:
            row["payload"] = json.loads(row.pop("payload_json"))
        return rows

    def create_optimization(self, optimization_id: str, request: dict[str, Any]) -> tuple[str, bool]:
        with self.connection() as con:
            now = datetime.now(timezone.utc).isoformat()
            key = str(request.get("idempotency_key") or "").strip() or None
            if key:
                existing = con.execute("SELECT optimization_id FROM strategy_lab_optimizations WHERE idempotency_key=?", (key,)).fetchone()
                if existing:
                    return str(existing["optimization_id"]), False
            con.execute("INSERT INTO strategy_lab_optimizations(optimization_id,status,request_json,created_at,progress_current,progress_total,cancel_requested,progress_updated_at,idempotency_key) VALUES(?,?,?,?,?,?,0,?,?)", (optimization_id, "QUEUED", _json(request), now, 0, int(request.get("estimated_trials", 0) or 0), now, key))
            return optimization_id, True

    @staticmethod
    def _progress_estimate(item: dict[str, Any]) -> dict[str, Any]:
        """Derive conservative progress timing from persisted timestamps only."""
        current = max(0, int(item.get("progress_current", 0) or 0))
        total = max(0, int(item.get("progress_total", 0) or 0))
        started_raw, updated_raw = item.get("progress_started_at"), item.get("progress_updated_at")
        elapsed: float | None = None
        eta: float | None = None
        try:
            if started_raw and updated_raw:
                started = datetime.fromisoformat(str(started_raw).replace("Z", "+00:00"))
                updated = datetime.fromisoformat(str(updated_raw).replace("Z", "+00:00"))
                seconds = max(0.0, (updated - started).total_seconds())
                elapsed = seconds
                if current >= total and total > 0:
                    eta = 0.0
                elif current > 0 and total > current and seconds > 0:
                    eta = max(0.0, seconds * (total - current) / current)
        except (TypeError, ValueError, OverflowError):
            # Corrupt or legacy timestamps must remain visible, but never make
            # the read endpoint fail or invent a duration.
            elapsed = eta = None
        return {"progress_elapsed_seconds": elapsed, "progress_eta_seconds": eta}

    def update_optimization_progress(self, optimization_id: str, current: int, total: int | None = None, *, symbol: str | None = None, parameters: dict[str, Any] | None = None, failed: int | None = None, started_at: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.connection() as con:
            details = ["progress_current=?", "progress_updated_at=?"]; values: list[Any] = [int(current), now]
            if symbol is not None: details.append("progress_symbol=?"); values.append(str(symbol))
            if parameters is not None: details.append("progress_parameters_json=?"); values.append(_json(parameters))
            if failed is not None: details.append("progress_failed=?"); values.append(int(failed))
            if started_at is not None: details.append("progress_started_at=COALESCE(progress_started_at,?)"); values.append(started_at)
            if total is None:
                values.append(optimization_id)
                con.execute(f"UPDATE strategy_lab_optimizations SET status='RUNNING',{','.join(details)} WHERE optimization_id=? AND status NOT IN ('CANCELLED','COMPLETED','FAILED')", values)
            else:
                details.append("progress_total=?"); values.append(int(total))
                values.append(optimization_id)
                con.execute(f"UPDATE strategy_lab_optimizations SET status='RUNNING',{','.join(details)} WHERE optimization_id=? AND status NOT IN ('CANCELLED','COMPLETED','FAILED')", values)

    def request_optimization_cancel(self, optimization_id: str) -> bool:
        with self.connection() as con:
            now = datetime.now(timezone.utc).isoformat()
            return con.execute("UPDATE strategy_lab_optimizations SET cancel_requested=1,status='CANCELLED',completed_at=?,progress_updated_at=? WHERE optimization_id=? AND status IN ('QUEUED','RUNNING')", (now, now, optimization_id)).rowcount == 1

    def optimization_cancelled(self, optimization_id: str) -> bool:
        with self.connection() as con:
            row = con.execute("SELECT cancel_requested FROM strategy_lab_optimizations WHERE optimization_id=?", (optimization_id,)).fetchone()
            return bool(row and row["cancel_requested"])

    def list_optimizations(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = con.execute("SELECT * FROM strategy_lab_optimizations ORDER BY created_at DESC LIMIT ?", (max(1, min(int(limit), 500)),)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["request"] = json.loads(item.pop("request_json") or "{}")
            item["result"] = json.loads(item.pop("result_json") or "{}")
            item["error"] = json.loads(item.pop("error_json") or "{}")
            try:
                item["progress_parameters"] = json.loads(item.get("progress_parameters_json") or "null")
            except (TypeError, ValueError):
                item["progress_parameters"] = None
            item.update(self._progress_estimate(item))
            result.append(item)
        return result

    def create_ingestion_job(self, ingestion_id: str, request: dict[str, Any]) -> tuple[str, bool]:
        with self.connection() as con:
            key = str(request.get("idempotency_key") or "").strip() or None
            if key:
                existing = con.execute("SELECT ingestion_id,request_json FROM strategy_lab_ingestion_jobs WHERE idempotency_key=?", (key,)).fetchone()
                if existing:
                    existing_request = json.loads(existing["request_json"] or "{}")
                    existing_request.pop("idempotency_key", None)
                    candidate_request = dict(request)
                    candidate_request.pop("idempotency_key", None)
                    if _json(existing_request) != _json(candidate_request):
                        raise ValueError("IDEMPOTENCY_KEY_CONFLICT")
                    return str(existing["ingestion_id"]), False
            con.execute("INSERT INTO strategy_lab_ingestion_jobs(ingestion_id,idempotency_key,status,request_json,created_at) VALUES(?,?,?,?,?)", (ingestion_id, key, "QUEUED", _json(request), datetime.now(timezone.utc).isoformat()))
            return ingestion_id, True

    def ingestion_job_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        with self.connection() as con:
            row = con.execute("SELECT ingestion_id FROM strategy_lab_ingestion_jobs WHERE idempotency_key=?", (str(key),)).fetchone()
        return self.get_ingestion_job(str(row["ingestion_id"])) if row else None

    def finish_ingestion_job(self, ingestion_id: str, status: str, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        with self.connection() as con:
            con.execute("UPDATE strategy_lab_ingestion_jobs SET status=?,result_json=?,error_json=?,completed_at=? WHERE ingestion_id=?", (status, _json(result) if result is not None else None, _json(error) if error is not None else None, datetime.now(timezone.utc).isoformat(), ingestion_id))

    def get_ingestion_job(self, ingestion_id: str) -> dict[str, Any] | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM strategy_lab_ingestion_jobs WHERE ingestion_id=?", (ingestion_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["request"] = json.loads(item.pop("request_json") or "{}")
        item["result"] = json.loads(item.pop("result_json") or "{}")
        item["error"] = json.loads(item.pop("error_json") or "{}")
        return item

    def list_ingestion_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as con:
            ids = [str(row["ingestion_id"]) for row in con.execute("SELECT ingestion_id FROM strategy_lab_ingestion_jobs ORDER BY created_at DESC LIMIT ?", (max(1, min(int(limit), 500)),)).fetchall()]
        return [self.get_ingestion_job(item) for item in ids]

    def save_trial(self, optimization_id: str, number: int, parameters: dict[str, Any], train: dict[str, Any], validation: dict[str, Any], oos: dict[str, Any], status: str = "COMPLETED", error: str | None = None) -> None:
        with self.connection() as con:
            con.execute("INSERT OR REPLACE INTO strategy_lab_optimization_trials(optimization_id,trial_number,parameters_json,train_metrics_json,validation_metrics_json,oos_metrics_json,status,error_message) VALUES(?,?,?,?,?,?,?,?)", (optimization_id, number, _json(parameters), _json(train), _json(validation), _json(oos), status, error))

    def finish_optimization(self, optimization_id: str, status: str, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        with self.connection() as con:
            now = datetime.now(timezone.utc).isoformat()
            con.execute("UPDATE strategy_lab_optimizations SET status=?,result_json=?,error_json=?,completed_at=?,progress_updated_at=? WHERE optimization_id=? AND status != 'CANCELLED'", (status, _json(result) if result else None, _json(error) if error else None, now, now, optimization_id))

    def get_optimization(self, optimization_id: str) -> dict[str, Any] | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM strategy_lab_optimizations WHERE optimization_id=?", (optimization_id,)).fetchone()
            if not row: return None
            item = dict(row)
            item["request"] = json.loads(item.pop("request_json")); item["result"] = json.loads(item.pop("result_json") or "{}"); item["error"] = json.loads(item.pop("error_json") or "{}")
            try:
                item["progress_parameters"] = json.loads(item.get("progress_parameters_json") or "null")
            except (TypeError, ValueError):
                item["progress_parameters"] = None
            item.update(self._progress_estimate(item))
            trials = [dict(trial) for trial in con.execute("SELECT * FROM strategy_lab_optimization_trials WHERE optimization_id=? ORDER BY trial_number", (optimization_id,)).fetchall()]
        for trial in trials:
            for name in ("parameters", "train_metrics", "validation_metrics", "oos_metrics"):
                trial[name] = json.loads(trial.pop(name + "_json"))
        item["trials"] = trials
        return item

    def create_comparison(self, comparison_id: str, idempotency_key: str, request: dict[str, Any]) -> tuple[str, bool]:
        with self.connection() as con:
            existing = con.execute("SELECT comparison_id FROM strategy_lab_comparisons WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                return str(existing["comparison_id"]), False
            con.execute(
                "INSERT INTO strategy_lab_comparisons(comparison_id,idempotency_key,status,request_json,created_at) VALUES(?,?,?,?,?)",
                (comparison_id, idempotency_key, "QUEUED", _json(request), datetime.now(timezone.utc).isoformat()),
            )
            return comparison_id, True

    def finish_comparison(self, comparison_id: str, status: str, *, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        with self.connection() as con:
            con.execute(
                "UPDATE strategy_lab_comparisons SET status=?,result_json=?,error_json=?,completed_at=? WHERE comparison_id=?",
                (status, _json(result) if result is not None else None, _json(error) if error is not None else None, datetime.now(timezone.utc).isoformat(), comparison_id),
            )

    @staticmethod
    def _decode_comparison(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["request"] = json.loads(item.pop("request_json") or "{}")
        item["result"] = json.loads(item.pop("result_json") or "{}")
        item["error"] = json.loads(item.pop("error_json") or "{}")
        return item

    def get_comparison(self, comparison_id: str) -> dict[str, Any] | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM strategy_lab_comparisons WHERE comparison_id=?", (comparison_id,)).fetchone()
            return self._decode_comparison(row) if row else None

    def list_comparisons(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as con:
            return [self._decode_comparison(row) for row in con.execute("SELECT * FROM strategy_lab_comparisons ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()]
