"""Read-only 11-sector grouping and local IBKR classification cache helpers."""
from __future__ import annotations

import json
import os
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from typing import Any


GICS_SECTORS = (
    "Communication Services",
    "Consumer Discretionary",
    "Consumer Staples",
    "Energy",
    "Financials",
    "Health Care",
    "Industrials",
    "Information Technology",
    "Materials",
    "Real Estate",
    "Utilities",
)

SECTOR_CACHE_PATH = Path(__file__).resolve().parents[2] / "runtime" / "stock_sector_classifications.json"

# Confirmed GICS exceptions to the broad IBKR broker taxonomy.
_SYMBOL_SECTOR_OVERRIDES = {
    "GRMN": "Consumer Discretionary",
    "MTD": "Health Care",
}

SECTOR_BY_SYMBOL: dict[str, str] = {
    # Communication Services
    "GOOGL": "Communication Services", "GOOG": "Communication Services",
    "META": "Communication Services", "NFLX": "Communication Services",
    "DIS": "Communication Services", "CMCSA": "Communication Services",
    "T": "Communication Services", "VZ": "Communication Services",
    "TMUS": "Communication Services", "SPOT": "Communication Services",
    "BIDU": "Communication Services", "PDD": "Consumer Discretionary",
    # Consumer Discretionary
    "AMZN": "Consumer Discretionary", "TSLA": "Consumer Discretionary",
    "HD": "Consumer Discretionary", "MCD": "Consumer Discretionary",
    "NKE": "Consumer Discretionary", "LOW": "Consumer Discretionary",
    "BKNG": "Consumer Discretionary", "TJX": "Consumer Discretionary",
    "GM": "Consumer Discretionary", "F": "Consumer Discretionary",
    "DAL": "Industrials", "ZTO": "Industrials", "MAN": "Industrials",
    # Consumer Staples
    "WMT": "Consumer Staples", "COST": "Consumer Staples",
    "PG": "Consumer Staples", "KO": "Consumer Staples",
    "PEP": "Consumer Staples", "CL": "Consumer Staples",
    "MDLZ": "Consumer Staples", "MO": "Consumer Staples",
    "KR": "Consumer Staples", "TGT": "Consumer Staples",
    # Energy
    "XOM": "Energy", "CVX": "Energy", "COP": "Energy",
    "SLB": "Energy", "EOG": "Energy", "OXY": "Energy",
    "HAL": "Energy", "MPC": "Energy", "PSX": "Energy",
    # Financials
    "JPM": "Financials", "BAC": "Financials", "GS": "Financials",
    "MS": "Financials", "WFC": "Financials", "C": "Financials",
    "V": "Financials", "MA": "Financials", "AXP": "Financials",
    "BLK": "Financials", "SCHW": "Financials", "AMP": "Financials",
    "BRK.B": "Financials", "BRKB": "Financials", "BRKH": "Financials", "MRSH": "Financials",
    "ITIC": "Financials", "WTBA": "Financials", "XP": "Financials",
    # Healthcare
    "LLY": "Health Care", "JNJ": "Health Care", "ABBV": "Health Care",
    "TMO": "Health Care", "UNH": "Health Care", "MRK": "Health Care",
    "PFE": "Health Care", "ABT": "Health Care", "ISRG": "Health Care",
    "AMGN": "Health Care", "ASND": "Health Care", "KYTX": "Health Care",
    "KMDA": "Health Care", "RCEL": "Health Care", "CPHI": "Health Care",
    # Industrials
    "CAT": "Industrials", "GE": "Industrials", "RTX": "Industrials",
    "ETN": "Industrials", "HON": "Industrials", "DE": "Industrials",
    "UPS": "Industrials", "BA": "Industrials", "LMT": "Industrials",
    "GD": "Industrials", "WM": "Industrials", "TREX": "Industrials",
    "SRAD": "Industrials", "SANM": "Information Technology",
    "MSEX": "Utilities", "MDU": "Utilities",
    # Information Technology
    "AAPL": "Information Technology", "MSFT": "Information Technology",
    "NVDA": "Information Technology", "AMAT": "Information Technology",
    "MU": "Information Technology", "AVGO": "Information Technology",
    "AMD": "Information Technology", "ORCL": "Information Technology",
    "CRM": "Information Technology", "QCOM": "Information Technology",
    "INTC": "Information Technology", "CSCO": "Information Technology",
    "PLTR": "Information Technology", "ADBE": "Information Technology",
    "NOW": "Information Technology", "TXN": "Information Technology",
    "KLAC": "Information Technology", "LRCX": "Information Technology",
    "VEEE": "Information Technology", "LEDS": "Information Technology",
    "OPTX": "Information Technology", "NEOV": "Information Technology",
    # Materials
    "NEM": "Materials", "FCX": "Materials", "NUE": "Materials",
    "ECL": "Materials", "APD": "Materials", "EAF": "Materials",
    # Real Estate
    "AMH": "Real Estate", "PLD": "Real Estate", "O": "Real Estate",
    "SPG": "Real Estate", "WELL": "Real Estate", "DLR": "Real Estate",
    # Utilities
    "NEE": "Utilities", "SO": "Utilities", "DUK": "Utilities",
    "CEG": "Utilities", "AEP": "Utilities", "XEL": "Utilities",
    **_SYMBOL_SECTOR_OVERRIDES,
}


