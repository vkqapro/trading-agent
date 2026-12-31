"""SEC EDGAR XBRL fundamentals: cache, fallback chains, dedupe and derived views."""
import json
import urllib.error
from datetime import datetime, timedelta, timezone
from email.message import Message

import pytest
from fastapi.testclient import TestClient

from dashboard_react import server
from src.data import sec_fundamentals as sf


def _payload(entity_name: str, unit: str, rows: list) -> dict:
    return {"entityName": entity_name, "units": {unit: rows}}


def _row(end: str, val: float, form: str = "10-K", fp: str = "FY", filed: str = "2024-01-01", fy: int = 2023, start: str = "") -> dict:
    return {"end": end, "start": start, "val": val, "form": form, "fp": fp, "filed": filed, "fy": fy}


# Fiscal-Q1..Q3 period ends with their ~3-month duration starts (Q4 lives in the 10-K).
Q_PERIODS = (
    ("2023-12-30", "2023-10-01"),
    ("2024-03-30", "2023-12-31"),
    ("2024-06-29", "2024-03-31"),
    ("2024-09-28", "2024-06-30"),
)
FY_STARTS = {"2022-09-30": "2021-10-01", "2023-09-30": "2022-10-01", "2024-09-30": "2023-10-01"}


@pytest.fixture
def router(monkeypatch, tmp_path):
    routes: dict = {}

    def fake_get_json(url: str, timeout: float = 30.0):
        if url in routes:
            return routes[url]
        raise sf.SecEdgarNotFound(f"404 for unrouted {url}")

    monkeypatch.setattr(sf, "_get_json", fake_get_json)
    monkeypatch.setattr(sf, "REQUEST_DELAY_SECONDS", 0)
    monkeypatch.setattr(sf, "CIK_MAP_PATH", tmp_path / "sec_cik_map.json")
    routes[sf.TICKER_MAP_URL] = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    }
    return routes


def test_load_cik_map_caches_and_resolves(router):
    entry = sf.resolve_cik("aapl")
    assert entry == {"cik": "0000320193", "title": "Apple Inc."}
    # Second lookup must be served from the cache file, not the network.
    del router[sf.TICKER_MAP_URL]
    cached_entry = sf.resolve_cik("AAPL")
    assert cached_entry is not None
    assert cached_entry["cik"] == "0000320193"
    assert sf.resolve_cik("NOPE") is None


def test_resolve_cik_maps_ibkr_safe_share_class_aliases(monkeypatch):
    monkeypatch.setattr(
        sf,
        "load_cik_map",
        lambda refresh=False: {
            "BRK-B": {"cik": "0001067983", "title": "BERKSHIRE HATHAWAY INC"},
            "BF-B": {"cik": "0000014693", "title": "BROWN FORMAN CORP"},
        },
    )
    brkb = sf.resolve_cik("BRKB")
    bfb = sf.resolve_cik("BFB")
    assert brkb is not None and brkb["cik"] == "0001067983"
    assert bfb is not None and bfb["cik"] == "0000014693"


def test_get_json_retries_sec_rate_limit(monkeypatch):
    calls = {"count": 0}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout=30.0):
        calls["count"] += 1
        if calls["count"] == 1:
            raise urllib.error.HTTPError(request.full_url, 429, "rate limited", Message(), None)
        return Response()

    monkeypatch.setattr(sf, "SEC_RETRY_ATTEMPTS", 2)
    monkeypatch.setattr(sf, "SEC_RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(sf.urllib.request, "urlopen", fake_urlopen)
    assert sf._get_json("https://example.test/data") == {"ok": True}
    assert calls["count"] == 2


def test_fetch_concept_falls_back_and_dedupes(router):
    cik = "0000320193"
    first = sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="RevenueFromContractWithCustomerExcludingAssessedTax")
    second = sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="Revenues")
    router[first] = _payload("Apple Inc.", "USD", [])
    router[second] = _payload(
        "Apple Inc.",
        "USD",
        [
            _row("2023-09-30", 383.0, filed="2023-11-03"),
            _row("2023-09-30", 384.0, filed="2024-02-01"),  # amendment replaces the earlier filing
            _row("2022-09-30", 365.0, filed="2022-10-28"),
            _row("2023-06-30", 89.0, form="10-Q", fp="Q3", filed="2023-07-28"),
        ],
    )
    fetched = sf.fetch_concept(cik, sf.CONCEPT_CHAINS["revenue"])
    assert fetched["tag"] == "Revenues"
    assert fetched["unit"] == "USD"
    annual = [row for row in fetched["rows"] if row["form"].startswith("10-K")]
    assert [row["val"] for row in annual] == [365.0, 384.0]  # latest filing wins per period
    assert len(fetched["rows"]) == 3


