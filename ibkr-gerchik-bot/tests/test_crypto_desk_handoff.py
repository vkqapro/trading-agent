from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi.testclient import TestClient

from dashboard_react import server
from src.crypto_radar.screener_store import CryptoScreenerStore
from src.decision.ai_trade_desk import AITradeDeskStore
from src.decision import hermes_review
from src.decision.ai_trade_desk_scan import AITradeDeskScanManager


def test_crypto_ready_uses_utc_day_across_new_york_midnight(monkeypatch):
    from src.decision import ai_trade_desk
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 21, 2, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(ai_trade_desk, "datetime", FixedDateTime)
    source = dict(asset_class="crypto", stock_signal_index=0, entry_day="2026-12-21",
                  requested_anchor="2026-12-21", scan_timestamp="2026-12-20T21:00:00-05:00",
                  lifecycle_status="PENDING_ENTRY", data_quality_complete=True)
    proposal = dict(source_scan_id="scan", source_timestamp=source["scan_timestamp"],
                    scanner_lifecycle="PENDING_ENTRY", source=source)
    assert AITradeDeskStore.ready_transition_check(proposal)["eligible"] is True
    proposal["source"] = {**source, "entry_day": "2026-12-20", "requested_anchor": "2026-12-20"}
    assert AITradeDeskStore.ready_transition_check(proposal)["reason_code"] == "HISTORICAL_CRYPTO_SIGNAL"


def test_crypto_screener_current_day_uses_new_york(monkeypatch):
    from dashboard_react import market_screener
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is market_screener.NEW_YORK
            return cls(2026, 12, 20, 21, 5, tzinfo=market_screener.NEW_YORK)
    monkeypatch.setattr(market_screener, "datetime", FixedDateTime)
    assert market_screener._is_current_session_date("2026-12-20", asset_class="crypto")
    assert not market_screener._is_current_session_date("2026-12-21", asset_class="crypto")


def test_crypto_manual_place_is_confirmed_demo_only_and_reserved_once(tmp_path, monkeypatch):
    desk = AITradeDeskStore(tmp_path / "desk.db")
    monkeypatch.setattr(server, "_CRYPTO_DESK_STORE", desk)
    monkeypatch.setattr(server, "CRYPTO_SETTINGS", SimpleNamespace(okx_simulated_trading=True, okx_account_mode="spot"))
    card = desk.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
                            source_scan_id="test", scan_timestamp=datetime.now(timezone.utc).isoformat(), setup_id="btc", entry=100, stop=95, target=110, rr=2,
                            level=99, level_type="support", scanner_status="READY",
                            lifecycle_status="PENDING_ENTRY", data_quality_complete=True), idempotency_key="btc")
    card = desk.update(card["proposal_id"], {"revision": card["revision"], "cash_allocation": 1000, "max_risk_pct": 1}, actor="human")
    card = desk.transition(card["proposal_id"], "READY", actor="human")
    calls = []
    def fake_execution(request, **kwargs):
        calls.append((request, kwargs))
        return {"ok": True, "status": "submitted", "okx_order_id": "demo-123", "quantity": request.quantity,
                "message": "Demo order submitted"}
    monkeypatch.setattr(server, "execute_manual_demo_order", fake_execution)
    client = TestClient(server.app)
    url = f"/api/ai-crypto-trade-desk/proposals/{card['proposal_id']}/place"
    headers = {"X-AI-Trade-Desk-Role": "human"}
    observation_id = desk.latest_reviewable_observation(card["proposal_id"])["observation_id"]
    assert client.post(url, json={"confirmed": True, "revision": card["revision"]}).status_code == 403
    assert client.post(url, headers=headers, json={"revision": card["revision"]}).status_code == 400
    assert client.post(url, headers=headers, json={"confirmed": True, "revision": card["revision"], "observation_id": "stale"}).status_code == 409
    assert client.post(url, headers=headers, json={"confirmed": True, "revision": card["revision"] + 1, "observation_id": observation_id}).status_code == 409
    response = client.post(url, headers=headers, json={"confirmed": True, "revision": card["revision"], "observation_id": observation_id})
    assert response.status_code == 200, response.text
    assert response.json()["id"] == "demo-123"
    assert calls[0][1]["strict_quantity"] is True
    assert calls[0][1]["client_order_id"].startswith("cd")
    assert desk.get(card["proposal_id"])["status"] == "SUBMITTED"
    assert client.post(url, headers=headers, json={"confirmed": True, "revision": card["revision"]}).status_code == 409
    assert len(calls) == 1


