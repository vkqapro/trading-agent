from pathlib import Path

import pandas as pd

from src.data.stock_sectors import (
    GICS_SECTORS,
    build_market_heatmap,
    calculate_daily_period_change,
)


def test_heatmap_groups_classified_stocks_and_keeps_unknown_visible():
    result = build_market_heatmap([
        {"symbol": "aapl", "change_pct": 1.5, "last_bar": "2026-12-22"},
        {"symbol": "MSFT", "change_pct": -0.5, "last_bar": "2026-12-22"},
        {"symbol": "UNKN", "change_pct": 2.0, "last_bar": "2026-12-22"},
        {"symbol": "NVDA", "change_pct": None, "last_bar": None},
    ])

    tech = next(row for row in result["sectors"] if row["sector"] == "Information Technology")
    assert [row["symbol"] for row in tech["stocks"]] == ["AAPL", "MSFT", "NVDA"]
    assert tech["change_pct"] == 0.5
    assert tech["gainers"] == 1
    assert tech["losers"] == 1
    assert result["unclassified"]["stocks"][0]["symbol"] == "UNKN"
    assert result["summary"] == {
        "symbols": 4,
        "classified": 3,
        "unclassified": 1,
        "gainers": 2,
        "losers": 1,
        "unchanged": 0,
    }
    assert result["as_of"] == "2026-12-22"
    assert "Equal-weight" in result["basis"]


def test_heatmap_handles_empty_rows_and_invalid_changes():
    result = build_market_heatmap([
        {"symbol": "KO", "change_pct": "not-a-number"},
        {"symbol": "", "change_pct": 3},
    ])
    assert result["summary"]["symbols"] == 1
    assert result["summary"]["gainers"] == 0
    assert result["summary"]["losers"] == 0
    assert result["sectors"][0]["change_pct"] is None
    assert result["as_of"] is None


