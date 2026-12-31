"""Regression tests for IBKR order reconciliation (src/decision/order_lifecycle.py).

Covers the 2026-12-25 ORDER CHECK stuck-state bug: entries filled on a prior
session disappear from reqAllOpenOrders(), and reqExecutions() only returns the
current day, so the day-2 sync demoted ACTIVE_ORDER cards back to
ORDER_RECONCILIATION with no recovery path. Fix: saved bracket exit order ids
that are still working at the broker + an open position prove the trade is live.
"""

from src.decision.order_lifecycle import _group_by_saved_ids, _make_lifecycle


def _request(**overrides):
    request = {
        "id": "req-1",
        "proposal_id": "aitd-test",
        "symbol": "KMB",
        "direction": "LONG",
        "quantity": 32,
        "entry": 103.27,
        "stop": 100.4475,
        "target": 108.915,
        "entry_order_type": "LIMIT",
        "created_at": "2026-12-22T18:51:29",
        "result": {"market_order_id": 1615, "stop_order_id": 1616, "limit_order_id": 1617},
    }
    request.update(overrides)
    return request


def _order_row(order_id, symbol, action, order_type, quantity, *, parent_id=0,
               limit_price=0.0, stop_price=0.0, status="Submitted",
               order_ref="", filled=0.0, remaining=None, avg_fill_price=0.0):
    return {
        "order_id": order_id,
        "parent_id": parent_id,
        "symbol": symbol,
        "action": action,
        "quantity": quantity,
        "type": order_type,
        "status": status,
        "limit_price": limit_price,
        "stop_price": stop_price,
        "order_ref": order_ref,
        "filled": filled,
        "remaining": quantity - filled if remaining is None else remaining,
        "avg_fill_price": avg_fill_price,
    }


def _exit_rows(symbol="KMB", quantity=32, stop_price=102.42, limit_price=108.92, refs=True):
    """The two saved bracket exits, still working at the broker the next day."""
    stop_ref = "AITD-6e524c8db5252fa4a3eabd-SL" if refs else ""
    target_ref = "AITD-6e524c8db5252fa4a3eabd-TP" if refs else ""
    return [
        _order_row(1616, symbol, "SELL", "STP", quantity, stop_price=stop_price, order_ref=stop_ref),
        _order_row(1617, symbol, "SELL", "LMT", quantity, limit_price=limit_price, order_ref=target_ref),
    ]


def test_filled_entry_with_live_saved_exits_recovers_active_order():
    """The 2026-12-25 bug: KMB 32-sh entry filled Dec 22; on Dec 23 the entry
    is gone from open orders and same-day executions are empty, so the old
    code demoted ACTIVE_ORDER -> ORDER_RECONCILIATION forever. Two requests
    share the symbol (unique_symbol_request=False) and the stop was moved in
    TWS (102.42 vs requested 100.4475) — the saved-id path must not care."""
    lifecycle = _make_lifecycle(
        _request(), _exit_rows(), [{"symbol": "KMB", "position": 36.0}],
        [], {"state": "ACTIVE_ORDER"}, unique_symbol_request=False,
    )
    assert lifecycle["state"] == "ACTIVE_ORDER"
    assert lifecycle["entry_order_id"] == 1615
    assert lifecycle["stop_order_id"] == 1616
    assert lifecycle["target_order_id"] == 1617
    assert lifecycle["position_quantity"] == 36.0
    assert "earlier session" in lifecycle["reason"]


def test_day2_recovery_without_order_refs_and_moved_stop():
    """PFE variant: request had no order_ref, exits lost their refs in TWS,
    stop moved (25.65 vs requested 25.2506), prior state was already
    ORDER_RECONCILIATION (stale Error 163 reason). Recovery must still work
    and the 163 text must not override the confirmed state reason."""
    request = _request(
        symbol="PFE", quantity=11, entry=26.3288, stop=25.2506, target=28.4853,
        result={"market_order_id": 1600, "stop_order_id": 1601, "limit_order_id": 1602,
                "reasons": ["Error 163, reqId 1600: The following order \"ID:1600\" price exceeds the Percentage constraint of 3%."]},
    )
    orders = [
        _order_row(1601, "PFE", "SELL", "STP", 11, stop_price=25.65),
        _order_row(1602, "PFE", "SELL", "LMT", 11, limit_price=28.49),
    ]
    lifecycle = _make_lifecycle(
        request, orders, [{"symbol": "PFE", "position": 11.0}],
        [], {"state": "ORDER_RECONCILIATION"}, unique_symbol_request=True,
    )
    assert lifecycle["state"] == "ACTIVE_ORDER"
    assert lifecycle["entry_order_id"] == 1600
    assert lifecycle["stop_order_id"] == 1601
    assert lifecycle["target_order_id"] == 1602
    assert "earlier session" in lifecycle["reason"]
    assert lifecycle["request_error"].startswith("Error 163")