def test_crypto_order_claim_survives_races_and_uncertain_results(tmp_path):
    desk = AITradeDeskStore(tmp_path / "desk.db")
    card = desk.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
                            source_scan_id="test", scan_timestamp=datetime.now(timezone.utc).isoformat(), setup_id="btc", entry=100, stop=95, target=110, rr=2,
                            level=99, level_type="support", scanner_status="READY",
                            lifecycle_status="PENDING_ENTRY", data_quality_complete=True), idempotency_key="btc")
    card = desk.transition(card["proposal_id"], "READY", actor="human")
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: desk.claim_crypto_order(card["proposal_id"], card["revision"], "READY"), range(2)))
    assert sum(c is None for c in claims) == 1
    assert next(c for c in claims if c is not None)["state"] == "SUBMITTING"
    desk.finish_crypto_order(card["proposal_id"], {"ok": False, "message": "network timeout"})
    assert desk.claim_crypto_order(card["proposal_id"], card["revision"], "READY")["state"] == "RECONCILIATION_REQUIRED"
    import pytest
    with pytest.raises(ValueError, match="order attempt exists"):
        desk.update(card["proposal_id"], {"revision": card["revision"]}, actor="human")


def test_crypto_retry_is_allowed_only_when_no_submission_occurred(tmp_path):
    desk = AITradeDeskStore(tmp_path / "desk.db")
    card = desk.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
                            source_scan_id="test", scan_timestamp=datetime.now(timezone.utc).isoformat(),
                            setup_id="btc", entry=100, stop=95, target=110, rr=2, level=99,
                            level_type="support", scanner_status="READY", lifecycle_status="PENDING_ENTRY",
                            data_quality_complete=True), idempotency_key="btc")
    card = desk.transition(card["proposal_id"], "READY", actor="human")
    assert desk.claim_crypto_order(card["proposal_id"], card["revision"], "READY") is None
    desk.finish_crypto_order(card["proposal_id"], {"ok": False, "submission_attempted": False})
    assert desk.crypto_order_attempt(card["proposal_id"])["state"] == "NOT_SUBMITTED"
    assert desk.claim_crypto_order(card["proposal_id"], card["revision"], "READY") is None
    desk.finish_crypto_order(card["proposal_id"], {"ok": False, "submission_attempted": True})
    assert desk.claim_crypto_order(card["proposal_id"], card["revision"], "READY")["state"] == "RECONCILIATION_REQUIRED"


