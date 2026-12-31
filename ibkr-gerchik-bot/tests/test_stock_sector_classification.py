import sys
from types import SimpleNamespace

import pytest

import scripts.refresh_stock_sectors as refresh_stock_sectors
from src.brokers.ibkr import IBKRClient
from src.data.stock_sectors import (
    GICS_SECTORS,
    annotate_stock_sector_rows,
    build_market_heatmap,
    classify_ibkr_sector,
    format_company_name,
    load_sector_cache,
    load_sector_classifications,
    load_company_names,
    save_sector_cache,
)


def test_format_company_name_title_cases_hyphenated_words():
    assert format_company_name("KIMBERLY-CLARK CORPORATION") == "Kimberly-Clark Corporation"
    assert format_company_name("PFIZER INC") == "Pfizer Inc"
    assert format_company_name("KIMBERLY-CLARK") == "Kimberly-Clark"
    assert format_company_name("Apple Inc.") == "Apple Inc."  # non-caps names pass through


@pytest.mark.parametrize(
    ("industry", "expected"),
    [
        ("Energy", "Energy"),
        ("Basic Materials", "Materials"),
        ("Capital Goods", "Industrials"),
        ("Consumer Services", "Consumer Discretionary"),
        ("Consumer Non-Durables", "Consumer Staples"),
        ("Health Services", "Health Care"),
        ("Financial", "Financials"),
        ("Technology", "Information Technology"),
        ("Communications", "Communication Services"),
        ("Utilities", "Utilities"),
        ("Real Estate", "Real Estate"),
    ],
)
def test_ibkr_industry_aliases_normalize_to_all_11_sectors(industry, expected):
    assert classify_ibkr_sector(industry) == expected


def test_ibkr_category_fallback_is_used_only_when_industry_is_unknown():
    assert classify_ibkr_sector("Unmapped Industry", "Semiconductors", "Equipment") == "Information Technology"
    assert classify_ibkr_sector("Technology", "Media", "Publishing") == "Information Technology"


def test_ambiguous_ibkr_values_remain_unclassified():
    assert classify_ibkr_sector("Miscellaneous", "Diversified", "Diversified") is None
    assert classify_ibkr_sector("", "", "") is None


@pytest.mark.parametrize(
    ("industry", "category", "subcategory", "expected"),
    [
        ("Industrial", "Building Materials", "Bldg Prod-Cement/Aggreg", "Materials"),
        ("Industrial", "Building Materials", "Bldg Prod-Air&Heating", "Industrials"),
        ("Industrial", "Electronics", "Electronic Connectors", "Information Technology"),
        ("Industrial", "Electronics", "Lasers-Syst/Components", "Information Technology"),
        ("Consumer, Non-cyclical", "Agriculture", "Agricultural Operations", "Consumer Staples"),
        ("Consumer, Non-cyclical", "Food", "Food-Misc/Diversified", "Consumer Staples"),
        ("Consumer, Non-cyclical", "Commercial Services", "Commercial Serv-Finance", "Financials"),
        ("Consumer, Non-cyclical", "Commercial Services", "Commercial Services", "Industrials"),
        ("Consumer, Non-cyclical", "Commercial Services", "Rental Auto/Equipment", "Industrials"),
        ("Industrial", "Electrical Compo&Equip", "Electric Products-Misc", "Industrials"),
    ],
)
def test_ibkr_broker_taxonomy_values_map_to_gics_sectors(industry, category, subcategory, expected):
    assert classify_ibkr_sector(industry, category, subcategory) == expected


def test_symbol_overrides_cover_known_ibkr_taxonomy_exceptions():
    assert classify_ibkr_sector("Industrial", "Electronics", "Electronic Compo-Misc", symbol="GRMN") == "Consumer Discretionary"
    assert classify_ibkr_sector("Industrial", "Electronics", "Instruments-Controls", symbol="MTD") == "Health Care"


def test_sector_cache_reclassifies_existing_raw_ibkr_details(tmp_path):
    path = tmp_path / "stock_sector_classifications.json"
    save_sector_cache(
        {
            "ADP": {
                "industry": "Consumer, Non-cyclical",
                "category": "Commercial Services",
                "subcategory": "Commercial Services",
                "sector": None,
            }
        },
        path,
    )

    assert load_sector_classifications(path)["ADP"] == "Industrials"


