from fastapi.testclient import TestClient
from pathlib import Path
import tempfile
from dashboard_react import server
from src.crypto_radar.screener_store import CryptoScreenerStore

server._IBKR_CRYPTO_SCREENER_STORE = CryptoScreenerStore(Path(tempfile.mkdtemp(prefix="ibkr-crypto-scan-")) / "scans.db")

client = TestClient(server.app)
response = client.post("/api/ibkr-crypto/market-screener", headers={"X-AI-Trade-Desk-Role": "human"})
data = response.json()
print("http", response.status_code, "source", data.get("market_data_source"),
      "universe", data.get("universe_size"), "ready", data.get("ready_count"),
      "errors", len(data.get("data_errors") or {}), "orders", data.get("orders_submitted"),
      "detail", data.get("detail"), flush=True)