def test_heatmap_period_route_uses_daily_bars_instead_of_watchlist(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from dashboard_react import server
    from src import symbol_universe

    bar_file = tmp_path / "AAPL__daily.csv"
    bar_file.write_text("fixture", encoding="utf-8")
    daily = pd.DataFrame([
        {"date": "2026-12-15", "open": 100, "high": 100, "low": 100, "close": 100, "volume": 1},
        {"date": "2026-12-16", "open": 105, "high": 105, "low": 105, "close": 105, "volume": 1},
        {"date": "2026-12-22", "open": 110, "high": 110, "low": 110, "close": 110, "volume": 1},
    ])
    calls = []

    def fake_get_bars(symbol, timeframe):
        calls.append((symbol, timeframe))
        return daily.copy()

    def fail_watchlist():
        raise AssertionError("heatmap must not call the slow watchlist endpoint")

    monkeypatch.setattr(server, "api_watchlist", fail_watchlist)
    monkeypatch.setattr(server.da, "load_watchlist", lambda: {})
    monkeypatch.setattr(server.da, "bar_path", lambda symbol, timeframe: bar_file)
    monkeypatch.setattr(server.da, "get_bars", fake_get_bars)
    monkeypatch.setattr(symbol_universe, "load_stock_symbols", lambda: ["AAPL"])

    client = TestClient(server.app)
    response = client.get("/api/market-heatmap", params={"period": "7D"})

    assert response.status_code == 200
    result = response.json()
    technology = next(row for row in result["sectors"] if row["sector"] == "Information Technology")
    stock = technology["stocks"][0]
    assert calls == [("AAPL", "daily")]
    assert result["period"] == "7D"
    assert result["coverage"] == {"available": 1, "total": 1}
    assert abs(stock["change_pct"] - 10.0) < 1e-8
    assert stock["reference_bar"] == "2026-12-15"
    assert stock["last_bar"] == "2026-12-22"

    custom = client.get("/api/market-heatmap", params={
        "period": "CUSTOM", "start_date": "2026-12-16", "end_date": "2026-12-22"
    }).json()
    custom_stock = next(
        row for sector in custom["sectors"] for row in sector["stocks"] if row["symbol"] == "AAPL"
    )
    assert custom["custom_range"] == {"start": "2026-12-16", "end": "2026-12-22"}
    assert custom_stock["reference_bar"] == "2026-12-16"
    assert custom_stock["last_bar"] == "2026-12-22"
    assert abs(custom_stock["change_pct"] - ((110 / 105 - 1) * 100)) < 1e-8


def test_heatmap_daily_snapshot_reuses_unchanged_bars_and_invalidates_on_file_change(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from dashboard_react import server
    from src import symbol_universe

    path = tmp_path / "AAPL__daily.csv"
    path.write_text("v1", encoding="utf-8")
    bars = [
        {"date": "2026-12-15", "open": 100, "high": 100, "low": 100, "close": 100, "volume": 1},
        {"date": "2026-12-22", "open": 110, "high": 110, "low": 110, "close": 110, "volume": 1},
    ]
    calls = []

    def fake_get_bars(symbol, timeframe):
        calls.append((symbol, timeframe))
        return pd.DataFrame(bars).copy()

    monkeypatch.setattr(server, "api_watchlist", lambda: (_ for _ in ()).throw(AssertionError("slow path")))
    monkeypatch.setattr(server.da, "load_watchlist", lambda: {})
    monkeypatch.setattr(server.da, "bar_path", lambda symbol, timeframe: path)
    monkeypatch.setattr(server.da, "get_bars", fake_get_bars)
    monkeypatch.setattr(symbol_universe, "load_stock_symbols", lambda: ["AAPL"])
    client = TestClient(server.app)

    first = client.get("/api/market-heatmap", params={"period": "7D"}).json()
    second = client.get("/api/market-heatmap", params={"period": "7D"}).json()
    assert first["sectors"][7]["stocks"][0]["change_pct"] == second["sectors"][7]["stocks"][0]["change_pct"]
    assert calls == [("AAPL", "daily")]

    path.write_text("version-2", encoding="utf-8")
    bars[-1]["close"] = 120
    third = client.get("/api/market-heatmap", params={"period": "7D"}).json()
    assert calls == [("AAPL", "daily"), ("AAPL", "daily")]
    assert abs(third["sectors"][7]["stocks"][0]["change_pct"] - 20.0) < 1e-8


def test_custom_period_requires_ordered_date_bounds_before_reading_bars(monkeypatch):
    from fastapi.testclient import TestClient
    from dashboard_react import server
    from src import symbol_universe

    monkeypatch.setattr(server.da, "load_watchlist", lambda: {})
    monkeypatch.setattr(symbol_universe, "load_stock_symbols", lambda: [])

    client = TestClient(server.app)
    missing = client.get("/api/market-heatmap", params={"period": "CUSTOM"})
    reversed_dates = client.get(
        "/api/market-heatmap",
        params={"period": "CUSTOM", "start_date": "2026-12-22", "end_date": "2026-12-21"},
    )

    assert missing.status_code == 422
    assert reversed_dates.status_code == 422


def test_period_calculation_uses_previous_close_and_calendar_month_year_boundaries():
    bars = [
        {"date": "2024-12-31", "close": 100},
        {"date": "2026-09-30", "close": 100},
        {"date": "2026-12-22", "close": 110},
        {"date": "2026-12-31", "close": 120},
    ]

    one_day = calculate_daily_period_change(bars, "1D")
    quarter = calculate_daily_period_change(bars, "3M")
    two_years = calculate_daily_period_change(bars, "2Y")
    short_history = calculate_daily_period_change(bars[-2:], "2Y")

    assert one_day["reference_bar"] == "2026-12-22"
    assert abs(one_day["change_pct"] - ((120 / 110 - 1) * 100)) < 1e-8
    assert quarter["reference_bar"] == "2026-09-30"
    assert abs(quarter["change_pct"] - 20.0) < 1e-8
    assert two_years["reference_bar"] == "2024-12-31"
    assert abs(two_years["change_pct"] - 20.0) < 1e-8
    assert short_history["last_price"] == 120
    assert short_history["change_pct"] is None


def test_period_calculation_supports_mtd_and_ytd_anchors():
    bars = [
        {"date": "2025-12-31", "close": 90},
        {"date": "2026-01-01", "close": 95},
        {"date": "2026-11-30", "close": 100},
        {"date": "2026-12-01", "close": 105},
        {"date": "2026-12-24", "close": 110},
    ]

    mtd = calculate_daily_period_change(bars, "MTD")
    ytd = calculate_daily_period_change(bars, "YTD")

    # MTD anchors on the prior month's last close (a same-month bar must not
    # win); YTD anchors on the prior year-end close.
    assert mtd["reference_bar"] == "2026-11-30"
    assert abs(mtd["change_pct"] - 10.0) < 1e-8
    assert ytd["reference_bar"] == "2025-12-31"
    assert abs(ytd["change_pct"] - ((110 / 90 - 1) * 100)) < 1e-8


def test_heatmap_period_controls_are_present_and_keep_requests_uncached_and_serialized():
    markup = (Path(__file__).resolve().parents[1] / "dashboard_react" / "index.html").read_text(encoding="utf-8")

    for period in ("1D", "7D", "14D", "21D", "30D", "3M", "6M", "9M", "1Y", "2Y", "CUSTOM"):
        assert f"'{period}'" in markup
    assert 'aria-label="Custom period start date"' in markup
    assert 'aria-label="Custom period end date"' in markup
    assert "fetch(`${API}/market-heatmap?${params.toString()}`,{cache:'no-store'})" in markup
    assert "payload.period!==pending.period" in markup
    assert 'role="alert">Heatmap load failed:' in markup
    assert "if(requestInFlight.current)" in markup
    assert "queuedRequest.current" in markup


def test_heatmap_keeps_last_sector_snapshot_visible_during_refresh():
    markup = (Path(__file__).resolve().parents[1] / "dashboard_react" / "index.html").read_text(encoding="utf-8")

    assert "{busy&&!data&&<Spinner/>}" in markup
    assert "{data&&!selected&&<GlassCard style={{padding:8}}>" in markup
    assert "{data&&selected&&<>" in markup


def test_heatmap_sector_treemap_uses_count_sized_groups_equal_tiles_and_existing_icons():
    markup = (Path(__file__).resolve().parents[1] / "dashboard_react" / "index.html").read_text(encoding="utf-8")

    assert "function heatmapSquarify(items,x,y,width,height,weightOf)" in markup
    # Default (no cap cache) stays count-sized groups with equal-area tiles;
    # cap mode is opt-in/auto-on via the market-cap reference cache.
    assert "heatmapSquarify(treemapGroups,0,0,1000,580,groupCapWeight)" in markup
    assert "const groupCapWeight=group=>capWeighted?group.stocks.reduce((sum,stock)=>sum+capWeightOf(stock),0):group.stocks.length;" in markup
    assert "heatmapSquarify(group.stocks,0,0,width,stockAreaHeight,capWeightOf)" in markup
    assert "const capWeightOf=stock=>capWeighted?(capOf(stock)??capFloor):1;" in markup
    assert "const capAutoEnabled=capInfo.total>0&&capInfo.coverage/capInfo.total>=0.85;" in markup
    assert "Cap-weighted (Finviz)" in markup
    assert "Sector treemap groups sized by stock count; each stock tile has equal area." in markup
    assert "HEATMAP_SECTOR_ICONS[group.sector]||'category'" in markup
    assert "stockLayout.map(({item:stock" in markup
    assert "Math.ceil(heatmapMoves.length*.95)-1" in markup
    assert "heatmapScaleClips" in markup
    assert "≤ " in markup
    assert "≥ " in markup
    assert "Sector block area follows ticker count; individual tiles are equal-size." in markup


def test_heatmap_remembers_period_and_only_refreshes_on_user_action():
    markup = (Path(__file__).resolve().parents[1] / "dashboard_react" / "index.html").read_text(encoding="utf-8")

    assert "localStorage.getItem(HEATMAP_STORAGE_KEY)" in markup
    assert "localStorage.setItem(HEATMAP_STORAGE_KEY,JSON.stringify" in markup
    assert "manualRefreshKey=0" in markup
    assert "[active,load,manualRefreshKey,period,appliedCustomRange]" in markup
    assert "setHeatmapRefreshKey(key=>key+1)" in markup
    assert "lastAutomaticQueryKey.current!==key" in markup
    assert 'key="persistent-sector-heatmap"' in markup
    assert "<TabMarketHeatmap active={tab==='heatmap'} manualRefreshKey={heatmapRefreshKey} onOpenSymbol={sym=>{setChartSymbol(sym);setHeatmapReturn(true);setTab('strategy');}}/>" in markup


def test_heatmap_sector_composition_bar_has_all_sector_colors_and_percentage_legend():
    markup = (Path(__file__).resolve().parents[1] / "dashboard_react" / "index.html").read_text(encoding="utf-8")

    assert "Sector composition" in markup
    assert "count share · unclassified excluded" in markup
    assert "sectorComposition=Object.keys(HEATMAP_SECTOR_ICONS).map" in markup
    assert "item.count/sectorCompositionTotal*100" in markup
    assert "role=\"img\" aria-label={`Stacked bar showing the share of" in markup
    assert "{share.toFixed(1)}%" in markup
    assert "stock${item.count===1?'':'s'}" in markup
    for sector in GICS_SECTORS:
        assert f"'{sector}':'#" in markup


def test_available_ticker_index_is_equal_weighted_and_reports_daily_breadth():
    from src.data.stock_sectors import build_ticker_index_history, select_ticker_index_window

    history = build_ticker_index_history({
        "AAA": [
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 110},
            {"date": "2026-12-22", "close": 121},
        ],
        "BBB": [
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 90},
            {"date": "2026-12-22", "close": 81},
        ],
    })
    payload = select_ticker_index_window(history, "1D")

    assert all(abs(point["index_value"] - 100.0) < 1e-8 for point in history["points"])
    assert history["coverage"] == {"available_tickers": 2, "total_tickers": 2}
    assert payload["window"] == "1D"
    assert len(payload["points"]) == 2
    assert payload["points"][-1]["coverage"] == 2
    assert payload["points"][-1]["advancers"] == 1
    assert payload["points"][-1]["decliners"] == 1
    assert abs(payload["summary"]["change_pct"]) < 1e-8
    assert set(payload["ranges"]) == {"1D", "5D", "1M", "6M", "YTD", "1Y", "5Y", "ALL"}