def test_fetch_concept_prefers_recent_tag_over_stale_first_hit(router):
    """NVDA case: ASC-606 revenue tag stops at FY2022, legacy Revenues is current.

    First-non-empty selection froze the series at the stale tag; recency wins."""
    cik = "0001045810"
    first = sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="RevenueFromContractWithCustomerExcludingAssessedTax")
    second = sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="Revenues")
    router[first] = _payload("NVIDIA CORP", "USD", [_row("2022-01-30", 26.9)])
    router[second] = _payload(
        "NVIDIA CORP",
        "USD",
        [_row("2022-01-30", 26.9), _row("2025-01-26", 130.5), _row("2026-10-25", 50.0, form="10-Q", fp="Q3")],
    )
    fetched = sf.fetch_concept(cik, sf.CONCEPT_CHAINS["revenue"])
    assert fetched["tag"] == "Revenues"
    assert max(r["end"] for r in fetched["rows"]) == "2026-10-25"


def test_fetch_concept_tie_keeps_chain_order(router):
    cik = "0000320193"
    first = sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="RevenueFromContractWithCustomerExcludingAssessedTax")
    second = sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="Revenues")
    router[first] = _payload("Apple Inc.", "USD", [_row("2024-09-28", 1.0)])
    router[second] = _payload("Apple Inc.", "USD", [_row("2024-09-28", 2.0)])
    fetched = sf.fetch_concept(cik, sf.CONCEPT_CHAINS["revenue"])
    assert fetched["tag"] == "RevenueFromContractWithCustomerExcludingAssessedTax"


def test_annual_rows_drop_quarter_stubs_tagged_as_fy():
    """NVDA case: EDGAR carries 10-K/FY rows with quarter-long stub durations.

    form+fp alone leaked partial-period values into the annual series."""
    blob = {
        "taxonomy": "us-gaap",
        "rows": [
            _row("2019-04-28", 0.64, start="2019-01-28"),  # Q1 stub tagged 10-K/FY
            _row("2020-01-26", 10.9, start="2019-01-28"),  # true FY (363d)
            _row("2021-06-30", 99.0, start="2020-01-27"),  # transition period (~18mo)
            {"end": "2020-01-26", "start": "", "val": 40.0, "form": "10-K", "fp": "FY", "filed": "2020-03-01", "fy": 2020},  # instant
        ],
    }
    ends = [r["end"] for r in sf._annual_rows(blob)]
    assert ends == ["2020-01-26", "2021-06-30", "2020-01-26"]  # input order, stub dropped
    assert "2019-04-28" not in ends


def test_load_fundamentals_caches_concepts(router, tmp_path):
    cache_dir = tmp_path / "fund"
    cik = "0000320193"
    for key, tag in (("revenue", "Revenues"), ("net_income", "NetIncomeLoss")):
        router[sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag=tag)] = _payload(
            "Apple Inc.", "USD", [_row("2023-09-30", 100.0)]
        )
    payload = sf.load_fundamentals("AAPL", cache_dir=cache_dir)
    assert payload is not None
    assert set(payload["concepts"]) == {"revenue", "net_income"}
    assert (cache_dir / "AAPL.json").exists()
    # Cached read path: no network routes left, cache must still answer.
    router.clear()
    again = sf.load_fundamentals("AAPL", cache_dir=cache_dir)
    assert again is not None
    assert again["concepts"].keys() == payload["concepts"].keys()


