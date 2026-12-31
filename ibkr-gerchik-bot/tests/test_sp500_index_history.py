"""Tests for the real S&P 500 index cache and history shaping."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from src.data.index_history import (
    SP500_INDEX_CON_ID,
    build_sp500_index_history,
    load_sp500_index_cache,
    refresh_sp500_index_cache,
)
from src.data.stock_sectors import build_daily_breadth, select_ticker_index_window

ET = ZoneInfo("America/New_York")


class FakeBroker:
    """Minimal stand-in for IBKRClient exposing .ib.qualify/reqHistoricalData."""

    def __init__(self, bars, con_id=SP500_INDEX_CON_ID):
        self.calls = 0
        self.con_id = con_id
        self._bars = bars

    def _ib(self):
        return self

    @property
    def ib(self):
        return self._ib()

    def qualifyContracts(self, contract):  # noqa: N802 - ib_insync API name
        return [SimpleNamespace(conId=self.con_id, exchange="CBOE")]

    def reqHistoricalData(self, contract, **kwargs):  # noqa: N802 - ib_insync API name
        self.calls += 1
        return [SimpleNamespace(date=row["date"], close=row["close"]) for row in self._bars]


FAKE_BARS = [
    {"date": "20251231", "close": 100.0},
    {"date": "20260102", "close": 102.0},
    {"date": "20260630", "close": 110.0},
    {"date": "20261223", "close": 107.9},
]


def test_build_daily_breadth_counts_and_gap_rule():
    snapshot = {
        "AAA": [
            {"date": "2026-01-02", "close": 10.0},
            {"date": "2026-01-05", "close": 11.0},  # up
            {"date": "2026-01-06", "close": 11.0},  # unchanged
        ],
        "BBB": [
            {"date": "2026-01-02", "close": 20.0},
            {"date": "2026-01-05", "close": 19.0},  # down
        ],
        "CCC": [
            {"date": "2026-01-02", "close": 5.0},
            # gap: missing 2026-01-05, so 2026-01-06 is NOT a consecutive return
            {"date": "2026-01-06", "close": 6.0},
        ],
        "DDD": [
            {"date": "2026-01-05", "close": 7.0},
            {"date": "2026-01-06", "close": 8.0},  # up, consecutive
        ],
    }
    breadth = build_daily_breadth(snapshot)
    # Returns are attributed to the later date: 01-05 = AAA up + BBB down.
    assert breadth["2026-01-05"] == {"advancers": 1, "decliners": 1, "unchanged": 0, "coverage": 2}
    # 2026-01-06: AAA unchanged + DDD up count; CCC's post-gap jump is excluded.
    assert breadth["2026-01-06"] == {"advancers": 1, "decliners": 0, "unchanged": 1, "coverage": 2}
    # The first date has no prior close anywhere, so it never contributes.
    assert "2026-01-02" not in breadth


def test_build_sp500_index_history_shape_and_changes():
    cache = {"bars": [
        {"date": "2025-12-31", "close": 100.0},
        {"date": "2026-01-02", "close": 102.0},
        {"date": "2026-12-23", "close": 107.9},
    ]}
    breadth = {"2026-01-02": {"advancers": 300, "decliners": 200, "unchanged": 5, "coverage": 505}}
    history = build_sp500_index_history(cache, breadth_by_date=breadth, total_tickers=561)
    points = history["points"]
    assert [point["index_value"] for point in points] == [100.0, 102.0, 107.9]
    assert points[0]["day_change_pct"] is None
    assert points[1]["day_change_pct"] == pytest.approx(2.0)
    assert points[1]["advancers"] == 300 and points[1]["decliners"] == 200
    assert points[2]["advancers"] == 0  # no breadth for that date -> zeros, not errors
    assert history["as_of"] == "2026-12-23"
    assert history["coverage"] == {"available_tickers": 0, "total_tickers": 561}
    assert "conId 416904" in history["basis"]


def test_build_sp500_index_history_ytd_window_matches_real_index_math():
    cache = {"bars": FAKE_BARS}
    history = build_sp500_index_history(cache, total_tickers=561)
    result = select_ticker_index_window(history, "YTD")
    # YTD starts at the last point on/before 2026-01-01 -> the 2025-12-31 close.
    assert result["summary"]["start_value"] == 100.0
    assert result["summary"]["end_value"] == 107.9
    assert result["summary"]["change_pct"] == pytest.approx(7.9)


def test_load_sp500_index_cache_missing_and_corrupt(tmp_path):
    missing = tmp_path / "nope.json"
    assert load_sp500_index_cache(missing) is None
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert load_sp500_index_cache(corrupt) is None
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"bars": []}), encoding="utf-8")
    assert load_sp500_index_cache(empty) is None


def test_load_sp500_index_cache_normalizes_and_self_heals_last_bar(tmp_path):
    path = tmp_path / "sp500.json"
    path.write_text(json.dumps({
        "fetched_at": "2026-12-23T22:00:00+00:00",
        "last_bar": "1999-01-01",  # stale metadata; bars tell the truth
        "bars": [
            {"date": "20261223", "close": 107.9},
            {"date": "2025-12-31", "close": 100.0},
            {"date": "bad-row", "close": 5.0},
            {"date": "2026-01-02", "close": -1.0},  # non-positive close dropped
        ],
    }), encoding="utf-8")
    cache = load_sp500_index_cache(path)
    assert cache is not None
    # "bad-row" is unparseable and the -1.0 close is non-positive; both drop.
    assert [row["date"] for row in cache["bars"]] == ["2025-12-31", "2026-12-23"]
    assert cache["last_bar"] == "2026-12-23"


def test_refresh_sp500_index_cache_writes_then_reuses(tmp_path):
    path = tmp_path / "sp500.json"
    broker = FakeBroker(FAKE_BARS)
    now_et = datetime(2026, 12, 23, 22, 0, tzinfo=ET)

    result = refresh_sp500_index_cache(broker, path=path, now_provider=lambda: now_et)
    assert result["status"] == "refreshed"
    assert broker.calls == 1
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["source"] == "ibkr_spx"
    assert written["con_id"] == SP500_INDEX_CON_ID
    assert written["last_bar"] == "2026-12-23"

    # Same ET day + fresh fetched_at -> no second IBKR round trip.
    result = refresh_sp500_index_cache(broker, path=path, now_provider=lambda: now_et)
    assert result["status"] == "fresh"
    assert broker.calls == 1

    # Force overrides the freshness check.
    result = refresh_sp500_index_cache(broker, path=path, force=True, now_provider=lambda: now_et)
    assert result["status"] == "refreshed"
    assert broker.calls == 2

    # Next trading day: today's bar missing -> refetch even without force.
    next_day = datetime(2026, 12, 24, 9, 35, tzinfo=ET)
    result = refresh_sp500_index_cache(broker, path=path, now_provider=lambda: next_day)
    assert result["status"] == "refreshed"
    assert broker.calls == 3


def test_refresh_sp500_index_cache_rejects_wrong_con_id(tmp_path):
    path = tmp_path / "sp500.json"
    broker = FakeBroker(FAKE_BARS, con_id=1)
    with pytest.raises(RuntimeError, match="Unexpected SPX conId"):
        refresh_sp500_index_cache(broker, path=path, now_provider=lambda: datetime(2026, 12, 23, 22, 0, tzinfo=ET))
    assert not path.exists()


def test_refresh_sp500_index_cache_surfaces_empty_history(tmp_path):
    path = tmp_path / "sp500.json"
    broker = FakeBroker([])
    with pytest.raises(RuntimeError, match="no SPX daily bars"):
        refresh_sp500_index_cache(broker, path=path, now_provider=lambda: datetime(2026, 12, 23, 22, 0, tzinfo=ET))


def test_index_history_route_serves_real_index_from_cache(monkeypatch):
    from fastapi.testclient import TestClient
    from dashboard_react import server

    fake_cache = {
        "source": "ibkr_spx",
        "contract": {"symbol": "SPX", "secType": "IND", "exchange": "CBOE", "currency": "USD"},
        "con_id": SP500_INDEX_CON_ID,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "last_bar": "2026-12-23",
        "bars": [
            {"date": "2025-12-31", "close": 5872.14},
            {"date": "2026-01-02", "close": 5900.00},
            {"date": "2026-12-23", "close": 7378.44},
        ],
    }
    snapshot = {
        "AAA": [
            {"date": "2025-12-31", "close": 10.0},
            {"date": "2026-01-02", "close": 11.0},
            {"date": "2026-12-23", "close": 12.0},
        ],
    }
    monkeypatch.setattr(server, "_heatmap_symbols", lambda: ["AAA"])
    monkeypatch.setattr(server, "_load_heatmap_daily_snapshot", lambda symbols: snapshot)
    monkeypatch.setattr(server, "load_sp500_index_cache", lambda path=None: fake_cache)

    response = TestClient(server.app).get(
        "/api/market-heatmap/index-history", params={"window": "YTD", "mode": "index"}
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "index"
    assert payload["source"]["kind"] == "ibkr_spx"
    assert payload["source"]["con_id"] == SP500_INDEX_CON_ID
    assert payload["source"]["stale"] is False
    # YTD starts at the last point on/before 2026-01-01 -> the 2025-12-31 close.
    assert payload["summary"]["start_value"] == 5872.14
    assert payload["summary"]["end_value"] == 7378.44
    assert payload["summary"]["change_pct"] == pytest.approx((7378.44 / 5872.14 - 1) * 100, rel=1e-6)
    # Breadth from the local universe is attached to the index dates.
    last_point = payload["points"][-1]
    assert last_point["date"] == "2026-12-23"
    assert last_point["index_value"] == 7378.44
    assert "conId 416904" in payload["basis"]


def test_index_history_route_returns_503_without_cache(monkeypatch):
    from fastapi.testclient import TestClient
    from dashboard_react import server

    monkeypatch.setattr(server, "_heatmap_symbols", lambda: ["AAA"])
    monkeypatch.setattr(server, "_load_heatmap_daily_snapshot", lambda symbols: {})
    monkeypatch.setattr(server, "load_sp500_index_cache", lambda path=None: None)

    response = TestClient(server.app).get(
        "/api/market-heatmap/index-history", params={"window": "YTD", "mode": "index"}
    )
    assert response.status_code == 503
    assert "refresh_sp500_index" in response.json()["detail"]