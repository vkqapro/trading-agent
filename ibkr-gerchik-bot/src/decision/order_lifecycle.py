"""Read-only IBKR reconciliation for AI Trade Desk Paper orders."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from src.brokers.ibkr import IBKRClient
from src.execution import order_requests as oq

_LOCK = threading.Lock()
_LAST_SYNC = 0.0
_LAST_RESULT: dict[str, Any] = {"ok": True, "skipped": True, "reason": "not_synced"}
_SYNC_TTL = 12.0
_NY = ZoneInfo("America/New_York")


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _same_price(left: Any, right: Any) -> bool:
    return abs(_number(left) - _number(right)) <= 0.011


def _action(request: Mapping[str, Any]) -> str:
    return "BUY" if str(request.get("direction") or "").upper() == "LONG" else "SELL"


def _order_type(value: Any) -> str:
    return {"LIMIT": "LMT", "MARKET": "MKT", "STOP_LIMIT": "STP LMT"}.get(str(value or "LIMIT").upper(), "")


def _execution_after_request(execution: Mapping[str, Any], request: Mapping[str, Any]) -> bool:
    try:
        execution_at = datetime.fromisoformat(str(execution.get("time") or "").replace("Z", "+00:00"))
        request_at = datetime.fromisoformat(str(request.get("created_at") or ""))
        if execution_at.tzinfo is None:
            execution_at = execution_at.replace(tzinfo=_NY)
        if request_at.tzinfo is None:
            request_at = request_at.replace(tzinfo=_NY)
        return execution_at >= request_at
    except (TypeError, ValueError):
        return False


def _exit_reason(exit_fills: list[dict[str, Any]], details: Mapping[str, Any]) -> str:
    ids = {int(_number(row.get("order_id"))) for row in exit_fills}
    if details.get("target_order_id") and int(_number(details.get("target_order_id"))) in ids:
        return "TAKE_PROFIT"
    if details.get("stop_order_id") and int(_number(details.get("stop_order_id"))) in ids:
        return "STOP_LOSS"
    return "OTHER_BROKER_EXIT"


def _group_by_saved_ids(request: Mapping[str, Any], orders: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    result = request.get("result") if isinstance(request.get("result"), Mapping) else {}
    entry_id = int(_number(result.get("market_order_id")))
    stop_id = int(_number(result.get("stop_order_id")))
    target_id = int(_number(result.get("limit_order_id")))
    by_id = {int(_number(row.get("order_id"))): row for row in orders}
    entry = by_id.get(entry_id) if entry_id else None
    children = [by_id[key] for key in (stop_id, target_id) if key and key in by_id]
    expected_children = {key for key in (stop_id, target_id) if key}
    observed_children = {int(_number(row.get("order_id"))) for row in children}
    symbol = str(request.get("symbol") or "").upper()
    action = _action(request)
    if entry and expected_children.issubset(observed_children) and str(entry.get("symbol") or "").upper() == symbol and str(entry.get("action") or "").upper() == action:
        return entry, children
    # The entry may already be filled and gone from the open-orders list. The
    # saved bracket exits (exact order ids returned at placement) can still be
    # working at the broker for this symbol and side; that proves the trade is
    # live even though same-day executions no longer show the entry fill. The
    # state machine applies the open-position check before trusting this.
    exit_action = "SELL" if action == "BUY" else "BUY"
    live_exits = [
        row for row in children
        if str(row.get("symbol") or "").upper() == symbol
        and str(row.get("action") or "").upper() == exit_action
    ]
    if entry is None and entry_id and live_exits:
        return None, live_exits
    return None, []


def _strict_bracket_match(request: Mapping[str, Any], orders: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    symbol = str(request.get("symbol") or "").upper()
    action = _action(request)
    quantity = int(_number(request.get("quantity")))
    entry_price = _number(request.get("entry"))
    stop_price = _number(request.get("stop"))
    target_price = _number(request.get("target"))
    expected_type = _order_type(request.get("entry_order_type"))
    expected_ref = str(request.get("order_ref") or "")
    candidates = [
        row for row in orders
        if str(row.get("symbol") or "").upper() == symbol
        and str(row.get("action") or "").upper() == action
        and int(_number(row.get("quantity"))) == quantity
        and str(row.get("type") or "").upper() == expected_type
        and (not expected_ref or str(row.get("order_ref") or "") == expected_ref)
        and (expected_type not in {"LMT", "STP LMT"} or _same_price(row.get("limit_price"), entry_price))
    ]
    groups: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for entry in candidates:
        parent_id = int(_number(entry.get("order_id")))
        children = [row for row in orders if int(_number(row.get("parent_id"))) == parent_id]
        exit_action = "SELL" if action == "BUY" else "BUY"
        stop = next((row for row in children if str(row.get("action") or "").upper() == exit_action and str(row.get("type") or "").upper() == "STP" and int(_number(row.get("quantity"))) == quantity and _same_price(row.get("stop_price"), stop_price)), None)
        target = next((row for row in children if str(row.get("action") or "").upper() == exit_action and str(row.get("type") or "").upper() == "LMT" and int(_number(row.get("quantity"))) == quantity and _same_price(row.get("limit_price"), target_price)), None)
        if expected_ref:
            stop = stop if stop and str(stop.get("order_ref") or "") == f"{expected_ref[:27]}-SL" else None
            target = target if target and str(target.get("order_ref") or "") == f"{expected_ref[:27]}-TP" else None
        if stop and target:
            groups.append((entry, [stop, target]))
    return groups[0] if len(groups) == 1 else (None, [])


def _request_ids(request: Mapping[str, Any], entry: Mapping[str, Any] | None, children: list[dict[str, Any]]) -> tuple[int, set[int]]:
    result = request.get("result") if isinstance(request.get("result"), Mapping) else {}
    entry_id = int(_number((entry or {}).get("order_id") or result.get("market_order_id")))
    ids = {entry_id} if entry_id else set()
    for key in ("stop_order_id", "limit_order_id"):
        value = int(_number(result.get(key)))
        if value:
            ids.add(value)
    ids.update(int(_number(row.get("order_id"))) for row in children if _number(row.get("order_id")))
    return entry_id, ids


def _make_lifecycle(
    request: Mapping[str, Any],
    orders: list[dict[str, Any]],
    positions: list[dict[str, Any]],
    executions: list[dict[str, Any]],
    previous: Mapping[str, Any] | None,
    unique_symbol_request: bool,
) -> dict[str, Any]:
    entry, children = _group_by_saved_ids(request, orders)
    if entry is None and not children:
        # No live saved-id exits either: fall back to the price-based bracket
        # scan. When saved-id exits are present the strict scan cannot help
        # (the filled entry is no longer a candidate) and must not mask them.
        entry, children = _strict_bracket_match(request, orders)
    entry_id, order_ids = _request_ids(request, entry, children)
    stop_order = next((row for row in children if str(row.get("type") or "").upper() == "STP"), None)
    target_order = next((row for row in children if str(row.get("type") or "").upper() == "LMT"), None)
    symbol = str(request.get("symbol") or "").upper()
    position = next((row for row in positions if str(row.get("symbol") or "").upper() == symbol), None)
    position_qty = _number((position or {}).get("position"))
    entry_fills = sum(_number(row.get("shares")) for row in executions if int(_number(row.get("order_id"))) == entry_id)
    exit_fills = [row for row in executions if int(_number(row.get("order_id"))) in order_ids and int(_number(row.get("order_id"))) != entry_id]
    if not exit_fills and unique_symbol_request and previous and previous.get("state") == "ACTIVE_ORDER" and abs(position_qty) <= 1e-9:
        side = "SLD" if _action(request) == "BUY" else "BOT"
        exit_fills = [row for row in executions if str(row.get("symbol") or "").upper() == symbol and str(row.get("side") or "").upper() == side and _execution_after_request(row, request)]

    details = {
        "request_id": request.get("id"),
        "symbol": symbol,
        "direction": str(request.get("direction") or "").upper(),
        "quantity_requested": int(_number(request.get("quantity"))),
        "entry_order_id": entry_id or None,
        "stop_order_id": int(_number((stop_order or {}).get("order_id"))) or None,
        "target_order_id": int(_number((target_order or {}).get("order_id"))) or None,
        "child_order_ids": sorted(order_ids - ({entry_id} if entry_id else set())),
        "broker_order_status": (entry or {}).get("status"),
        "quantity_filled": max(_number((entry or {}).get("filled")), entry_fills),
        "quantity_remaining": _number((entry or {}).get("remaining")),
        "average_fill_price": _number((entry or {}).get("avg_fill_price")) or None,
        "position_quantity": position_qty,
        "observed_at": datetime.now(_NY).isoformat(timespec="seconds"),
    }
    state = "ORDER_RECONCILIATION"
    result = request.get("result") if isinstance(request.get("result"), Mapping) else {}
    error_text = " ".join(str(item) for item in result.get("reasons", []) if item)
    reason = "No unique transmitted IBKR order group matching symbol, side, quantity, entry, stop, and target was found."
    if "163" in error_text and "Percentage constraint" in error_text:
        reason = "IBKR precautionary constraint 163 needs confirmation. Keep this card in ORDER CHECK until TWS shows the bracket transmitted and IBKR sync matches it."
        details["request_error"] = error_text
    prior_state = str((previous or {}).get("state") or "")
    if prior_state == "CLOSED_ORDER":
        state = prior_state
        reason = str((previous or {}).get("reason") or "Broker-confirmed trade is closed.")
    elif prior_state == "ACTIVE_ORDER" and exit_fills and abs(position_qty) <= 1e-9:
        state = "CLOSED_ORDER"
        reason = "IBKR reports the position flat after an exit execution."
        details["exit_reason"] = _exit_reason(exit_fills, details)
        details["exit_execution_ids"] = [row.get("exec_id") for row in exit_fills if row.get("exec_id")]
        details["exit_quantity"] = sum(_number(row.get("shares")) for row in exit_fills)
        details["exit_price"] = exit_fills[-1].get("price")
        details["realized_pnl"] = sum(_number(row.get("realized_pnl")) for row in exit_fills)
        details["closed_at"] = exit_fills[-1].get("time") or details["observed_at"]
    elif entry_fills > 0 and exit_fills and abs(position_qty) <= 1e-9:
        state = "CLOSED_ORDER"
        reason = "IBKR executions confirm an entry and subsequent exit; the position is flat."
        details["exit_reason"] = _exit_reason(exit_fills, details)
        details["exit_execution_ids"] = [row.get("exec_id") for row in exit_fills if row.get("exec_id")]
        details["exit_quantity"] = sum(_number(row.get("shares")) for row in exit_fills)
        details["exit_price"] = exit_fills[-1].get("price")
        details["realized_pnl"] = sum(_number(row.get("realized_pnl")) for row in exit_fills)
        details["closed_at"] = exit_fills[-1].get("time") or details["observed_at"]
    elif entry is None and abs(position_qty) > 1e-9 and (
        entry_fills > 0 or (prior_state == "PLACED_ORDER" and (position_qty > 0) == (_action(request) == "BUY"))
    ):
        state = "ACTIVE_ORDER"
        reason = "IBKR execution or a position following a previously matched entry confirms the trade is active."
    elif entry is None and children and abs(position_qty) > 1e-9 and (position_qty > 0) == (_action(request) == "BUY"):
        # Entry filled in an earlier session: reqExecutions only returns the
        # current day, so the fill is invisible; the saved bracket exits still
        # working at the broker plus an open position prove the trade is live.
        state = "ACTIVE_ORDER"
        reason = "The entry filled in an earlier session: the saved IBKR bracket exit orders are still working and the position is open."
    elif entry is not None:
        status = str(entry.get("status") or "").lower().replace(" ", "")
        filled = details["quantity_filled"]
        exits = sum(_number(row.get("shares")) for row in exit_fills)
        if exits > 0 and abs(position_qty) <= 1e-9 and (prior_state == "ACTIVE_ORDER" or filled > 0):
            state = "CLOSED_ORDER"
            reason = "IBKR reports the position flat after a linked or uniquely attributable exit execution."
            details["exit_reason"] = _exit_reason(exit_fills, details)
            details["exit_execution_ids"] = [row.get("exec_id") for row in exit_fills if row.get("exec_id")]
            details["exit_quantity"] = exits
            details["exit_price"] = exit_fills[-1].get("price")
            details["realized_pnl"] = sum(_number(row.get("realized_pnl")) for row in exit_fills)
            details["closed_at"] = exit_fills[-1].get("time") or details["observed_at"]
        elif filled > 0 or (abs(position_qty) > 1e-9 and (entry_id in {int(_number(row.get("order_id"))) for row in executions} or status in {"filled", "partiallyfilled"})):
            state = "ACTIVE_ORDER"
            reason = "IBKR confirms an entry fill or open position."
        elif status in {"submitted", "presubmitted", "pendingsubmit", "apipending", "accepted", "pendingcancel", "pendingreplace"} and _number(entry.get("remaining")) > 0:
            state = "PLACED_ORDER"
            reason = "IBKR confirms the entry order is working and not yet filled."
        details["reason"] = reason
    details["reason"] = reason
    return {"state": state, **details}


def sync_ai_trade_desk_orders(store: Any, *, force: bool = False) -> dict[str, Any]:
    """Read IBKR order/position/execution snapshots and persist card lifecycle."""
    global _LAST_SYNC, _LAST_RESULT
    if not _LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "sync_in_progress"}
    try:
        now = time.monotonic()
        if not force and now - _LAST_SYNC < _SYNC_TTL:
            return {**_LAST_RESULT, "skipped": True, "reason": "fresh_cache"}
        broker = IBKRClient()
        try:
            broker.config = replace(broker.config, client_id=96, reconnect_retries=1, reconnect_delay_seconds=0)
            broker.connect()
            open_orders = broker.get_open_orders()
            positions = broker.get_positions()
            executions = broker.get_executions()
        finally:
            try:
                broker.disconnect()
            except Exception:
                pass

        requests = [
            row for row in oq.list_requests()
            if isinstance(row, dict)
            and str(row.get("source") or "").startswith("AI_TRADE_DESK_MANUAL")
            and row.get("proposal_id")
            and row.get("action") == "place"
            and row.get("status") in {oq.DONE, oq.RECONCILIATION_REQUIRED}
        ]
        latest_by_proposal: dict[str, dict[str, Any]] = {}
        for row in requests:
            proposal_id = str(row.get("proposal_id") or "")
            current = latest_by_proposal.get(proposal_id)
            if current is None or str(row.get("created_at") or "") > str(current.get("created_at") or ""):
                latest_by_proposal[proposal_id] = row
        requests = list(latest_by_proposal.values())
        symbol_request_counts: dict[str, int] = {}
        for row in requests:
            symbol = str(row.get("symbol") or "").upper()
            symbol_request_counts[symbol] = symbol_request_counts.get(symbol, 0) + 1
        changed = 0
        processed = 0
        states: dict[str, int] = {}
        for request in requests:
            previous = store.order_lifecycle(str(request["proposal_id"]))
            lifecycle = _make_lifecycle(
                request, open_orders, positions, executions, previous,
                symbol_request_counts.get(str(request.get("symbol") or "").upper(), 0) == 1,
            )
            if lifecycle["state"] == "ORDER_RECONCILIATION" and previous is None:
                request_day = str(request.get("created_at") or "")[:10]
                today = datetime.now(_NY).date().isoformat()
                if request_day != today:
                    continue
            processed += 1
            lifecycle["broker_snapshot_open_order_count"] = len(open_orders)
            lifecycle["broker_snapshot_position_count"] = len(positions)
            store.set_order_lifecycle(str(request["id"]), str(request["proposal_id"]), lifecycle)
            if previous is None or previous.get("state") != lifecycle["state"]:
                changed += 1
            states[lifecycle["state"]] = states.get(lifecycle["state"], 0) + 1
            if lifecycle["state"] in {"PLACED_ORDER", "ACTIVE_ORDER", "CLOSED_ORDER"}:
                result = request.get("result") if isinstance(request.get("result"), dict) else {}
                result = {
                    **result,
                    "market_order_id": lifecycle.get("entry_order_id") or result.get("market_order_id"),
                    "stop_order_id": lifecycle.get("stop_order_id") or result.get("stop_order_id"),
                    "limit_order_id": lifecycle.get("target_order_id") or result.get("limit_order_id"),
                    "broker_order_status": lifecycle.get("broker_order_status"),
                    "filled": lifecycle.get("quantity_filled", 0),
                    "remaining": lifecycle.get("quantity_remaining", 0),
                    "reconciliation_required": False,
                    "reconciled_with_ibkr": True,
                }
                oq.update_request(str(request["id"]), status=oq.DONE, result=result,
                                  message=f"Reconciled with IBKR: {lifecycle['state']} (order {lifecycle.get('entry_order_id')}).")
        _LAST_SYNC = time.monotonic()
        _LAST_RESULT = {"ok": True, "skipped": False, "changed": changed, "tracked_requests": processed, "states": states}
        return dict(_LAST_RESULT)
    except Exception as exc:
        _LAST_SYNC = time.monotonic()
        _LAST_RESULT = {"ok": False, "skipped": False, "error": str(exc), "tracked_requests": 0}
        return dict(_LAST_RESULT)
    finally:
        _LOCK.release()