def _view_payload() -> dict:
    q_ends = [end for end, _ in Q_PERIODS]
    concepts = {
        "revenue": {
            "taxonomy": "us-gaap", "tag": "Revenues", "unit": "USD",
            "rows": [
                _row("2022-09-30", 300.0, filed="2022-11-01", fy=2022, start=FY_STARTS["2022-09-30"]),
                _row("2023-09-30", 383.0, filed="2023-11-03", fy=2023, start=FY_STARTS["2023-09-30"]),
                _row("2024-09-30", 391.0, filed="2024-11-01", fy=2024, start=FY_STARTS["2024-09-30"]),
            ] + [_row(end, 100.0, form="10-Q", fp=f"Q{i+1}", filed=end, start=start) for i, (end, start) in enumerate(Q_PERIODS)],
        },
        "net_income": {
            "taxonomy": "us-gaap", "tag": "NetIncomeLoss", "unit": "USD",
            "rows": [
                _row("2022-09-30", 99.0, filed="2022-11-01", fy=2022, start=FY_STARTS["2022-09-30"]),
                _row("2023-09-30", 97.0, filed="2023-11-03", fy=2023, start=FY_STARTS["2023-09-30"]),
                _row("2024-09-30", 93.7, filed="2024-11-01", fy=2024, start=FY_STARTS["2024-09-30"]),
            ],
        },
        "eps_diluted": {
            "taxonomy": "us-gaap", "tag": "EarningsPerShareDiluted", "unit": "USD/Shares",
            "rows": [
                _row("2024-09-30", 6.08, filed="2024-11-01", fy=2024, start=FY_STARTS["2024-09-30"]),
            ] + [_row(end, 1.5, form="10-Q", fp=f"Q{i+1}", filed=end, start=start) for i, (end, start) in enumerate(Q_PERIODS)],
        },
        "operating_cash_flow": {
            "taxonomy": "us-gaap", "tag": "NetCashProvidedByUsedInOperatingActivities", "unit": "USD",
            "rows": [_row("2024-09-30", 118.0, filed="2024-11-01", fy=2024)],
        },
        "capex": {
            "taxonomy": "us-gaap", "tag": "PaymentsToAcquirePropertyPlantAndEquipment", "unit": "USD",
            "rows": [_row("2024-09-30", 9.4, filed="2024-11-01", fy=2024)],
        },
        "assets": {
            "taxonomy": "us-gaap", "tag": "Assets", "unit": "USD",
            "rows": [
                _row("2024-09-30", 352.0, filed="2024-11-01", fy=2024),
                _row("2024-09-28", 350.0, form="10-Q", fp="Q3", filed="2024-10-31", fy=2024),
            ],
        },
        "liabilities": {
            "taxonomy": "us-gaap", "tag": "Liabilities", "unit": "USD",
            "rows": [
                _row("2024-09-30", 308.0, filed="2024-11-01", fy=2024),
                _row("2024-09-28", 300.0, form="10-Q", fp="Q3", filed="2024-10-31", fy=2024),
            ],
        },
        "goodwill": {
            "taxonomy": "us-gaap", "tag": "Goodwill", "unit": "USD",
            "rows": [
                _row("2024-09-30", 44.0, filed="2024-11-01", fy=2024),
                _row("2024-09-28", 43.0, form="10-Q", fp="Q3", filed="2024-10-31", fy=2024),
            ],
        },
        "intangible_assets": {
            "taxonomy": "us-gaap", "tag": "FiniteLivedIntangibleAssetsNet", "unit": "USD",
            "rows": [
                _row("2024-09-30", 35.0, filed="2024-11-01", fy=2024),
                _row("2024-09-28", 34.0, form="10-Q", fp="Q3", filed="2024-10-31", fy=2024),
            ],
        },
        "shares_outstanding": {
            "taxonomy": "dei", "tag": "EntityCommonStockSharesOutstanding", "unit": "shares",
            "rows": [_row("2024-11-01", 15.1, filed="2024-11-01", fy=2024, fp="")],
        },
    }
    return {
        "symbol": "AAPL",
        "cik": "0000320193",
        "entity_name": "Apple Inc.",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "SEC EDGAR XBRL companyconcept",
        "concepts": concepts,
    }