def test_same_day_fill_keeps_original_reason_and_priority():
    """When the entry fill is still visible (same day), the original
    ACTIVE_ORDER branch must fire first — the new branch only handles the
    multi-day case."""
    request = _request()
    executions = [{"order_id": 1615, "shares": 32, "side": "BUY", "time": "2026-12-22T19:05:00-05:00"}]
    lifecycle = _make_lifecycle(
        request, _exit_rows(), [{"symbol": "KMB", "position": 36.0}],
        executions, None, unique_symbol_request=False,
    )
    assert lifecycle["state"] == "ACTIVE_ORDER"
    assert lifecycle["reason"] == "IBKR execution or a position following a previously matched entry confirms the trade is active."


def test_filled_entry_without_live_exits_stays_fail_closed():
    """Open position alone is not proof: with no broker orders tied to the
    saved ids the card must remain in ORDER CHECK for human review."""
    lifecycle = _make_lifecycle(
        _request(), [], [{"symbol": "KMB", "position": 36.0}],
        [], {"state": "ACTIVE_ORDER"}, unique_symbol_request=False,
    )
    assert lifecycle["state"] == "ORDER_RECONCILIATION"


def test_flat_position_does_not_recover():
    """Exits alive but position flat means the bracket completed or was
    cancelled — not an active trade; stay in reconciliation."""
    lifecycle = _make_lifecycle(
        _request(), _exit_rows(), [{"symbol": "KMB", "position": 0.0}],
        [], {"state": "ACTIVE_ORDER"}, unique_symbol_request=False,
    )
    assert lifecycle["state"] == "ORDER_RECONCILIATION"


def test_wrong_side_position_does_not_recover():
    """A LONG request must not recover against a short position."""
    lifecycle = _make_lifecycle(
        _request(), _exit_rows(), [{"symbol": "KMB", "position": -36.0}],
        [], {"state": "ACTIVE_ORDER"}, unique_symbol_request=False,
    )
    assert lifecycle["state"] == "ORDER_RECONCILIATION"


def test_working_entry_with_children_still_places_order():
    """Pre-existing happy path: entry still working + saved children present
    -> PLACED_ORDER, unchanged by the fix."""
    orders = [
        _order_row(1615, "KMB", "BUY", "LMT", 32, limit_price=103.27,
                   order_ref="AITD-6e524c8db5252fa4a3eabd44"),
        _order_row(1616, "KMB", "SELL", "STP", 32, parent_id=1615, stop_price=100.4475),
        _order_row(1617, "KMB", "SELL", "LMT", 32, parent_id=1615, limit_price=108.915),
    ]
    lifecycle = _make_lifecycle(_request(), orders, [], [], None, unique_symbol_request=False)
    assert lifecycle["state"] == "PLACED_ORDER"
    assert lifecycle["entry_order_id"] == 1615
    assert lifecycle["stop_order_id"] == 1616
    assert lifecycle["target_order_id"] == 1617


def test_saved_id_recovery_requires_matching_symbol_and_exit_side():
    """The live-exit fallback must reject rows that are not this request's
    exits: wrong symbol or wrong side."""
    request = _request()
    entry, children = _group_by_saved_ids(request, _exit_rows(symbol="PFE"))
    assert entry is None and children == []
    entry, children = _group_by_saved_ids(request, _exit_rows().copy())
    assert entry is None and len(children) == 2  # correct symbol+side -> live exits
    wrong_side = [_order_row(1616, "KMB", "BUY", "STP", 32, stop_price=102.42)]
    entry, children = _group_by_saved_ids(request, wrong_side)
    assert entry is None and children == []