def test_sector_cache_round_trip_and_validated_override(tmp_path):
    path = tmp_path / "stock_sector_classifications.json"
    records = {
        "aapl": {
            "con_id": 265598,
            "industry": "Energy",
            "category": "Integrated Oil",
            "subcategory": "Oil & Gas",
            "sector": "Energy",
            "company_name": "APPLE INC",
        },
        "bad": {"sector": "Unknown Sector", "company_name": "   "},
    }
    save_sector_cache(records, path)

    loaded = load_sector_cache(path)
    mapping = load_sector_classifications(path)
    assert loaded["AAPL"]["con_id"] == 265598
    assert mapping["AAPL"] == "Energy"
    assert "BAD" not in mapping
    assert load_company_names(path) == {"AAPL": "Apple Inc"}
    assert mapping["MSFT"] == "Information Technology"  # offline fallback remains available


def test_metadata_backfill_preserves_existing_sector_and_taxonomy(tmp_path, monkeypatch):
    path = tmp_path / "stock_sector_classifications.json"
    existing_record = {
        "con_id": 265598,
        "industry": "Reviewed Industry",
        "category": "Reviewed Category",
        "subcategory": "Reviewed Subcategory",
        "sector": "Information Technology",
    }
    save_sector_cache({"AAPL": existing_record}, path)
    monkeypatch.setattr(refresh_stock_sectors, "SECTOR_CACHE_PATH", path)
    monkeypatch.setattr(refresh_stock_sectors, "load_stock_symbols", lambda: ["AAPL"])
    monkeypatch.setattr(refresh_stock_sectors, "replace", lambda config, client_id: config)
    monkeypatch.setattr(sys, "argv", ["refresh_stock_sectors.py", "--client-id", "123", "--delay", "0"])

    class FakeClient:
        def __init__(self):
            self.config = SimpleNamespace(client_id=1)

        def connect(self):
            pass

        def disconnect(self):
            pass

        def get_stock_contract_details(self, symbol):
            return {
                "symbol": symbol,
                "con_id": 265598,
                "industry": "New Industry",
                "category": "New Category",
                "subcategory": "New Subcategory",
                "company_name": "APPLE INC",
            }

    monkeypatch.setattr(refresh_stock_sectors, "IBKRClient", FakeClient)
    assert refresh_stock_sectors.main() == 0
    assert load_sector_cache(path)["AAPL"] == {**existing_record, "company_name": "APPLE INC"}


def test_screener_sector_annotations_are_copying_and_keep_unknown_symbols_unclassified():
    rows = [{"ticker": "aapl", "score": 0.9}, {"ticker": "NEW", "score": 0.4}]

    annotated = annotate_stock_sector_rows(
        rows,
        sector_by_symbol={"AAPL": "Information Technology", "NEW": "not-a-sector"},
        company_name_by_symbol={"AAPL": "Apple Inc."},
    )

    assert annotated == [
        {"ticker": "aapl", "score": 0.9, "sector": "Information Technology", "company_name": "Apple Inc."},
        {"ticker": "NEW", "score": 0.4, "sector": "Unclassified", "company_name": None},
    ]
    assert "sector" not in rows[0]


def test_heatmap_always_exposes_exactly_11_sectors_and_never_drops_unknowns():
    result = build_market_heatmap(
        [
            {"symbol": "AAA", "change_pct": 2.0},
            {"symbol": "BBB", "change_pct": -1.0},
        ],
        sector_by_symbol={"AAA": "Energy", "BBB": "not-a-standard-sector"},
    )

    assert tuple(item["sector"] for item in result["sectors"]) == GICS_SECTORS
    assert result["summary"]["symbols"] == 2
    assert result["summary"]["classified"] == 1
    assert result["unclassified"]["stocks"][0]["symbol"] == "BBB"


def test_ibkr_client_returns_details_for_the_qualified_contract_only():
    detail_contract = SimpleNamespace(conId=42, symbol="AAPL")
    client = IBKRClient.__new__(IBKRClient)
    client.ensure_connection = lambda: None
    client.create_stock_contract = lambda symbol, exchange="SMART", currency="USD": SimpleNamespace(conId=42, symbol=symbol)
    client.ib = SimpleNamespace(
        reqContractDetails=lambda contract: [
            SimpleNamespace(contract=SimpleNamespace(conId=99, symbol="AAPL"), industry="Wrong"),
            SimpleNamespace(
                contract=detail_contract,
                industry="Technology",
                category="Computers",
                subcategory="Computers",
                longName="Apple Inc.",
            ),
        ]
    )

    assert client.get_stock_contract_details("AAPL") == {
        "symbol": "AAPL",
        "con_id": 42,
        "industry": "Technology",
        "category": "Computers",
        "subcategory": "Computers",
        "company_name": "Apple Inc.",
    }