def test_available_ticker_index_does_not_bridge_missing_sessions():
    from src.data.stock_sectors import build_ticker_index_history

    history = build_ticker_index_history({
        "AAA": [
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 110},
            {"date": "2026-12-22", "close": 121},
        ],
        "BBB": [
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-22", "close": 50},
        ],
    })

    last = history["points"][-1]
    assert last["date"] == "2026-12-22"
    assert last["coverage"] == 1
    assert last["advancers"] == 1
    assert last["decliners"] == 0
    assert abs(last["day_change_pct"] - 10.0) < 1e-8


def test_available_ticker_index_route_uses_saved_daily_bars(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from dashboard_react import server
    from src import symbol_universe

    bar_file = tmp_path / "index-bars.csv"
    bar_file.write_text("fixture", encoding="utf-8")
    bars = {
        "AAA": pd.DataFrame([
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 110},
        ]),
        "BBB": pd.DataFrame([
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 90},
        ]),
    }
    monkeypatch.setattr(server, "_HEATMAP_DAILY_SNAPSHOT_SIGNATURE", None)
    monkeypatch.setattr(server, "_HEATMAP_DAILY_SNAPSHOT", {})
    monkeypatch.setattr(server.da, "bar_path", lambda symbol, timeframe: bar_file)
    monkeypatch.setattr(server.da, "get_bars", lambda symbol, timeframe: bars[symbol].copy())
    monkeypatch.setattr(server.da, "load_watchlist", lambda: {})
    monkeypatch.setattr(symbol_universe, "load_stock_symbols", lambda: ["AAA", "BBB"])

    response = TestClient(server.app).get(
        "/api/market-heatmap/index-history", params={"window": "ALL", "mode": "ew"}
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["window"] == "ALL"
    assert payload["mode"] == "ew"
    assert payload["coverage"] == {"available_tickers": 2, "total_tickers": 2}
    assert len(payload["points"]) == 2
    assert abs(payload["summary"]["change_pct"]) < 1e-8
    assert "not an official" in payload["basis"].lower()


def test_heatmap_index_chart_sits_above_sector_heatmap_section():
    markup = (Path(__file__).resolve().parents[1] / "dashboard_react" / "index.html").read_text(encoding="utf-8")
    component = markup.index("function TabMarketHeatmap")
    chart = markup.index("<HeatmapTickerIndexChart", component)
    header_card = markup.index("<GlassCard style={{padding:16}}>", component)
    period_controls = markup.index('aria-label="Heatmap return period"', component)
    composition = markup.index("Sector composition", component)

    # Vitaly's layout order: the real S&P 500 card leads the tab, the
    # equal-weighted basket stays an explicitly labeled secondary mode.
    assert chart < header_card < period_controls < composition
    assert "S&P 500 — real index" in markup
    assert "Universe EW basket" in markup
    for period in ("1D", "5D", "1M", "6M", "YTD", "1Y", "5Y", "ALL"):
        assert f"'{period}'" in markup
    assert "equal-weighted daily returns" in markup
    assert "index-history" in markup


def test_build_ticker_index_history_cap_weights():
    from src.data.stock_sectors import build_ticker_index_history

    bars = {
        "AAA": [{"date": "2026-12-20", "close": 100}, {"date": "2026-12-21", "close": 110}],
        "BBB": [{"date": "2026-12-20", "close": 100}, {"date": "2026-12-21", "close": 100}],
    }
    equal_weighted = build_ticker_index_history(bars)
    cap_weighted = build_ticker_index_history(bars, weights={"AAA": 3, "BBB": 1})

    # Equal-weighted step: (+10% + 0%) / 2 = +5% -> 105.0
    assert abs(equal_weighted["points"][-1]["index_value"] - 105.0) < 1e-9
    # Cap-weighted step: (3*10% + 1*0%) / 4 = +7.5% -> 107.5
    assert abs(cap_weighted["points"][-1]["index_value"] - 107.5) < 1e-9
    assert "Cap-weighted" in cap_weighted["basis"]
    assert "Equal-weighted" in equal_weighted["basis"]
    # Breadth counts stay identical across weighting modes.
    assert cap_weighted["points"][-1]["advancers"] == equal_weighted["points"][-1]["advancers"] == 1
    assert cap_weighted["points"][-1]["decliners"] == equal_weighted["points"][-1]["decliners"] == 0


def test_sector_index_route_serves_cap_weighted_sector_history(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from dashboard_react import server
    from src import symbol_universe

    bar_file = tmp_path / "index-bars.csv"
    bar_file.write_text("fixture", encoding="utf-8")
    bars = {
        "AAA": pd.DataFrame([
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 110},
        ]),
        "BBB": pd.DataFrame([
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 100},
        ]),
        "CCC": pd.DataFrame([
            {"date": "2026-12-20", "close": 100},
            {"date": "2026-12-21", "close": 90},
        ]),
    }
    monkeypatch.setattr(server, "_HEATMAP_DAILY_SNAPSHOT_SIGNATURE", None)
    monkeypatch.setattr(server, "_HEATMAP_DAILY_SNAPSHOT", {})
    monkeypatch.setattr(server.da, "bar_path", lambda symbol, timeframe: bar_file)
    monkeypatch.setattr(server.da, "get_bars", lambda symbol, timeframe: bars[symbol].copy())
    monkeypatch.setattr(server.da, "load_watchlist", lambda: {})
    monkeypatch.setattr(symbol_universe, "load_stock_symbols", lambda: ["AAA", "BBB", "CCC"])
    monkeypatch.setattr(
        server,
        "load_sector_classifications",
        lambda: {
            "AAA": "Information Technology",
            "BBB": "Information Technology",
            "CCC": "Energy",
        },
    )
    monkeypatch.setattr(
        server,
        "load_market_caps",
        lambda: {"by_symbol": {"AAA": 300.0, "BBB": 100.0}},
    )

    client = TestClient(server.app)
    response = client.get(
        "/api/market-heatmap/index-history",
        params={"window": "ALL", "mode": "sector", "sector": "Information Technology"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "sector"
    assert payload["sector"] == "Information Technology"
    assert payload["coverage"] == {"available_tickers": 2, "total_tickers": 2}
    assert len(payload["points"]) == 2
    # CCC (Energy) must not leak into the Information Technology basket.
    assert abs(payload["points"][-1]["index_value"] - 107.5) < 1e-9
    assert "Information Technology" in payload["basis"]

    unknown = client.get(
        "/api/market-heatmap/index-history",
        params={"window": "ALL", "mode": "sector", "sector": "Mystery"},
    )
    assert unknown.status_code == 422