def test_reconciliation_reads_existing_demo_order_without_retry(tmp_path, monkeypatch):
    desk = AITradeDeskStore(tmp_path / "desk.db")
    monkeypatch.setattr(server, "_CRYPTO_DESK_STORE", desk)
    monkeypatch.setattr(server, "CRYPTO_SETTINGS", SimpleNamespace(okx_simulated_trading=True, okx_account_mode="spot"))
    card = desk.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
                            source_scan_id="test", scan_timestamp=datetime.now(timezone.utc).isoformat(),
                            setup_id="btc", entry=100, stop=95, target=110, rr=2, level=99,
                            level_type="support", scanner_status="READY", lifecycle_status="PENDING_ENTRY",
                            data_quality_complete=True), idempotency_key="btc")
    card = desk.transition(card["proposal_id"], "READY", actor="human")
    desk.claim_crypto_order(card["proposal_id"], card["revision"], "READY", client_order_id="cd123")
    desk.finish_crypto_order(card["proposal_id"], {"ok": False, "client_order_id": "cd123", "message": "timeout"})
    class FakeOKX:
        matched = False
        def order_details(self, **kwargs):
            assert kwargs == {"inst_id": "BTC-USDT", "client_order_id": "cd123"}
            return {"data": [{"instId": "BTC-USDT", "clOrdId": "cd123" if self.matched else "different", "ordId": "demo-1", "state": "live"}]}
    monkeypatch.setattr(server, "OKXClient", FakeOKX)
    client = TestClient(server.app)
    url = f"/api/ai-crypto-trade-desk/proposals/{card['proposal_id']}"
    assert client.get(url).json()["crypto_order_attempt"]["state"] == "RECONCILIATION_REQUIRED"
    assert client.post(url + "/reconcile-order").status_code == 403
    assert client.post(url + "/reconcile-order", headers={"X-AI-Trade-Desk-Role": "human"}).status_code == 409
    assert desk.crypto_order_attempt(card["proposal_id"])["state"] == "RECONCILIATION_REQUIRED"
    FakeOKX.matched = True
    response = client.post(url + "/reconcile-order", headers={"X-AI-Trade-Desk-Role": "human"})
    assert response.status_code == 200, response.text
    assert response.json()["orders_submitted"] == 0
    assert response.json()["result"]["okx_order_id"] == "demo-1"
    assert desk.get(card["proposal_id"])["status"] == "SUBMITTED"
    desk.finish_crypto_order(card["proposal_id"], {"ok": False, "message": "late timeout"})
    assert desk.crypto_order_attempt(card["proposal_id"])["state"] == "SUBMITTED"