def test_build_view_series_ttm_and_ratios():
    view = sf.build_view(_view_payload(), price=200.0)
    years = view["years"]
    assert [row["fy_end"] for row in years] == ["2022-09-30", "2023-09-30", "2024-09-30"]
    latest = years[-1]
    assert latest["net_margin"] == pytest.approx(93.7 / 391.0)
    assert latest["free_cash_flow"] == pytest.approx(118.0 - 9.4)
    assert latest["equity"] == pytest.approx(352.0 - 308.0)
    assert latest["tangible_book"] == pytest.approx(44.0 - 44.0 - 35.0)
    ttm = view["ttm"]
    assert ttm["revenue"] == pytest.approx(400.0)  # four 100.0 quarters
    assert ttm["as_of"] == "2024-09-28"
    quarters = view["quarters"]
    assert len(quarters) == 4
    assert quarters[0]["fp"] == "Q1"
    assert quarters[-1]["fy_end"] == "2024-09-28"
    assert quarters[-1]["revenue"] == pytest.approx(100.0)
    assert quarters[-1]["tangible_book"] == pytest.approx((350.0 - 300.0) - 43.0 - 34.0)
    ratios = view["ratios"]
    assert ratios["market_cap"] == pytest.approx(200.0 * 15.1)
    assert ratios["pe"] == pytest.approx(200.0 / 6.0)  # TTM eps from four 1.5 quarters
    assert ratios["ps"] == pytest.approx((200.0 * 15.1) / 400.0)
    assert ratios["pb"] == pytest.approx((200.0 * 15.1) / 44.0)
    assert ratios["tangible_book"] == pytest.approx(-35.0)
    assert ratios["tangible_book_per_share"] == pytest.approx(-35.0 / 15.1)


def test_tangible_book_without_goodwill_intangible_tags():
    payload = _view_payload()
    del payload["concepts"]["goodwill"]
    del payload["concepts"]["intangible_assets"]
    view = sf.build_view(payload, price=None)
    assert view["years"][-1]["tangible_book"] == pytest.approx(44.0)
    assert view["ratios"]["tangible_book_per_share"] == pytest.approx(44.0 / 15.1)


def test_liabilities_derived_from_equity_when_untagged():
    payload = _view_payload()
    del payload["concepts"]["liabilities"]
    payload["concepts"]["stockholders_equity"] = {
        "taxonomy": "us-gaap", "tag": "StockholdersEquity", "unit": "USD",
        "rows": [_row("2024-09-30", 40.0, filed="2024-11-01", fy=2024)],
    }
    view = sf.build_view(payload, price=None)
    latest = view["years"][-1]
    assert latest["equity"] == pytest.approx(40.0)
    assert latest["liabilities"] == pytest.approx(352.0 - 40.0)
    assert latest["tangible_book"] == pytest.approx(40.0 - 44.0 - 35.0)
    assert view["ratios"]["equity_latest"] == pytest.approx(40.0)
    assert view["ttm"]["liabilities"] == pytest.approx(352.0 - 40.0)  # derived for legend too


