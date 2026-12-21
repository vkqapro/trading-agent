import pytest
from fastapi.testclient import TestClient

from dashboard_react import server
from src.crypto.okx_client import OKXClient


def test_okx_client_is_blocked_before_network(monkeypatch):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("OKX network request must not run")
    monkeypatch.setattr("src.crypto.okx_client.requests.request", unexpected_request)
    with pytest.raises(RuntimeError, match="IBKR-only"):
        OKXClient()._request("GET", "/api/v5/public/instruments")


def test_okx_routes_and_order_placement_fail_closed_while_ibkr_desk_is_available():
    client = TestClient(server.app)
    for method, path in [("get", "/api/crypto/market-screener"),
                         ("post", "/api/crypto/order/place"),
                         ("post", "/api/webhook/tradingview/crypto")]:
        response = getattr(client, method)(path)
        assert response.status_code == 503
        assert "IBKR-only" in response.json()["detail"]
    response = client.post("/api/ai-crypto-trade-desk/proposals/test/place", json={}, headers={"X-AI-Trade-Desk-Role": "human"})
    assert response.status_code == 503
    assert "IBKR-only" in response.json()["detail"]
    assert client.get("/api/ai-crypto-trade-desk/proposals").status_code == 200
    assert client.post("/api/ai-crypto-trade-desk/scans/full-market").status_code == 422
    assert client.get("/").status_code == 200
