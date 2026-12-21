"""Run the configured Hermes model on a synthetic crypto observation in an isolated DB."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from src.decision.ai_trade_desk import AITradeDeskStore
from src.decision.hermes_review import HermesReview

store = AITradeDeskStore(Path(tempfile.mkdtemp(prefix="crypto-hermes-smoke-")) / "desk.db")
card = store.ingest(dict(symbol="BTC-USDT", strategy="LP1", side="LONG", asset_class="crypto",
                         source_scan_id="synthetic-smoke", scan_timestamp=datetime.now(timezone.utc).isoformat(),
                         setup_id="fixture", entry=100, stop=95, target=110, rr=2,
                         level=99, level_type="support", scanner_status="READY",
                         lifecycle_status="PENDING_ENTRY", data_quality_complete=True), idempotency_key="fixture")
reviewer = HermesReview(crypto_evidence=lambda symbol: {"current": False, "source": "SYNTHETIC TEST"})
reviewer.run(store, [card])
print(reviewer.status(), flush=True)
print({"review_status": store.get(card["proposal_id"])["ai_review_status"],
       "review_result": store.get(card["proposal_id"]).get("ai_review", {}).get("review_result")}, flush=True)