def test_per_share_normalized_across_split():
    payload = _view_payload()
    payload["concepts"]["shares_outstanding"] = {
        "taxonomy": "dei", "tag": "EntityCommonStockSharesOutstanding", "unit": "shares",
        "rows": [
            _row("2023-12-31", 10.0, filed="2024-02-01", fp=""),
            _row("2024-12-31", 20.0, filed="2025-02-01", fp=""),
        ],
    }
    payload["concepts"]["eps_diluted"] = {
        "taxonomy": "us-gaap", "tag": "EarningsPerShareDiluted", "unit": "USD/Shares",
        "rows": [
            _row("2023-09-30", 5.0, filed="2024-02-01", fy=2023, start="2022-10-01"),
            _row("2024-09-30", 2.5, filed="2025-02-01", fy=2024, start="2023-10-01"),
        ],
    }
    view = sf.build_view(payload, price=None)
    years = {y["fy_end"]: y.get("eps_diluted") for y in view["years"]}
    # pre-split 5.0 on a 10-share basis restated onto the 20-share basis
    assert years["2023-09-30"] == pytest.approx(2.5)
    assert years["2024-09-30"] == pytest.approx(2.5)


def test_ttm_dps_no_synthetic_q4():
    payload = _view_payload()
    payload["concepts"]["dividends_per_share"] = {
        "taxonomy": "us-gaap", "tag": "CommonStockDividendsPerShareDeclared", "unit": "USD/Shares",
        "rows": [
            _row("2024-09-30", 0.9, filed="2024-11-01", fy=2024, start="2023-10-01"),
            _row("2024-03-31", 0.2, form="10-Q", fp="Q1", filed="2024-05-01", start="2024-01-01"),
            _row("2024-06-30", 0.2, form="10-Q", fp="Q2", filed="2024-08-01", start="2024-04-01"),
            _row("2024-09-30", 0.2, form="10-Q", fp="Q3", filed="2024-11-01", start="2024-07-01"),
            _row("2025-03-31", 0.2, form="10-Q", fp="Q1", filed="2025-05-01", start="2025-01-01"),
        ],
    }
    view = sf.build_view(payload, price=None)
    # synthetic Q4 (annual − Q1..Q3 = 0.3) must NOT enter; last four discrete
    # declarations only: 0.2 × 4 = 0.8 (old code returned 0.9)
    assert view["ttm"]["dividends_per_share"] == pytest.approx(0.8)


def test_ttm_ytd_only_cash_flow_not_double_counted():
    """Apple-shaped filer: cash flow tagged only as cumulative YTD durations.

    The old last-four-rows-by-end window picked Q1FY25 + synthFY25 + Q1FY26 +
    synthFY26 = two full fiscal years (120 + 150 = 270 here). TTM must equal
    the trailing twelve months — the FY2026 annual, since as_of is the fiscal
    year end — and the quarterly series must fill the YTD-gap quarters.
    """
    payload = _view_payload()
    payload["concepts"]["operating_cash_flow"] = {
        "taxonomy": "us-gaap", "tag": "NetCashProvidedByUsedInOperatingActivities", "unit": "USD",
        "rows": [
            # FY2025 cumulative checkpoints sharing the fiscal-year start
            _row("2024-12-28", 30.0, form="10-Q", fp="Q1", filed="2025-02-01", fy=2025, start="2024-09-29"),
            _row("2025-03-29", 60.0, form="10-Q", fp="Q2", filed="2025-05-01", fy=2025, start="2024-09-29"),
            _row("2025-06-28", 90.0, form="10-Q", fp="Q3", filed="2025-08-01", fy=2025, start="2024-09-29"),
            _row("2025-09-27", 120.0, filed="2025-11-01", fy=2025, start="2024-09-29"),
            # FY2026 cumulative checkpoints
            _row("2025-12-27", 40.0, form="10-Q", fp="Q1", filed="2026-02-01", fy=2026, start="2025-09-28"),
            _row("2026-03-28", 75.0, form="10-Q", fp="Q2", filed="2026-05-01", fy=2026, start="2025-09-28"),
            _row("2026-06-27", 110.0, form="10-Q", fp="Q3", filed="2026-08-01", fy=2026, start="2025-09-28"),
            _row("2026-09-26", 150.0, filed="2026-11-01", fy=2026, start="2025-09-28"),
        ],
    }
    # Give the FY2026 Q2/Q3 ends 10-Q slots the way real filers do (revenue
    # discrete rows), so the cash-flow gap fill has somewhere to land.
    payload["concepts"]["revenue"]["rows"] += [
        _row("2026-03-28", 100.0, form="10-Q", fp="Q2", filed="2026-05-01", fy=2026, start="2025-12-28"),
        _row("2026-06-27", 100.0, form="10-Q", fp="Q3", filed="2026-08-01", fy=2026, start="2026-03-29"),
    ]
    view = sf.build_view(payload, price=None)
    ttm = view["ttm"]
    assert ttm["operating_cash_flow"] == pytest.approx(150.0)  # FY2026, not 120 + 150 = 270
    assert ttm["as_of"] == "2026-09-26"
    quarters = {row["fy_end"]: row for row in view["quarters"]}
    assert quarters["2025-12-27"]["operating_cash_flow"] == pytest.approx(40.0)  # tagged Q1 kept
    assert quarters["2026-03-28"]["operating_cash_flow"] == pytest.approx(35.0)  # 75 - 40 derived
    assert quarters["2026-06-27"]["operating_cash_flow"] == pytest.approx(35.0)  # 110 - 75 derived


