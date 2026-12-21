"""Isolated UI fixture; no market, model, or broker calls are made."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile

import uvicorn
from fastapi import APIRouter
from dashboard_react import server
from src.crypto_radar.screener_store import CryptoScreenerStore
from src.decision.ai_trade_desk import AITradeDeskStore
from src.decision.hermes_review import HermesReview
from src.decision import hermes_review

root = Path(tempfile.mkdtemp(prefix="crypto-desk-ui-"))
server._CRYPTO_DESK_STORE = AITradeDeskStore(root / "desk.db")
server._CRYPTO_SCREENER_STORE = CryptoScreenerStore(root / "scanner.db")
server._crypto_hermes_review = HermesReview(crypto_evidence=lambda symbol: {"current": True})

def fake_model(rows):
    return [dict(id=row["id"], review_result="HUMAN_REVIEW_REQUIRED", rating=65,
                 ai_reasoning="Fixture review: inspect the setup.", strengths=["pattern"],
                 weaknesses=["test data"], risk_observations=["manual review required"]) for row in rows]
hermes_review.ask_hermes = fake_model

class FakeOKX:
    def order_details(self, *, inst_id, client_order_id):
        return {"data": [{"instId": inst_id, "clOrdId": client_order_id,
                          "ordId": "fixture-order", "state": "live"}]}
server.OKXClient = FakeOKX
fixture = server._CRYPTO_DESK_STORE.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
    source_scan_id="synthetic", scan_timestamp=datetime.now(timezone.utc).isoformat(), setup_id="reconcile",
    entry=100, stop=95, target=110, rr=2, level=99, level_type="support", scanner_status="READY",
    lifecycle_status="PENDING_ENTRY", data_quality_complete=True), idempotency_key="reconcile-fixture")
fixture = server._CRYPTO_DESK_STORE.transition(fixture["proposal_id"], "READY", actor="human")
server._CRYPTO_DESK_STORE.claim_crypto_order(fixture["proposal_id"], fixture["revision"], "READY", client_order_id="cdfixture")
server._CRYPTO_DESK_STORE.finish_crypto_order(fixture["proposal_id"], {"ok": False, "client_order_id": "cdfixture", "message": "Fixture timeout"})

def fake_scan(*args, **kwargs):
    now = datetime.now(timezone.utc)
    row = dict(ticker="BTC-USDT", side="LONG", strategy="PRB1", level_type="resistance",
               level_price=99000, entry_price=100000, planned_entry_price=100000,
               stop_price=99000, take_profit_price=102000, position_size_shares=0.01,
               risk_per_trade_pct=1, entry_day=now.date().isoformat(), status="READY",
               lifecycle_status="PENDING_ENTRY", data_quality_complete=True, rr=2)
    result = dict(asset_class="crypto", scan_timestamp=now.isoformat(), timeframe="1D",
                  anchor_date=now.date().isoformat(), latest_available_date=now.date().isoformat(),
                  anchor_message="", signals=[row], rejected=[], near_misses=[], reason_counts={},
                  reason_log=[], universe_size=1, signals_found=1, ready_count=1,
                  universe_source="ALL_UNIVERSE", params={})
    result["source_scan_id"] = server._CRYPTO_SCREENER_STORE.save(result, universe_source="ALL_UNIVERSE")
    return result

server.api_market_screener = fake_scan
router = APIRouter()
def fixture_scan_route():
    return fake_scan()
router.add_api_route("/api/crypto/market-screener", fixture_scan_route, methods=["POST", "GET"])
server.app.router.routes[0:0] = router.routes
if __name__ == "__main__":
    uvicorn.run(server.app, host="127.0.0.1", port=18550, log_level="warning")