_INDUSTRY_ALIASES = {
    "energy": "Energy", "energy minerals": "Energy", "oil gas": "Energy",
    "oil and gas": "Energy", "basic materials": "Materials", "materials": "Materials",
    "non energy minerals": "Materials", "industrials": "Industrials",
    "capital goods": "Industrials", "producer manufacturing": "Industrials",
    "industrial services": "Industrials", "transportation": "Industrials",
    "consumer durables": "Consumer Discretionary", "consumer services": "Consumer Discretionary",
    "consumer discretionary": "Consumer Discretionary", "consumer cyclical": "Consumer Discretionary",
    "consumer non durables": "Consumer Staples", "consumer non cyclical": "Consumer Staples",
    "consumer staples": "Consumer Staples", "consumer defensive": "Consumer Staples",
    "health care": "Health Care", "healthcare": "Health Care", "health services": "Health Care", "health technology": "Health Care",
    "financials": "Financials", "financial": "Financials", "finance": "Financials",
    "financial services": "Financials",
    "industrial": "Industrials", "industrials": "Industrials",
    "information technology": "Information Technology", "technology": "Information Technology",
    "technology services": "Information Technology", "electronic technology": "Information Technology",
    "communication services": "Communication Services", "communications": "Communication Services",
    "telecommunications": "Communication Services", "utilities": "Utilities",
    "real estate": "Real Estate",
}

_CATEGORY_RULES = (
    ("Real Estate", ("real estate", "reit", "property management", "real estate development")),
    ("Utilities", ("electric utility", "water utility", "gas utility", "multi utilities", "power utility")),
    ("Health Care", ("health", "medical", "pharma", "biotech", "life science", "hospital", "healthcare")),
    ("Financials", ("bank", "insurance", "brokerage", "capital market", "investment service", "consumer finance", "financial service", "credit")),
    ("Communication Services", ("telecom", "wireless", "broadcast", "media", "entertainment", "publishing", "interactive media", "cable")),
    ("Information Technology", ("software", "semiconductor", "computer", "electronic equipment", "technology service", "information technology", "data processing")),
    ("Energy", ("oil", "petroleum", "coal", "drilling", "oilfield", "energy equipment", "energy mineral", "natural gas producer")),
    ("Materials", ("chemical", "metal", "mining", "mineral", "steel", "paper", "forest product", "packaging", "construction material")),
    ("Industrials", ("aerospace", "defense", "machinery", "electrical equipment", "construction engineering", "transportation", "airline", "railroad", "logistics", "industrial service", "producer manufacturing", "building product", "waste management")),
    ("Consumer Staples", ("food product", "food retail", "grocery", "supermarket", "beverage", "tobacco", "household product", "personal product", "consumer non durable", "consumer staple")),
    ("Consumer Discretionary", ("automobile", "auto manufacturer", "apparel", "footwear", "restaurant", "hotel", "leisure", "recreation", "homebuilder", "consumer durable", "specialty retail", "consumer service", "consumer discretionary")),
)


def _normalize_classification(value: Any) -> str:
    return " ".join("".join(char.lower() if char.isalnum() else " " for char in str(value or "")).split())