def test_old_schema_cache_refetches(router, tmp_path):
    cache_dir = tmp_path / "fund"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cik = "0000320193"
    router[sf.CONCEPT_URL.format(cik=cik, taxonomy="us-gaap", tag="Revenues")] = _payload(
        "Apple Inc.", "USD", [_row("2024-09-30", 391.0)]
    )
    stale = {
        "symbol": "AAPL", "cik": cik, "entity_name": "Apple Inc.",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "SEC EDGAR XBRL companyconcept",
        "concepts": {"revenue": {"taxonomy": "us-gaap", "tag": "Revenues", "unit": "USD", "rows": [_row("2020-09-30", 1.0)]}},
    }
    (cache_dir / "AAPL.json").write_text(json.dumps(stale))
    payload = sf.load_fundamentals("AAPL", cache_dir=cache_dir)
    assert payload is not None
    assert payload.get("schema") == sf.SCHEMA_VERSION
    assert payload["concepts"]["revenue"]["rows"][0]["val"] == 391.0


def test_build_view_tolerates_missing_concepts():
    payload = _view_payload()
    payload["concepts"] = {"revenue": payload["concepts"]["revenue"]}
    view = sf.build_view(payload, price=None)
    assert view["years"][-1]["revenue"] == 391.0
    assert view["years"][-1]["net_margin"] is None
    assert view["ratios"]["pe"] is None
    assert view["ratios"]["market_cap"] is None
    assert "revenue by business segment" in view["unavailable_from_edgar"]


def test_fundamentals_endpoint(monkeypatch):
    payload = _view_payload()
    monkeypatch.setattr(server, "_fundamentals_last_close", lambda symbol: 200.0)
    client = TestClient(server.app)
    monkeypatch.setattr(server, "load_sec_fundamentals", lambda symbol, refresh=False: None)
    assert client.get("/api/fundamentals/ZZZZ").status_code == 404
    monkeypatch.setattr(server, "load_sec_fundamentals", lambda symbol, refresh=False: payload)
    response = client.get("/api/fundamentals/AAPL")
    assert response.status_code == 200
    body = response.json()
    assert body["symbol"] == "AAPL"
    assert body["ratios"]["market_cap"] == pytest.approx(200.0 * 15.1)
    assert body["source"] == "SEC EDGAR XBRL companyconcept"
    assert client.get("/api/fundamentals/aapl!").status_code == 400


def test_fiscal_q_and_y_acn_august_fiscal_year():
    # Accenture FY ends Aug 31: the Aug-end period is Q4 of the ending year,
    # the Nov-end period is Q1 of the NEXT fiscal year. The old label
    # (EDGAR fp + calendar year of the period end) collapsed both onto
    # "Q1 <year>" and never showed a Q4.
    assert sf._fiscal_q_and_y("2024-08-31", 8) == (4, 2024)
    assert sf._fiscal_q_and_y("2024-11-30", 8) == (1, 2025)
    assert sf._fiscal_q_and_y("2025-02-28", 8) == (2, 2025)
    assert sf._fiscal_q_and_y("2025-05-31", 8) == (3, 2025)
    assert sf._fiscal_q_and_y("2026-11-30", 8) == (1, 2027)


