import pandas as pd
import pytest

from src.crypto_radar.ibkr_feed import discover_contracts, instrument_key, load_bars, scan_with_ibkr


class ReadOnlyBroker:
    def __init__(self):
        self.calls = []

    def discover_crypto_contracts(self):
        return [dict(symbol="BTC", currency="USD", secType="CRYPTO", provider="PAXOS", conId=101),
                dict(symbol="BTC", currency="USD", secType="CRYPTO", provider="OTHER", conId=202)]

    def get_crypto_historical_bars(self, contract, timeframe):
        self.calls.append((contract, timeframe))
        return pd.DataFrame([dict(date="2026-12-20", open=10, high=12, low=9, close=11, volume=3)])


def test_discovery_keeps_ibkr_provider_and_contract_distinct():
    broker = ReadOnlyBroker()
    contracts = discover_contracts(broker)
    assert set(contracts) == {"BTC-USD@PAXOS:101", "BTC-USD@OTHER:202"}
    frame = load_bars(broker, contracts["BTC-USD@PAXOS:101"], "1D")
    assert frame.iloc[0]["close"] == 11
    assert broker.calls[0][0]["conId"] == 101


def test_feed_rejects_incomplete_or_non_ibkr_contracts_and_bars():
    with pytest.raises(ValueError, match="identity"):
        instrument_key(dict(symbol="BTC", currency="USDT", secType="SPOT", provider="OKX", conId=0))
    broker = ReadOnlyBroker()
    broker.get_crypto_historical_bars = lambda contract, timeframe: pd.DataFrame([{"close": 1}])
    contract = discover_contracts(broker)["BTC-USD@PAXOS:101"]
    with pytest.raises(ValueError, match="OHLCV"):
        load_bars(broker, contract, "1D")


@pytest.mark.parametrize("timeframe,duration,bar_size", [("5m", "5 D", "5 mins"), ("1D", "5 Y", "1 day")])
def test_ibkr_crypto_historical_request(monkeypatch, timeframe, duration, bar_size):
    from types import SimpleNamespace
    from src.brokers import ibkr
    calls = []
    broker = ibkr.IBKRClient.__new__(ibkr.IBKRClient)
    broker.ensure_connection = lambda: None
    broker._crypto_historical_blocked_providers = set()
    broker.ib = SimpleNamespace(reqHistoricalData=lambda contract, **kwargs: calls.append(kwargs) or [])
    monkeypatch.setattr(ibkr, "Crypto", lambda *args: SimpleNamespace(conId=0))
    monkeypatch.setattr(ibkr, "util", SimpleNamespace(df=lambda value: value))
    broker.get_crypto_historical_bars(dict(symbol="BTC", currency="USD", secType="CRYPTO", provider="PAXOS", conId=101), timeframe)
    assert calls[0]["durationStr"] == duration
    assert calls[0]["barSizeSetting"] == bar_size
    assert calls[0]["whatToShow"] == "AGGTRADES"
    assert calls[0]["useRTH"] is False


def test_screener_receives_ibkr_bars_and_preserves_contract_provenance(monkeypatch):
    from dashboard_react import market_screener
    broker = ReadOnlyBroker()
    def fake_screener(*, symbols, bars_loader, watchlist, params):
        assert symbols == ["BTC-USD@OTHER:202", "BTC-USD@PAXOS:101"]
        assert bars_loader(symbols[1], "1D").iloc[0]["close"] == 11
        return {"signals": [{"ticker": symbols[1], "status": "READY"}], "rejected": [], "near_misses": []}
    monkeypatch.setattr(market_screener, "run_market_screener", fake_screener)
    result = scan_with_ibkr(broker, market_screener.ScreenerParams(asset_class="crypto", timeframe="1D"))
    assert result["market_data_source"] == "IBKR"
    assert result["signals"][0]["ibkr_contract"]["conId"] == 101
    assert result["ready_count"] == 1
    assert result["orders_submitted"] == 0


def test_ibkr_scan_endpoint_uses_readonly_session_and_never_places_orders(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from dashboard_react import server
    from src.crypto_radar import ibkr_feed
    from src.crypto_radar.screener_store import CryptoScreenerStore
    calls = []
    class Broker:
        def __init__(self):
            self.config = SimpleNamespace(host="127.0.0.1", port=7497, market_data_timeout_seconds=8)
            self.ib = SimpleNamespace(connect=lambda **kwargs: calls.append(kwargs))
        def _attach_error_handler(self):
            pass
        def disconnect(self):
            calls.append("disconnected")
    monkeypatch.setattr(server, "IBKRClient", Broker)
    monkeypatch.setattr(server, "_IBKR_CRYPTO_SCREENER_STORE", CryptoScreenerStore(tmp_path / "ibkr.db"))
    monkeypatch.setattr(ibkr_feed, "scan_with_ibkr", lambda broker, params: {
        "market_data_source": "IBKR", "orders_submitted": 0, "signals": []})
    client = TestClient(server.app)
    path = "/api/ibkr-crypto/market-screener"
    assert client.post(path).status_code == 403
    response = client.post(path, headers={"X-AI-Trade-Desk-Role": "human"})
    assert response.status_code == 200, response.text
    assert response.json()["read_only"] is True
    assert response.json()["source_scan_id"].startswith("crypto-screener:")
    assert calls[0]["readonly"] is True
    assert calls[-1] == "disconnected"
    assert client.post(path + "?timeframe=5M", headers={"X-AI-Trade-Desk-Role": "human"}).status_code == 400