def classify_ibkr_sector(
    industry: Any,
    category: Any = "",
    subcategory: Any = "",
    *,
    symbol: Any = "",
) -> str | None:
    """Normalize IBKR's broad taxonomy into the 11 GICS sector labels.

    Detailed IBKR categories are checked before broad industries because values
    such as ``Industrial`` and ``Consumer, Non-cyclical`` span several GICS
    sectors. Unknown or ambiguous descriptions remain unclassified.
    """
    ticker = str(symbol or "").strip().upper()
    if ticker in _SYMBOL_SECTOR_OVERRIDES:
        return _SYMBOL_SECTOR_OVERRIDES[ticker]

    normalized_industry = _normalize_classification(industry)
    normalized_category = _normalize_classification(category)
    normalized_subcategory = _normalize_classification(subcategory)
    details = " ".join(value for value in (normalized_category, normalized_subcategory) if value)

    # IBKR's fine-grained taxonomy distinguishes these otherwise broad labels.
    if "commercial serv finance" in details or "commercial services finance" in details:
        return "Financials"
    if "cement" in details or "aggreg" in details:
        return "Materials"
    if "agriculture" in details or "food" in details:
        return "Consumer Staples"
    if "commercial services" in details or "rental auto equipment" in details:
        return "Industrials"
    if "building materials" in details:
        return "Industrials"  # building products; cement/aggregates were handled above
    if "electronic" in details or "laser" in details:
        return "Information Technology"

    if normalized_industry in _INDUSTRY_ALIASES:
        return _INDUSTRY_ALIASES[normalized_industry]
    if normalized_industry in GICS_SECTORS:
        return normalized_industry

    for sector, phrases in _CATEGORY_RULES:
        if any(phrase in details for phrase in phrases):
            return sector
    return None


def load_sector_cache(path: Path = SECTOR_CACHE_PATH) -> dict[str, dict[str, Any]]:
    """Read valid per-symbol broker records; a missing cache is an empty cache."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    records = payload.get("symbols", {}) if isinstance(payload, dict) else {}
    if not isinstance(records, dict):
        return {}
    return {
        str(symbol).strip().upper(): record
        for symbol, record in records.items()
        if str(symbol).strip() and isinstance(record, dict)
    }


def save_sector_cache(records: dict[str, dict[str, Any]], path: Path = SECTOR_CACHE_PATH) -> None:
    """Atomically persist the broker classification snapshot without partial JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "source": "IBKR ContractDetails",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "symbols": {symbol.upper(): record for symbol, record in sorted(records.items())},
    }
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temp_path, path)


def load_sector_classifications(path: Path = SECTOR_CACHE_PATH) -> dict[str, str]:
    """Load cached IBKR mappings over the reviewed offline fallback map."""
    result = dict(SECTOR_BY_SYMBOL)
    records = load_sector_cache(path)
    for symbol, record in records.items():
        sector = record.get("sector")
        if sector not in GICS_SECTORS:
            sector = classify_ibkr_sector(
                record.get("industry"),
                record.get("category"),
                record.get("subcategory"),
                symbol=symbol,
            )
        if sector in GICS_SECTORS:
            result[symbol] = sector
    return result


def format_company_name(value: Any) -> str:
    """Make IBKR's all-caps longName readable without changing stored metadata."""
    name = str(value or "").strip()
    if not name or not name.isupper():
        return name
    suffixes = {
        "INC": "Inc",
        "CORP": "Corp",
        "CORPORATION": "Corporation",
        "CO": "Co",
        "COMPANY": "Company",
        "LLC": "LLC",
        "LTD": "Ltd",
        "LIMITED": "Limited",
        "PLC": "PLC",
        "LLP": "LLP",
        "LP": "LP",
    }
    title_case_words = {"THE", "AND", "OF", "FOR", "TO", "IN", "ON"}
    display_words = []
    for word in name.split():
        bare = word.rstrip(".,;:")
        punctuation = word[len(bare):]
        if bare in suffixes:
            display = suffixes[bare]
        elif bare in title_case_words:
            display = bare.title()
        elif bare.isalpha() and len(bare) <= 3:
            display = bare
        elif any(not char.isalnum() for char in bare):
            # Hyphenated names (e.g. KIMBERLY-CLARK): title-case each alphabetic
            # segment so the whole name reads consistently, not just the suffixes.
            display = "-".join(segment.title() if segment.isalpha() else segment for segment in bare.split("-"))
        else:
            display = bare.title()
        display_words.append(display + punctuation)
    return " ".join(display_words)


def load_company_names(path: Path = SECTOR_CACHE_PATH) -> dict[str, str]:
    """Load readable non-empty company names from the local IBKR details cache."""
    return {
        symbol: format_company_name(record.get("company_name"))
        for symbol, record in load_sector_cache(path).items()
        if format_company_name(record.get("company_name"))
    }


