from __future__ import annotations

import json

import pandas as pd

from src.data import market_caps


def test_save_load_round_trip_uppercases_and_keeps_metadata(tmp_path):
    path = tmp_path / "caps.json"
    market_caps.save_market_caps({"AAPL": 3.5e12, "nvda": 4.0e12}, "test reference", "2026-12-24", path)
    loaded = market_caps.load_market_caps(path)
    assert loaded["by_symbol"] == {"AAPL": 3.5e12, "NVDA": 4.0e12}
    assert loaded["source"] == "test reference"
    assert loaded["as_of"] == "2026-12-24"
    assert loaded["updated_at"]


def test_missing_or_corrupt_cache_is_empty(tmp_path):
    missing = market_caps.load_market_caps(tmp_path / "nope.json")
    assert missing["by_symbol"] == {} and missing["source"] == ""
    corrupt = tmp_path / "caps.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert market_caps.load_market_caps(corrupt)["by_symbol"] == {}


def test_loader_drops_invalid_cap_values(tmp_path):
    path = tmp_path / "caps.json"
    path.write_text(json.dumps({"symbols": {
        "A": {"market_cap": "1e12"},
        "B": {"market_cap": "-5"},
        "C": {"market_cap": None},
        "D": {"market_cap": 0},
        "E": "not-a-dict",
    }}), encoding="utf-8")
    assert market_caps.load_market_caps(path)["by_symbol"] == {"A": 1e12}


def test_save_leaves_no_temp_file(tmp_path):
    path = tmp_path / "caps.json"
    market_caps.save_market_caps({"A": 1.0}, "s", "2026-12-24", path)
    assert not list(tmp_path.glob("*.tmp"))


def _patch_heatmap_bars(monkeypatch, tmp_path):
    from dashboard_react import server
    from src import symbol_universe

    bar_file = tmp_path / "AAPL__daily.csv"
    bar_file.write_text("fixture", encoding="utf-8")
    daily = pd.DataFrame([
        {"date": "2026-12-15", "open": 100, "high": 100, "low": 100, "close": 100, "volume": 1},
        {"date": "2026-12-22", "open": 110, "high": 110, "low": 110, "close": 110, "volume": 1},
    ])
    monkeypatch.setattr(server.da, "bar_path", lambda symbol, timeframe: bar_file)
    monkeypatch.setattr(server.da, "get_bars", lambda symbol, timeframe: daily.copy())
    monkeypatch.setattr(server.da, "load_watchlist", lambda: {})
    monkeypatch.setattr(symbol_universe, "load_stock_symbols", lambda: ["AAPL"])
    return server


def test_heatmap_route_exposes_market_cap_cache(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    server = _patch_heatmap_bars(monkeypatch, tmp_path)
    monkeypatch.setattr(
        server, "load_market_caps",
        lambda: {"by_symbol": {"AAPL": 3.5e12}, "source": "test reference", "as_of": "2026-12-24", "updated_at": "x"},
    )
    payload = TestClient(server.app).get("/api/market-heatmap", params={"period": "1D"}).json()
    caps = payload["market_caps"]
    assert caps == {"available": 1, "coverage": 1, "total": 1, "source": "test reference", "as_of": "2026-12-24", "updated_at": "x"}
    all_groups = [*payload["sectors"], payload.get("unclassified") or {"stocks": []}]
    aapl = next(stock for group in all_groups for stock in group["stocks"] if stock["symbol"] == "AAPL")
    assert aapl["market_cap"] == 3.5e12


def test_heatmap_route_without_cap_cache_reports_zero_coverage(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    server = _patch_heatmap_bars(monkeypatch, tmp_path)
    monkeypatch.setattr(
        server, "load_market_caps",
        lambda: {"by_symbol": {}, "source": "", "as_of": "", "updated_at": ""},
    )
    payload = TestClient(server.app).get("/api/market-heatmap", params={"period": "1D"}).json()
    assert payload["market_caps"]["coverage"] == 0
    assert payload["market_caps"]["total"] == 1
    all_groups = [*payload["sectors"], payload.get("unclassified") or {"stocks": []}]
    aapl = next(stock for group in all_groups for stock in group["stocks"] if stock["symbol"] == "AAPL")
    assert aapl["market_cap"] is None