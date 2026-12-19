from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from dashboard_react import server
from src.decision import ai_trade_desk_scan as scans
from src.decision.ai_trade_desk import AITradeDeskStore


@pytest.fixture
def desk(tmp_path, monkeypatch):
    store = AITradeDeskStore(tmp_path / "desk.db")
    monkeypatch.setattr(server, "_AI_TRADE_DESK_STORE", store)
    monkeypatch.setattr(server, "_stock_universe", lambda: (["QCOM"], {}))
    row = dict(ticker="QCOM", side="LONG", strategy="PRB1", level_type="resistance",
               level_price=99, entry_price=100, planned_entry_price=100, stop_price=99,
               take_profit_price=102, position_size_shares=10, risk_per_trade_pct=0.5,
               entry_day="2026-12-18", status="READY", lifecycle_status="PENDING_ENTRY",
               data_quality_complete=False, rr=2)
    def run(**kwargs):
        return dict(scan_timestamp=datetime.now(timezone.utc).isoformat(), timeframe="1D",
                    universe_size=1, params={"side_filter":kwargs["params"].side_filter},
                    signals=[row, dict(row, level_price=98), dict(row, status="chased_gap_skip"),
                             dict(row, lifecycle_status="EXPIRED")])
    monkeypatch.setattr(server, "run_market_screener", run)
    return TestClient(server.app), store


HUMAN = {"X-AI-Trade-Desk-Role": "human"}
BASE = "/api/ai-trade-desk/stock-scans/"


def test_exact_stock_snapshot_and_human_boundary(desk):
    client, store = desk
    assert client.get(BASE+"latest").json()["scan"] is None
    first = client.post("/api/market-screener?side=LONG", headers=HUMAN).json()["source_scan_id"]
    second = client.post("/api/market-screener", headers=HUMAN).json()["source_scan_id"]
    assert client.get(BASE+"latest").json()["scan"]["source_scan_id"] == second
    assert store.list() == []
    url = BASE+first+"/import"
    assert client.post(url, headers={"X-AI-Trade-Desk-Role":"ai"}).status_code == 403
    assert client.post(BASE+"missing/import", headers=HUMAN).status_code == 404
    for _ in range(2):
        result = client.post(url, headers=HUMAN, json={"entry":1}).json()
        assert len(result["proposal_ids"]) == 2
        assert sum(result["skipped"].values()) == 2
        assert result["orders_submitted"] == result["execution_intents_created"] == result["approvals_created"] == 0
    assert len(store.list()) == 2
    for card in store.list():
        assert card["status"] == "DISCOVERED" and card["entry"] == 100
        assert card["source_scan_id"] == first and not card["approval_id"]
        assert not store.ready_transition_check(card)["eligible"]
        assert len(store.observations(card["proposal_id"])) == 1


def test_full_ai_preserves_stock_review_checkpoint(desk, monkeypatch):
    client, store = desk
    jobs = scans.AITradeDeskScanManager(store.path, scans._run_ai_trade_desk_pipeline)
    monkeypatch.setattr(server, "_AI_TRADE_DESK_SCAN_JOBS", jobs)
    monkeypatch.setattr(jobs.executor, "submit", lambda fn, arg: fn(arg))
    response = client.post("/api/ai-trade-desk/scans/full-ai", headers=HUMAN,
                           json={"universe":"ALL_UNIVERSE"}).json()
    assert response["status"] == "REVIEW_PENDING", response
    payload = client.get("/api/ai-trade-desk/scans/"+response["scan_id"]+"/review-payload", headers=HUMAN).json()
    assert len({r["reviewed_observation_id"] for r in payload["candidates"]}) == 2
    assert all(r["proposal_status"] == "DISCOVERED" for r in payload["candidates"])


def test_empty_radar_does_not_scan_first_symbol(monkeypatch):
    from unittest.mock import MagicMock
    radar = MagicMock()
    radar.refresh.return_value = {}
    daily = MagicMock()
    daily.radar_rows.return_value = {}
    monkeypatch.setattr(server, "_radar_service", lambda: radar)
    monkeypatch.setattr(server, "_daily_trader_service", lambda: daily)
    monkeypatch.setattr(server, "_radar_setup_universe", lambda: {"valid":False,"selected_symbols":[]})
    result = scans._run_market_stages("test", lambda *_: None, lambda: False)
    assert result["candidate_count"] == 0
    daily.scan.assert_not_called()