def annotate_stock_sector_rows(
    rows: list[dict[str, Any]] | None,
    sector_by_symbol: dict[str, str] | None = None,
    company_name_by_symbol: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Copy screener rows with canonical sector and cached company-name labels."""
    mapping = load_sector_classifications() if sector_by_symbol is None else {
        str(symbol).strip().upper(): sector
        for symbol, sector in sector_by_symbol.items()
    }
    name_mapping = load_company_names() if company_name_by_symbol is None else {
        str(symbol).strip().upper(): str(name or "").strip()
        for symbol, name in company_name_by_symbol.items()
    }
    annotated = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("ticker") or row.get("symbol") or "").strip().upper()
        sector = mapping.get(symbol)
        if sector not in GICS_SECTORS:
            sector = "Unclassified"
        existing_name = row.get("company_name") or row.get("companyName")
        company_name = str(existing_name or name_mapping.get(symbol) or "").strip() or None
        annotated.append({**row, "sector": sector, "company_name": company_name})
    return annotated


_PERIOD_DAYS = {"7D": 7, "14D": 14, "21D": 21, "30D": 30}
_PERIOD_MONTHS = {"3M": 3, "6M": 6, "9M": 9, "1Y": 12, "2Y": 24}
_VALID_PERIODS = {"1D", "CUSTOM", "MTD", "YTD", *_PERIOD_DAYS, *_PERIOD_MONTHS}


def _bar_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def _shift_months(value: date, months: int) -> date:
    month_index = value.year * 12 + value.month - 1 - months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def calculate_daily_period_change(
    bars: list[dict[str, Any]],
    period: str = "1D",
    start_date: Any = None,
    end_date: Any = None,
) -> dict[str, Any]:
    """Calculate a close-to-close return from daily bars for one heatmap period.

    D/M/Y presets use calendar lookbacks. The baseline is the latest available
    close on or before the target date; 1D uses the previous available close.
    Custom compares the last available closes on/before the inclusive date bounds.
    """
    selected = str(period or "1D").strip().upper()
    if selected not in _VALID_PERIODS:
        raise ValueError(f"Unsupported heatmap period: {period}")
    custom_bounds = None
    if selected == "CUSTOM":
        start = _bar_date(start_date)
        end = _bar_date(end_date)
        if start is None or end is None:
            raise ValueError("Custom heatmap period requires start_date and end_date")
        if start >= end:
            raise ValueError("Custom heatmap start_date must be before end_date")
        custom_bounds = (start, end)

    dated: dict[date, float] = {}
    for row in bars:
        if not isinstance(row, dict):
            continue
        day = _bar_date(row.get("date"))
        raw_close = row.get("close")
        if raw_close is None:
            continue
        try:
            close = float(raw_close)
        except (TypeError, ValueError):
            continue
        if day is not None and isfinite(close) and close > 0:
            dated[day] = close
    series = sorted(dated.items())
    empty = {
        "change_pct": None,
        "last_price": None,
        "last_bar": None,
        "reference_price": None,
        "reference_bar": None,
    }
    if not series:
        return empty

    if selected == "CUSTOM":
        assert custom_bounds is not None
        start, end = custom_bounds
        end_candidates = [(day, close) for day, close in series if day <= end]
        start_candidates = [(day, close) for day, close in series if day <= start]
        finish = end_candidates[-1] if end_candidates else None
        reference = start_candidates[-1] if start_candidates else None
    else:
        finish = series[-1]
        if selected == "1D":
            reference = series[-2] if len(series) >= 2 else None
        else:
            if selected == "MTD":
                # Baseline = prior month's last close: anchor on the day
                # before the month starts so a same-month bar can't win.
                target = date(finish[0].year, finish[0].month, 1) - timedelta(days=1)
            elif selected == "YTD":
                target = date(finish[0].year, 1, 1) - timedelta(days=1)
            else:
                target = (
                    finish[0] - timedelta(days=_PERIOD_DAYS[selected])
                    if selected in _PERIOD_DAYS
                    else _shift_months(finish[0], _PERIOD_MONTHS[selected])
                )
            candidates = [(day, close) for day, close in series if day <= target]
            reference = candidates[-1] if candidates else None

    if finish is None:
        return empty
    finish_day, finish_close = finish
    result = {
        "change_pct": None,
        "last_price": finish_close,
        "last_bar": finish_day.isoformat(),
        "reference_price": None,
        "reference_bar": None,
    }
    if reference is not None:
        reference_day, reference_close = reference
        if reference_day < finish_day and reference_close > 0:
            result.update({
                "change_pct": (finish_close / reference_close - 1.0) * 100.0,
                "reference_price": reference_close,
                "reference_bar": reference_day.isoformat(),
            })
    return result


def build_market_heatmap(
    rows: list[dict[str, Any]],
    sector_by_symbol: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Group watchlist rows into the 11 standard sectors; preserve unknowns."""
    if sector_by_symbol is None:
        sector_by_symbol = SECTOR_BY_SYMBOL
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unclassified: list[dict[str, Any]] = []
    for source in rows:
        symbol = str(source.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        change_pct = source.get("change_pct")
        try:
            change_pct = float(change_pct) if change_pct is not None else None
        except (TypeError, ValueError):
            change_pct = None
        row = {
            "symbol": symbol,
            "change_pct": change_pct,
            "last_price": source.get("last_price"),
            "last_bar": source.get("last_bar"),
            "reference_price": source.get("reference_price"),
            "reference_bar": source.get("reference_bar"),
        }
        sector = sector_by_symbol.get(symbol)
        if sector not in GICS_SECTORS:
            unclassified.append(row)
        else:
            grouped[sector].append(row)

    def summarize(name: str, stocks: list[dict[str, Any]]) -> dict[str, Any]:
        valid = [row["change_pct"] for row in stocks if row["change_pct"] is not None]
        return {
            "sector": name,
            "change_pct": sum(valid) / len(valid) if valid else None,
            "gainers": sum(value > 0 for value in valid),
            "losers": sum(value < 0 for value in valid),
            "unchanged": sum(value == 0 for value in valid),
            "stocks": sorted(stocks, key=lambda row: row["symbol"]),
        }

    sectors = [summarize(name, grouped.get(name, [])) for name in GICS_SECTORS]
    classified_count = sum(len(item["stocks"]) for item in sectors)
    all_rows = [row for sector in sectors for row in sector["stocks"]] + unclassified
    valid_changes = [row["change_pct"] for row in all_rows if row["change_pct"] is not None]
    return {
        "sectors": sectors,
        "unclassified": summarize("Unclassified", unclassified),
        "summary": {
            "symbols": len(all_rows),
            "classified": classified_count,
            "unclassified": len(unclassified),
            "gainers": sum(value > 0 for value in valid_changes),
            "losers": sum(value < 0 for value in valid_changes),
            "unchanged": sum(value == 0 for value in valid_changes),
        },
        "as_of": max((str(row["last_bar"]) for row in all_rows if row["last_bar"]), default=None),
        "basis": "GICS 11-sector labels normalized from IBKR industry/category/subcategory where cached; Equal-weight average of saved daily-bar changes; equal-sized stock tiles.",
    }


TICKER_INDEX_WINDOWS = ("1D", "5D", "1M", "6M", "YTD", "1Y", "5Y", "ALL")
_TICKER_INDEX_MONTHS = {"1M": 1, "6M": 6, "1Y": 12, "5Y": 60}


def build_ticker_index_history(
    bars_by_symbol: dict[str, list[dict[str, Any]]] | None = None,
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Build a base-100, equal-weighted daily index from consecutive saved closes.

    A symbol contributes only when its close exists on the immediately prior
    observed market date and the current date. This prevents a stale/missing bar
    from being treated as a one-day return. The result is a local-universe proxy,
    not an official S&P 500 quote or constituent-weighted calculation.

    ``weights`` (symbol -> positive weight, e.g. market caps) switches the daily
    step to a weighted mean of returns; days without any weighted contributor
    fall back to the equal-weighted mean.
    """
    source = bars_by_symbol or {}
    weight_map: dict[str, float] = {}
    for raw_symbol, raw_weight in (weights or {}).items():
        symbol = str(raw_symbol or "").strip().upper()
        try:
            value = float(raw_weight)
        except (TypeError, ValueError):
            continue
        if symbol and isfinite(value) and value > 0:
            weight_map[symbol] = value
    symbols: set[str] = set()
    dated_by_symbol: dict[str, list[tuple[date, float]]] = {}
    all_dates: set[date] = set()

    for raw_symbol, bars in source.items():
        symbol = str(raw_symbol or "").strip().upper()
        if not symbol:
            continue
        symbols.add(symbol)
        dated: dict[date, float] = {}
        for row in bars or []:
            if not isinstance(row, dict):
                continue
            day = _bar_date(row.get("date"))
            raw_close = row.get("close")
            if raw_close is None:
                continue
            try:
                close = float(raw_close)
            except (TypeError, ValueError):
                continue
            if day is not None and isfinite(close) and close > 0:
                dated[day] = close
        if dated:
            series = sorted(dated.items())
            dated_by_symbol[symbol] = series
            all_dates.update(dated)

    ordered_dates = sorted(all_dates)
    date_positions = {day: position for position, day in enumerate(ordered_dates)}
    returns_by_date: dict[date, list[tuple[str, float]]] = defaultdict(list)
    contributing_symbols: set[str] = set()
    for symbol, series in dated_by_symbol.items():
        for (previous_day, previous_close), (day, close) in zip(series, series[1:]):
            if date_positions[day] != date_positions[previous_day] + 1:
                continue
            daily_return = close / previous_close - 1.0
            if not isfinite(daily_return):
                continue
            returns_by_date[day].append((symbol, daily_return))
            contributing_symbols.add(symbol)

    points: list[dict[str, Any]] = []
    if ordered_dates:
        index_value = 100.0
        points.append({
            "date": ordered_dates[0].isoformat(),
            "index_value": index_value,
            "day_change_pct": None,
            "advancers": 0,
            "decliners": 0,
            "unchanged": 0,
            "coverage": 0,
        })
        for day in sorted(returns_by_date):
            pairs = returns_by_date[day]
            if not pairs:
                continue
            daily_returns = [value for _, value in pairs]
            mean_return = sum(daily_returns) / len(daily_returns)
            step = mean_return
            if weight_map:
                weight_sum = 0.0
                weighted = 0.0
                for symbol, value in pairs:
                    weight = weight_map.get(symbol)
                    if weight:
                        weight_sum += weight
                        weighted += weight * value
                if weight_sum > 0:
                    step = weighted / weight_sum
            index_value *= 1.0 + step
            points.append({
                "date": day.isoformat(),
                "index_value": index_value,
                "day_change_pct": step * 100.0,
                "advancers": sum(value > 1e-12 for value in daily_returns),
                "decliners": sum(value < -1e-12 for value in daily_returns),
                "unchanged": sum(abs(value) <= 1e-12 for value in daily_returns),
                "coverage": len(daily_returns),
            })

    return {
        "points": points,
        "coverage": {
            "available_tickers": len(contributing_symbols),
            "total_tickers": len(symbols),
        },
        "as_of": points[-1]["date"] if points else None,
        "basis": (
            "Cap-weighted mean of daily returns from locally saved ticker closes "
            "(equal-weighted fallback on days without cap references); rebased to 100 "
            "at the first saved-bar date. Local proxy, not an official index quote."
            if weight_map else
            "Equal-weighted mean of daily returns from locally saved ticker closes; "
            "rebased to 100 at the first saved-bar date. Available-ticker proxy, "
            "not an official S&P 500 quote or constituent-weighted calculation."
        ),
    }


def build_daily_breadth(
    bars_by_symbol: dict[str, list[dict[str, Any]]] | None,
) -> dict[str, dict[str, int]]:
    """Per-date advancers/decliners across symbols over consecutive saved dates.

    Mirrors the contribution rule of :func:`build_ticker_index_history`: a
    symbol contributes to a date only when its close exists on that date and
    the immediately preceding observed market date. Used to attach universe
    breadth to the real-index chart without rebuilding the equal-weighted index.
    """
    dated_by_symbol: dict[str, list[tuple[date, float]]] = {}
    all_dates: set[date] = set()
    for raw_symbol, bars in (bars_by_symbol or {}).items():
        symbol = str(raw_symbol or "").strip().upper()
        if not symbol:
            continue
        dated: dict[date, float] = {}
        for row in bars or []:
            if not isinstance(row, dict):
                continue
            day = _bar_date(row.get("date"))
            raw_close = row.get("close")
            if raw_close is None:
                continue
            try:
                close = float(raw_close)
            except (TypeError, ValueError):
                continue
            if day is not None and isfinite(close) and close > 0:
                dated[day] = close
        if dated:
            series = sorted(dated.items())
            dated_by_symbol[symbol] = series
            all_dates.update(dated)

    ordered_dates = sorted(all_dates)
    date_positions = {day: position for position, day in enumerate(ordered_dates)}
    advancers: dict[date, int] = defaultdict(int)
    decliners: dict[date, int] = defaultdict(int)
    unchanged: dict[date, int] = defaultdict(int)
    coverage: dict[date, int] = defaultdict(int)
    for series in dated_by_symbol.values():
        for (previous_day, previous_close), (day, close) in zip(series, series[1:]):
            if date_positions[day] != date_positions[previous_day] + 1:
                continue
            daily_return = close / previous_close - 1.0
            if not isfinite(daily_return):
                continue
            coverage[day] += 1
            if daily_return > 1e-12:
                advancers[day] += 1
            elif daily_return < -1e-12:
                decliners[day] += 1
            else:
                unchanged[day] += 1

    return {
        day.isoformat(): {
            "advancers": advancers[day],
            "decliners": decliners[day],
            "unchanged": unchanged[day],
            "coverage": coverage[day],
        }
        for day in ordered_dates
        if coverage[day]
    }


def _ticker_index_window_start(points: list[dict[str, Any]], window: str) -> int:
    if not points:
        return 0
    if window == "ALL":
        return 0
    if window == "1D":
        return max(0, len(points) - 2)
    if window == "5D":
        return max(0, len(points) - 6)

    last_day = _bar_date(points[-1].get("date"))
    if last_day is None:
        return 0
    target = (
        date(last_day.year, 1, 1)
        if window == "YTD"
        else _shift_months(last_day, _TICKER_INDEX_MONTHS[window])
    )
    start_index = 0
    for position, point in enumerate(points):
        point_day = _bar_date(point.get("date"))
        if point_day is None or point_day > target:
            break
        start_index = position
    return start_index


def _downsample_ticker_index_points(
    points: list[dict[str, Any]], max_points: int = 500,
) -> list[dict[str, Any]]:
    """Keep endpoints and bucket extrema so long windows retain visible swings."""
    if len(points) <= max_points:
        return points
    max_points = max(3, int(max_points))
    interior_count = len(points) - 2
    bucket_count = max(1, (max_points - 2) // 2)
    selected = {0, len(points) - 1}
    for bucket in range(bucket_count):
        start = 1 + int(bucket * interior_count / bucket_count)
        end = 1 + int((bucket + 1) * interior_count / bucket_count)
        if end <= start:
            continue
        indexes = range(start, min(end, len(points) - 1))
        if not indexes:
            continue
        selected.add(min(indexes, key=lambda index: points[index]["index_value"]))
        selected.add(max(indexes, key=lambda index: points[index]["index_value"]))
    return [points[index] for index in sorted(selected)]


def select_ticker_index_window(
    history: dict[str, Any], window: str = "YTD", max_points: int = 500,
) -> dict[str, Any]:
    """Return a selected chart window plus exact performance for each preset."""
    selected = str(window or "YTD").strip().upper()
    if selected not in TICKER_INDEX_WINDOWS:
        raise ValueError(f"Unsupported ticker-index window: {window}")

    full_points = list(history.get("points") or [])
    ranges: dict[str, dict[str, Any]] = {}
    for option in TICKER_INDEX_WINDOWS:
        start_index = _ticker_index_window_start(full_points, option)
        start_point = full_points[start_index] if full_points else None
        end_point = full_points[-1] if full_points else None
        change_pct = None
        if (
            start_point is not None
            and end_point is not None
            and start_index < len(full_points) - 1
            and float(start_point.get("index_value") or 0) > 0
        ):
            change_pct = (
                float(end_point["index_value"]) / float(start_point["index_value"]) - 1.0
            ) * 100.0
        ranges[option] = {
            "change_pct": change_pct,
            "start_date": start_point.get("date") if start_point else None,
            "end_date": end_point.get("date") if end_point else None,
            "start_value": start_point.get("index_value") if start_point else None,
            "end_value": end_point.get("index_value") if end_point else None,
            "observations": max(0, len(full_points) - start_index) if full_points else 0,
        }

    start_index = _ticker_index_window_start(full_points, selected)
    selected_points = _downsample_ticker_index_points(full_points[start_index:], max_points)
    return {
        "window": selected,
        "points": selected_points,
        "summary": ranges[selected],
        "ranges": ranges,
        "coverage": dict(history.get("coverage") or {}),
        "as_of": history.get("as_of"),
        "basis": history.get("basis"),
    }