def test_fiscal_q_and_y_other_fiscal_calendars():
    # December year-end: fiscal quarter == calendar quarter.
    assert sf._fiscal_q_and_y("2024-12-31", 12) == (4, 2024)
    assert sf._fiscal_q_and_y("2025-03-31", 12) == (1, 2025)
    # Apple: FY ends late September; a Dec-end period is next FY's Q1.
    assert sf._fiscal_q_and_y("2024-09-28", 9) == (4, 2024)
    assert sf._fiscal_q_and_y("2024-12-28", 9) == (1, 2025)
    # NVDA/WMT: FY ends late January; an Apr-end period is next FY's Q1.
    assert sf._fiscal_q_and_y("2025-01-26", 1) == (4, 2025)
    assert sf._fiscal_q_and_y("2025-04-27", 1) == (1, 2026)
    assert sf._fiscal_q_and_y("not-a-date", 8) == (None, None)


def test_build_view_fiscal_quarters_for_august_fiscal_year():
    """ACN-shaped payload: the Aug-31 balance-sheet comparative column inside
    the next year's 10-Qs carries EDGAR fp=Q1, and the 10-K files a Jun-Aug
    Q4 revenue stub. The quarterly slots must still label Q4/<FY-end year>
    and the Nov-end Q1 must carry the NEXT fiscal year."""

    def q_row(end: str, start: str, val: float, fp: str, fy: int, filed: str) -> dict:
        return _row(end, val, form="10-Q", fp=fp, filed=filed, fy=fy, start=start)

    concepts = {
        "revenue": {
            "taxonomy": "us-gaap", "tag": "Revenues", "unit": "USD",
            "rows": [
                _row("2024-08-31", 64.9, start="2023-09-01", filed="2024-10-16", fy=2024),
                _row("2024-08-31", 16.4, start="2024-06-01", filed="2025-10-10", fy=2025),
                q_row("2024-11-30", "2024-09-01", 17.7, "Q1", 2026, "2025-12-18"),
                q_row("2025-02-28", "2024-12-01", 16.7, "Q2", 2026, "2026-03-19"),
                q_row("2025-05-31", "2025-03-01", 17.7, "Q3", 2026, "2026-06-18"),
            ],
        },
        "assets": {
            "taxonomy": "us-gaap", "tag": "Assets", "unit": "USD",
            "rows": [
                # Prior-fiscal-year-end comparative column: instant row from a
                # 10-Q, tagged with the filing's fp=Q1 (the mislabel source).
                _row("2024-08-31", 55.9, form="10-Q", fp="Q1", filed="2024-12-19", fy=2025),
            ],
        },
    }
    payload = {
        "symbol": "ACN", "cik": "0001467373", "entity_name": "Accenture plc",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "SEC EDGAR XBRL companyconcept",
        "concepts": concepts,
    }
    view = sf.build_view(payload)
    by_end = {row["fy_end"]: row for row in view["quarters"]}
    # Aug-31 slot exists (comparative column) and gets the 10-K Q4 stub revenue.
    assert by_end["2024-08-31"]["revenue"] == pytest.approx(16.4)
    assert by_end["2024-08-31"]["fq"] == 4
    assert by_end["2024-08-31"]["fy"] == 2024
    # Nov-end Q1 belongs to fiscal 2025, not calendar 2024.
    assert by_end["2024-11-30"]["fq"] == 1
    assert by_end["2024-11-30"]["fy"] == 2025
    assert by_end["2025-02-28"]["fq"] == 2
    assert by_end["2025-02-28"]["fy"] == 2025
    assert by_end["2025-05-31"]["fq"] == 3
    assert by_end["2025-05-31"]["fy"] == 2025
    # Fiscal-year-end month inferred from the 10-K end dates.
    assert sf._fy_end_month(view["years"]) == 8