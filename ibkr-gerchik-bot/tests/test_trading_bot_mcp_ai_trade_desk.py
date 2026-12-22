from pathlib import Path

import pytest

from src.decision.ai_trade_desk import AITradeDeskStore
from src.mcp import trading_bot_server


def stock_candidate():
    return {
        "symbol": "QCOM",
        "strategy": "PRB1",
        "side": "LONG",
        "source_scan_id": "stock-" + "a" * 32,
        "scan_timestamp": "2026-12-18T16:00:00-05:00",
        "entry": 166.07,
        "planned_entry": 166.07,
        "stop": 159.61,
        "target": 182.22,
        "level": 161.65,
        "level_type": "resistance",
        "entry_touch_time": "2026-12-18T14:00:00-05:00",
        "rr": 2.5,
        "position_size": 58,
        "risk_pct": 0.5,
        "scanner_status": "READY",
        "lifecycle_status": "PENDING_ENTRY",
        "data_quality_complete": True,
        "setup_id": "qcom-prb1-2026-12-18",
    }


def test_mcp_screener_contract_persists_snapshot_metadata(monkeypatch):
    monkeypatch.setattr(
        trading_bot_server,
        "_dashboard_request",
        lambda *args, **kwargs: {
            "scan": {
                "source_scan_id": "stock-" + "b" * 32,
                "anchor_date": "2026-12-18",
                "latest_available_date": "2026-12-18",
                "anchor_message": "",
                "universe_size": 396,
                "signals": [{"status": "READY", "entry_day": "2026-12-18"},
                            {"status": "READY", "entry_day": "2026-12-17"}, {"status": "missed_due_to_gap"}],
            }
        },
    )
    result = trading_bot_server.run_stock_market_screener("2026-12-18")
    assert result["source_scan_id"] == "stock-" + "b" * 32
    assert result["ready_count"] == 1
    assert result["orders_submitted"] == 0

    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        trading_bot_server.run_stock_market_screener("12/18/2026")


def test_mcp_import_and_hermes_publish_round_trip(tmp_path: Path, monkeypatch):
    store = AITradeDeskStore(tmp_path / "decision.db")
    proposal = store.ingest(stock_candidate(), idempotency_key="mcp:stock:qcom")
    monkeypatch.setattr(trading_bot_server, "_desk_store", lambda: store)
    monkeypatch.setattr(
        trading_bot_server,
        "_dashboard_request",
        lambda *args, **kwargs: {
            "source_scan_id": proposal["source_scan_id"],
            "proposal_ids": [proposal["proposal_id"]],
            "skipped": {},
        },
    )

    imported = trading_bot_server.send_stock_scan_to_ai_trade_desk(proposal["source_scan_id"])
    assert imported["imported_count"] == 1
    queue = trading_bot_server.get_ai_trade_desk_review_queue()
    assert queue["count"] == 1
    card = queue["cards"][0]

    published = trading_bot_server.publish_hermes_trade_desk_review([{
        "proposal_id": card["proposal_id"],
        "revision": card["revision"],
        "review_result": "AI_REJECTED",
        "rating": 20,
        "ai_reasoning": ["Historical test review"],
        "strengths": ["Persisted level"],
        "weaknesses": ["Stale entry context"],
        "risk_observations": ["Human review required before any order"],
    }])
    assert published["published_count"] == 1
    assert not published["errors"]
    assert store.get(proposal["proposal_id"])["ai_review_status"] == "COMPLETED"
    assert store.get(proposal["proposal_id"])["status"] == "DISCOVERED"
    assert published["orders_submitted"] == 0


def test_mcp_import_rejects_non_stock_snapshot_id():
    with pytest.raises(ValueError, match="Stock Screener"):
        trading_bot_server.send_stock_scan_to_ai_trade_desk("run-not-stock")


def test_mcp_continuous_run_scopes_queue_and_reconciles_verdict_counts(tmp_path: Path, monkeypatch):
    store = AITradeDeskStore(tmp_path / "continuous.db")
    source_scan_id = "stock-" + "c" * 32
    proposal = store.ingest({**stock_candidate(), "source_scan_id": source_scan_id}, idempotency_key="mcp:continuous:qcom")
    monkeypatch.setattr(trading_bot_server, "_desk_store", lambda: store)
    calls = []

    def dashboard_request(path, **kwargs):
        calls.append(path)
        if path == "/api/market-screener":
            return {"scan": {"source_scan_id": source_scan_id, "anchor_date": "2026-12-18",
                              "latest_available_date": "2026-12-18", "anchor_message": "",
                              "universe_size": 396, "signals": [{"status": "READY", "entry_day": "2026-12-18"}]}}
        return {"source_scan_id": source_scan_id, "proposal_ids": [proposal["proposal_id"]], "skipped": {}}

    monkeypatch.setattr(trading_bot_server, "_dashboard_request", dashboard_request)
    run = trading_bot_server.start_stock_trade_desk_run("2026-12-18")
    run_id = run["run_id"]
    assert run["imported_count"] == 1
    queue = trading_bot_server.get_ai_trade_desk_review_queue(limit=100, run_id=run_id)
    assert queue["count"] == 1
    card = queue["cards"][0]
    published = trading_bot_server.publish_hermes_trade_desk_review([{
        "proposal_id": card["proposal_id"], "revision": card["revision"],
        "review_result": "AI_REJECTED", "rating": 10,
        "ai_reasoning": ["The setup is not current"], "strengths": [],
        "weaknesses": ["Stale entry"], "risk_observations": ["No order"],
    }], run_id=run_id)
    assert published["run"]["status"] == "COMPLETED"
    assert published["run"]["ai_rejected_count"] == 1
    assert store.get(proposal["proposal_id"])["board_column"] == "INVALIDATED"
    assert calls == ["/api/market-screener", f"/api/ai-trade-desk/stock-scans/{source_scan_id}/import"]