def test_crypto_snapshot_import_is_isolated_and_preserves_fractional_quantity(tmp_path, monkeypatch):
    stock = AITradeDeskStore(tmp_path / "stock.db")
    crypto = AITradeDeskStore(tmp_path / "crypto.db")
    snapshots = CryptoScreenerStore(tmp_path / "snapshots.db")
    monkeypatch.setattr(server, "_AI_TRADE_DESK_STORE", stock)
    monkeypatch.setattr(server, "_CRYPTO_DESK_STORE", crypto)
    monkeypatch.setattr(server, "_CRYPTO_SCREENER_STORE", snapshots)
    row = dict(ticker="BTC-USDT", side="LONG", strategy="PRB1", level_type="resistance",
               level_price=99000, entry_price=100000, planned_entry_price=100000,
               stop_price=99000, take_profit_price=102000, position_size_shares=0.01,
               risk_per_trade_pct=1, entry_day="2026-12-20", status="READY",
               lifecycle_status="PENDING_ENTRY", data_quality_complete=True, rr=2)
    scan_id = snapshots.save(dict(scan_timestamp=datetime.now(timezone.utc).isoformat(),
                                  timeframe="1D", anchor_date="2026-12-20",
                                  anchor_message="", signals=[row, dict(row, status="chased_gap_skip")]))
    assert snapshots.snapshot(scan_id)["source_scan_id"] == scan_id
    assert len(snapshots.snapshot(scan_id)["signals"]) == 2
    client = TestClient(server.app)
    latest = client.get("/api/ai-crypto-trade-desk/crypto-scans/latest")
    assert latest.status_code == 200, latest.text
    assert latest.json()["scan"]["source_scan_id"] == scan_id
    assert latest.json()["scan"]["ready"] == 1
    assert "signals" not in latest.json()["scan"]
    url = f"/api/ai-crypto-trade-desk/crypto-scans/{scan_id}/import"
    assert client.post(url).status_code == 403
    assert client.post("/api/ai-crypto-trade-desk/crypto-scans/missing/import",
                       headers={"X-AI-Trade-Desk-Role": "human"}).status_code == 404
    assert crypto.list() == []
    result = client.post(url, headers={"X-AI-Trade-Desk-Role": "human"}).json()
    assert len(result["proposal_ids"]) == 1, result
    assert sum(result["skipped"].values()) == 1
    assert result["orders_submitted"] == 0
    assert result["approvals_created"] == 0
    assert result["execution_intents_created"] == 0
    repeated = client.post(url, headers={"X-AI-Trade-Desk-Role": "human"}).json()
    assert repeated["proposal_ids"] == result["proposal_ids"]
    assert repeated["skipped"] == result["skipped"]
    assert len(crypto.list()) == 1
    assert len(crypto.observations(result["proposal_ids"][0])) == 1
    assert stock.list() == []
    card = crypto.get(result["proposal_ids"][0])
    assert card["source_scan_id"] == scan_id
    assert card["anchor_date"] == "2026-12-20"
    assert card["source"]["asset_class"] == "crypto"
    assert card["direction"] == "LONG"
    assert card["strategy"] == "PRB1"
    assert card["scanner_status"] == "READY"
    assert card["scanner_lifecycle"] == "PENDING_ENTRY"
    assert not card["approval_id"]
    assert card["quantity"] > 0
    listing = client.get("/api/ai-crypto-trade-desk/proposals").json()
    assert client.get("/api/ai-crypto-trade-desk/proposals?status=INVALID").status_code == 400
    assert listing["proposals"][0]["proposal_id"] == card["proposal_id"]
    assert listing["proposals"][0]["kanban_projection"] == "ACTIVE_OPPORTUNITY"
    proposal_url = f"/api/ai-crypto-trade-desk/proposals/{card['proposal_id']}"
    assert client.get(f"/api/ai-trade-desk/proposals/{card['proposal_id']}").status_code == 404
    detail = client.get(proposal_url).json()
    assert detail["proposal"]["symbol"] == "BTC-USDT"
    assert len(detail["observations"]) == 1
    assert detail["observations"][0]["source_scan_id"] == scan_id
    headers = {"X-AI-Trade-Desk-Role": "human"}
    missing_review = client.post("/api/ai-crypto-trade-desk/scans/missing/review-reconcile",
                                 headers=headers)
    assert missing_review.status_code == 422
    assert client.post("/api/ai-crypto-trade-desk/proposals/missing/ai-review/prepare",
                       headers=headers).status_code == 404
    assert client.post(proposal_url + "/ai-review/prepare").status_code == 403
    prepared = client.post(proposal_url + "/ai-review/prepare", headers=headers)
    assert prepared.status_code == 200, prepared.text
    review_payload = prepared.json()["review_payload"]
    assert review_payload["symbol"] == "BTC-USDT"
    assert review_payload["reviewed_source_scan_id"] == scan_id
    assert review_payload["reviewed_observation_id"] == detail["observations"][0]["observation_id"]
    assert crypto.get(card["proposal_id"])["status"] == "DISCOVERED"
    preview = client.post("/api/ai-crypto-trade-desk/preview", headers=headers,
                          json={"direction": "LONG", "entry": 100000, "stop": 99000,
                                "target": 102000, "rr": 2, "cash_allocation": 1000,
                                "max_risk_pct": 1}).json()["preview"]
    assert 0 < preview["quantity"] < 1
    invalid_preview = client.post("/api/ai-crypto-trade-desk/preview", headers=headers,
                                  json={"direction": "LONG", "entry": 100000, "stop": 101000,
                                        "target": 102000, "rr": 2})
    assert invalid_preview.status_code == 422
    assert client.patch(proposal_url, json={"revision": card["revision"]}).status_code == 403
    updated = client.patch(proposal_url, headers=headers,
                           json={"revision": card["revision"], "cash_allocation": 1000,
                                 "max_risk_pct": 1, "reason": "test"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["proposal"]["quantity"] == preview["quantity"]
    edited_detail = client.get(proposal_url).json()
    assert len(edited_detail["revisions"]) == 1
    assert edited_detail["proposal"]["revision"] == card["revision"] + 1
    assert edited_detail["proposal"]["source_scan_id"] == scan_id
    assert edited_detail["proposal"]["source"]["asset_class"] == "crypto"
    assert client.patch(proposal_url, headers=headers,
                        json={"revision": card["revision"]}).status_code == 409
    moved = client.post(proposal_url + "/board-column", headers=headers, json={"column": "UNDER_REVIEW"})
    assert moved.status_code == 200, moved.text
    assert client.get(proposal_url).json()["proposal"]["board_column"] == "UNDER_REVIEW"
    assert client.post(proposal_url + "/status", json={"status": "UNDER_REVIEW"}).status_code == 403
    assert crypto.get(card["proposal_id"])["status"] == "DISCOVERED"
    started = client.post(proposal_url + "/status", headers=headers,
                          json={"status": "UNDER_REVIEW", "reason": "test"})
    assert started.status_code == 200, started.text
    assert started.json()["proposal"]["status"] == "UNDER_REVIEW"
    assert started.json()["proposal"]["board_column"] is None
    assert client.get(proposal_url).json()["events"]
    filtered = client.get("/api/ai-crypto-trade-desk/proposals?status=UNDER_REVIEW").json()
    assert [item["proposal_id"] for item in filtered["proposals"]] == [card["proposal_id"]]
    assert filtered["counts"]["UNDER_REVIEW"] == 1
    next_scan_id = snapshots.save(dict(scan_timestamp=datetime.now(timezone.utc).isoformat(),
                                      timeframe="1D", anchor_date="2026-12-20",
                                      anchor_message="", signals=[row]))
    second = client.post(f"/api/ai-crypto-trade-desk/crypto-scans/{next_scan_id}/import", headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["proposal_ids"] == [card["proposal_id"]]
    assert crypto.get(card["proposal_id"])["status"] == "UNDER_REVIEW"
    assert {item["source_scan_id"] for item in crypto.observations(card["proposal_id"])} == {scan_id, next_scan_id}
    assert len(crypto.list()) == 1
    rejected = client.post(proposal_url + "/reject", headers=headers, json={"reason": "test"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["proposal"]["status"] == "REJECTED"
    rejected_rows = client.get("/api/ai-crypto-trade-desk/proposals?status=REJECTED").json()
    assert rejected_rows["proposals"][0]["proposal_id"] == card["proposal_id"]
    assert rejected_rows["proposals"][0]["kanban_projection"] == "HISTORICAL_ARCHIVED"
    assert stock.list() == []


def test_crypto_hermes_review_publishes_to_crypto_desk(tmp_path, monkeypatch):
    crypto = AITradeDeskStore(tmp_path / "crypto.db")
    card = crypto.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG",
                              asset_class="crypto", source_scan_id="crypto-test",
                              entry=100000, stop=99000, target=102000, rr=2,
                              level=99000, level_type="support", setup_id="crypto-fixture", position_size=0.01,
                              scanner_status="READY", lifecycle_status="PENDING_ENTRY",
                              data_quality_complete=True), idempotency_key="crypto-test")
    def fake_hermes(rows):
        return [dict(id=row["id"], review_result="HUMAN_REVIEW_REQUIRED", rating=60,
                     ai_reasoning="Review the setup", strengths=["pattern"],
                     weaknesses=["freshness"], risk_observations=["verify"])
                for row in rows]
    monkeypatch.setattr(hermes_review, "ask_hermes", fake_hermes)
    reviewer = hermes_review.HermesReview(crypto_evidence=lambda symbol: {"current": False})
    reviewer.run(crypto, [card])
    assert reviewer.status()["published"] == 1, reviewer.status()
    reviewed = crypto.get(card["proposal_id"])
    assert reviewed["status"] == "DISCOVERED"
    assert reviewed["ai_review"]["review_result"] == "HUMAN_REVIEW_REQUIRED"
    assert reviewed["ai_review"]["review_block"] in {"CRYPTO_EVIDENCE_INCOMPLETE", "SOURCE_FRESHNESS_UNVERIFIED"}
    assert crypto.review_history(card["proposal_id"])[0]["proposal_id"] == card["proposal_id"]
    assert reviewer.start(crypto)["status"] == "EMPTY"


def test_crypto_card_hermes_reviews_new_observation_and_preserves_human_status(tmp_path, monkeypatch):
    import time
    desk = AITradeDeskStore(tmp_path / "crypto.db")
    candidate = dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
                     source_scan_id="scan-1", scan_timestamp=datetime.now(timezone.utc).isoformat(),
                     setup_id="setup", entry=100, stop=95, target=110, rr=2, level=99,
                     level_type="support", scanner_status="READY", lifecycle_status="PENDING_ENTRY",
                     data_quality_complete=True)
    card = desk.ingest(candidate, idempotency_key="first")
    monkeypatch.setattr(hermes_review, "ask_hermes", lambda rows: [dict(id=row["id"],
        review_result="AI_APPROVED", rating=60, ai_reasoning="Test review",
        strengths=["pattern"], weaknesses=["check"], risk_observations=["review"]) for row in rows])
    reviewer = hermes_review.HermesReview(crypto_evidence=lambda symbol: {"current": True})
    reviewer.run(desk, [card])
    desk.transition(card["proposal_id"], "READY", actor="human")
    newer = desk.ingest({**candidate, "source_scan_id": "scan-2", "lifecycle_status": "ENTRY_TRIGGERED"}, idempotency_key="second")
    assert newer["proposal_id"] == card["proposal_id"]
    assert desk.latest_reviewable_observation(card["proposal_id"])["source_scan_id"] == "scan-2"
    monkeypatch.setattr(server, "_CRYPTO_DESK_STORE", desk)
    monkeypatch.setattr(server, "_crypto_hermes_review", reviewer)
    client = TestClient(server.app)
    base = f"/api/ai-crypto-trade-desk/proposals/{card['proposal_id']}"
    assert client.get(base).json()["proposal"]["ready_check"]["reason_code"] == "SIGNAL_NOT_CURRENTLY_READY"
    assert client.get(base).json()["proposal"]["hermes_review_pending"] is True
    assert client.get('/api/ai-crypto-trade-desk/proposals').json()['proposals'][0]['hermes_review_pending'] is True
    rejected_order = client.post(base + "/place", headers={"X-AI-Trade-Desk-Role": "human"},
                                 json={"confirmed": True, "revision": card["revision"],
                                       "observation_id": desk.latest_reviewable_observation(card["proposal_id"])["observation_id"]})
    assert rejected_order.status_code == 409
    assert desk.crypto_order_attempt(card["proposal_id"]) is None
    desk.transition(card["proposal_id"], "UNDER_REVIEW", actor="human")
    rejected_ready = client.post(base + "/status", headers={"X-AI-Trade-Desk-Role": "human"}, json={"status": "READY"})
    assert rejected_ready.status_code == 409
    url = f"/api/ai-crypto-trade-desk/proposals/{card['proposal_id']}/hermes-review"
    assert client.post(url).status_code == 403
    response = client.post(url, headers={"X-AI-Trade-Desk-Role": "human"})
    assert response.status_code == 200, response.text
    deadline = time.monotonic() + 10
    while reviewer.status()["status"] == "RUNNING" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert reviewer.status()["status"] == "COMPLETED", str(reviewer.status()["errors"])
    assert desk.get(card["proposal_id"])["status"] == "UNDER_REVIEW"
    assert len(desk.review_history(card["proposal_id"])) == 2
    assert desk.get(card["proposal_id"])["ai_review"]["reviewed_source_scan_id"] == "scan-2"
    assert desk.get(card["proposal_id"])["ai_review"]["review_result"] == "HUMAN_REVIEW_REQUIRED"
    assert desk.get(card["proposal_id"])["ai_review"]["review_block"] == "SIGNAL_NOT_CURRENTLY_READY"
    assert client.post(url, headers={"X-AI-Trade-Desk-Role": "human"}).status_code == 409
    assert client.get('/api/ai-crypto-trade-desk/proposals').json()['proposals'][0]['hermes_review_pending'] is False
    assert client.get(base).json()["proposal"]["hermes_review_pending"] is False
    desk.ingest({**candidate, "source_scan_id": "scan-3"}, idempotency_key="third")
    assert client.get('/api/ai-crypto-trade-desk/proposals').json()['proposals'][0]['hermes_review_pending'] is True
    bulk = client.post('/api/ai-crypto-trade-desk/hermes-review', headers={"X-AI-Trade-Desk-Role": "human"})
    assert bulk.status_code == 200, bulk.text
    deadline = time.monotonic() + 10
    while reviewer.status()["status"] == "RUNNING" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert reviewer.status()["status"] == "COMPLETED", str(reviewer.status()["errors"])
    assert desk.get(card["proposal_id"])["status"] == "UNDER_REVIEW"
    assert desk.get(card["proposal_id"])["ai_review"]["reviewed_source_scan_id"] == "scan-3"
    assert len(desk.review_history(card["proposal_id"])) == 3


def test_crypto_full_scan_creates_persisted_review_checkpoint(tmp_path, monkeypatch):
    crypto = AITradeDeskStore(tmp_path / "crypto.db")
    snapshots = CryptoScreenerStore(tmp_path / "snapshots.db")
    manager = AITradeDeskScanManager(crypto.path, server._run_crypto_desk_pipeline)
    monkeypatch.setattr(server, "_CRYPTO_DESK_STORE", crypto)
    monkeypatch.setattr(server, "_CRYPTO_SCREENER_STORE", snapshots)
    monkeypatch.setattr(server, "_CRYPTO_DESK_SCAN_JOBS", manager)
    monkeypatch.setattr(manager.executor, "submit", lambda fn, arg: fn(arg))
    row = dict(ticker="BTC-USDT", side="LONG", strategy="PRB1", level_type="resistance",
               level_price=99000, entry_price=100000, planned_entry_price=100000,
               stop_price=99000, take_profit_price=102000, position_size_shares=0.01,
               risk_per_trade_pct=1, entry_day="2026-12-20", status="READY",
               lifecycle_status="PENDING_ENTRY", data_quality_complete=True, rr=2)
    def scan(*args, **kwargs):
        assert kwargs["scan_universe"] == "ALL_UNIVERSE"
        assert kwargs["side"] == "LONG"
        result = dict(scan_timestamp=datetime.now(timezone.utc).isoformat(), timeframe="1D",
                      anchor_date="2026-12-20", anchor_message="", signals=[row],
                      universe_size=1, ready_count=1)
        result["source_scan_id"] = snapshots.save(result)
        return result
    monkeypatch.setattr(server, "api_market_screener", scan)
    client = TestClient(server.app)
    headers = {"X-AI-Trade-Desk-Role": "human"}
    assert client.get("/api/ai-crypto-trade-desk/scans").json()["runs"] == []
    assert client.post("/api/ai-crypto-trade-desk/scans/full-ai",
                       json={"universe": "ALL_UNIVERSE"}).status_code == 403
    assert client.post("/api/ai-crypto-trade-desk/scans/missing/cancel").status_code == 403
    assert client.post("/api/ai-crypto-trade-desk/scans/missing/cancel",
                       headers=headers).status_code == 404
    assert client.post("/api/ai-crypto-trade-desk/scans/unknown",
                       headers=headers, json={}).status_code == 404
    assert client.post("/api/ai-crypto-trade-desk/scans/full-market",
                       headers=headers, json={"universe": "INVALID"}).status_code == 400
    job = client.post("/api/ai-crypto-trade-desk/scans/full-ai", headers=headers,
                      json={"universe": "ALL_UNIVERSE"}).json()
    assert job["status"] == "REVIEW_PENDING", job
    assert job["parameters"]["universe"] == "ALL_UNIVERSE"
    assert len(job["result"]["proposal_ids"]) == 1
    assert job["result"]["orders_submitted"] == 0
    payload = client.get(f"/api/ai-crypto-trade-desk/scans/{job['scan_id']}/review-payload",
                         headers=headers).json()
    assert payload["reviewable_count"] == 1, payload
    assert payload["candidates"][0]["reviewed_observation_id"]
    identity = payload["candidates"][0]
    review = {key: identity.get(key) for key in (
        "proposal_id", "source_scan_id", "gpt_review_job_id", "parent_market_scan_id",
        "opportunity_id", "proposal_origin_source_scan_id", "reviewed_observation_id",
        "reviewed_source_candidate_id", "symbol", "strategy", "direction", "lifecycle_status",
    )}
    review.update(review_result="HUMAN_REVIEW_REQUIRED", rating=60, ai_reasoning="Test",
                  strengths=["pattern"], weaknesses=["freshness"], risk_observations=["verify"],
                  model_provider="fixture")
    monkeypatch.setenv("AI_TRADE_DESK_AI_TOKEN", "test-token")
    ai_headers = {"X-AI-Trade-Desk-Role": "ai", "X-AI-Trade-Desk-Token": "test-token"}
    url = f"/api/ai-crypto-trade-desk/scans/{job['scan_id']}/review-import"
    assert client.post(url, json={"reviews": [review]}).status_code == 403
    assert crypto.get(review["proposal_id"])["ai_review_status"] != "COMPLETED"
    rejected = client.post(url, headers=ai_headers, json={"reviews": [{**review, "symbol": "ETH-USDT"}]})
    assert rejected.status_code == 422
    wrong_observation = client.post(url, headers=ai_headers,
                                    json={"reviews": [{**review, "reviewed_observation_id": "wrong"}]})
    assert wrong_observation.status_code == 422
    assert crypto.get(review["proposal_id"])["ai_review_status"] != "COMPLETED"
    published = client.post(url, headers=ai_headers, json={"reviews": [review]})
    assert published.status_code == 200, published.text
    assert published.json()["aggregate"]["status"] == "COMPLETED", published.json()
    assert crypto.get(review["proposal_id"])["ai_review_status"] == "COMPLETED"
    assert crypto.get(review["proposal_id"])["status"] == "DISCOVERED"
    detail = client.get(f"/api/ai-crypto-trade-desk/proposals/{review['proposal_id']}").json()
    assert len(detail["review_history"]) == 1
    assert detail["proposal"]["ai_review"]["review_result"] == "HUMAN_REVIEW_REQUIRED"
    assert detail["proposal"]["ai_review"]["reviewed_source_scan_id"] == job["result"]["source_scan_id"]
    saved_job = client.get(f"/api/ai-crypto-trade-desk/scans/{job['scan_id']}").json()
    assert saved_job["status"] == "COMPLETED"
    assert saved_job["result"]["published_count"] == 1
    history = client.get("/api/ai-crypto-trade-desk/scans").json()["runs"]
    assert len(history) == 1
    assert history[0]["scan_id"] == job["scan_id"]
    assert history[0]["status"] == "COMPLETED"
    reconciled = client.post(f"/api/ai-crypto-trade-desk/scans/{job['scan_id']}/review-reconcile",
                             headers=headers)
    assert reconciled.status_code == 200, reconciled.text
    assert reconciled.json()["status"] == "COMPLETED"
    assert reconciled.json()["result"]["published_count"] == 1
    assert reconciled.json()["parameters"]["universe"] == "ALL_UNIVERSE"
    repeated = client.post(url, headers=ai_headers, json={"reviews": [review]})
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["aggregate"]["status"] == "COMPLETED"
    events = crypto.events(review["proposal_id"])
    assert sum(event["event_type"] == "AI_REVIEW_PUBLISHED" for event in events) == 1
    assert len(client.get(f"/api/ai-crypto-trade-desk/proposals/{review['proposal_id']}").json()["review_history"]) == 1
