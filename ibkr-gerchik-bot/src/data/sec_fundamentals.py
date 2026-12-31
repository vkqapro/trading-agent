"""SEC EDGAR XBRL fundamentals for the trading dashboard.

Free official source for US-listed company financial statements (10-K/10-Q
companyconcept facts). IBKR's own fundamentals feed (reqFundamentalData) is
entitlement-blocked (Error 10358) and deprecated upstream, so EDGAR XBRL is
the canonical source here. Facts are cached under runtime/sec_fundamentals/.

Not available from EDGAR XBRL (do not promise these in the UI): revenue by
business segment or country, employee counts, free-float percentages and
analyst estimates.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

RUNTIME_DIR = Path(__file__).resolve().parents[2] / "runtime"
CIK_MAP_PATH = RUNTIME_DIR / "sec_cik_map.json"
FUNDAMENTALS_DIR = RUNTIME_DIR / "sec_fundamentals"

# SEC's edge rejects UAs containing bare URLs (403); contact-style UA works.
# Set SEC_CONTACT_EMAIL in the environment for an identifiable automated client.
SEC_CONTACT_EMAIL = os.getenv("SEC_CONTACT_EMAIL", "").strip()
USER_AGENT = (
    f"TradingAgentBot research (ibkr-gerchik-bot; contact: {SEC_CONTACT_EMAIL})"
    if SEC_CONTACT_EMAIL
    else "TradingAgentBot research (ibkr-gerchik-bot; contact not configured)"
)
TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/{taxonomy}/{tag}.json"
CIK_MAP_TTL_SECONDS = 30 * 24 * 3600
FUNDAMENTALS_TTL_SECONDS = 7 * 24 * 3600
# Bump when CONCEPT_CHAINS or derived view fields change; caches with an older
# (or missing) schema are refetched instead of served stale.
SCHEMA_VERSION = 5
REQUEST_DELAY_SECONDS = 0.12
SEC_RETRY_ATTEMPTS = 4
SEC_RETRY_BACKOFF_SECONDS = 2.0
SEC_MIN_REQUEST_INTERVAL_SECONDS = 0.20
_SEC_REQUEST_LOCK = threading.Lock()
_SEC_LAST_REQUEST_AT = 0.0
ANNUAL_FORM_PREFIXES = ("10-K",)
QUARTERLY_FORM_PREFIXES = ("10-Q",)
ANNUAL_PERIOD = "FY"

# The trading universe keeps IBKR-safe alphanumeric symbols, while SEC's
# ticker map preserves share-class punctuation. Resolve these aliases here
# instead of silently dropping fundamentals for valid broker symbols.
SEC_TICKER_ALIASES = {
    "BRKB": "BRK-B",
    "BFB": "BF-B",
}


class SecEdgarError(RuntimeError):
    """SEC EDGAR request failed or returned unusable data."""


class SecEdgarNotFound(SecEdgarError):
    """EDGAR answered 404 for one concept tag: that tag is not filed, keep trying."""


# Metric key -> fallback chain of (taxonomy, tag); first non-empty result wins.
# Chains mirror the tag families companies actually file (ASU 2014-09 renamed
# revenue/cogs tags; older filers still use Revenues / SalesRevenueNet).
CONCEPT_CHAINS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "revenue": (
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
        ("us-gaap", "Revenues"),
        ("us-gaap", "SalesRevenueNet"),
    ),
    "cogs": (
        ("us-gaap", "CostOfRevenue"),
        ("us-gaap", "CostOfGoodsAndServicesSold"),
        ("us-gaap", "CostOfGoodsSold"),
        ("us-gaap", "CostOfProductsSold"),
    ),
    "gross_profit": (("us-gaap", "GrossProfit"),),
    "operating_income": (("us-gaap", "OperatingIncomeLoss"),),
    "rnd": (
        ("us-gaap", "ResearchAndDevelopmentExpense"),
        ("us-gaap", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
    ),
    "sga": (
        ("us-gaap", "SellingGeneralAndAdministrativeExpense"),
        ("us-gaap", "SellingGeneralAndMarketingExpense"),
        ("us-gaap", "SellingAndMarketingExpense"),
        ("us-gaap", "SellingAndDistributionExpense"),
        ("us-gaap", "GeneralAndAdministrativeExpense"),
    ),
    "net_income": (
        ("us-gaap", "NetIncomeLoss"),
        ("us-gaap", "ProfitLoss"),
    ),
    "eps_diluted": (
        ("us-gaap", "EarningsPerShareDiluted"),
        ("us-gaap", "EarningsPerShareBasicAndDiluted"),
    ),
    "eps_basic": (
        ("us-gaap", "EarningsPerShareBasic"),
        ("us-gaap", "EarningsPerShareBasicAndDiluted"),
    ),
    "dividends_per_share": (
        ("us-gaap", "CommonStockDividendsPerShareDeclared"),
        ("us-gaap", "CommonStockDividendsPerShareCashPaid"),
    ),
    "operating_cash_flow": (
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
    ),
    "capex": (
        ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
        ("us-gaap", "PaymentsToAcquireProductiveAssets"),
    ),
    "assets": (("us-gaap", "Assets"),),
    "liabilities": (("us-gaap", "Liabilities"),),
    "assets_current": (("us-gaap", "AssetsCurrent"),),
    "liabilities_current": (("us-gaap", "LiabilitiesCurrent"),),
    "long_term_debt": (
        ("us-gaap", "LongTermDebtNoncurrent"),
        ("us-gaap", "LongTermDebt"),
    ),
    "cash": (
        ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
        ("us-gaap", "CashCashEquivalentsAndShortTermInvestments"),
    ),
    "goodwill": (("us-gaap", "Goodwill"),),
    "stockholders_equity": (
        ("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
        ("us-gaap", "StockholdersEquity"),
    ),
    "intangible_assets": (
        ("us-gaap", "FiniteLivedIntangibleAssetsNet"),
        ("us-gaap", "IntangibleAssetsNetExcludingGoodwill"),
    ),
    "shares_outstanding": (("dei", "EntityCommonStockSharesOutstanding"),),
}

# Flow metrics summed across the last four quarterly filings for TTM figures.
TTM_FLOW_METRICS = (
    "revenue",
    "cogs",
    "gross_profit",
    "operating_income",
    "rnd",
    "sga",
    "net_income",
    "eps_diluted",
    "dividends_per_share",
    "operating_cash_flow",
    "capex",
)

# Flow metrics whose quarterly values are additive across durations, so YTD
# deltas recover exact quarter values. Per-share concepts are excluded:
# quarterly EPS/DPS do not sum linearly across share-count changes.
ADDITIVE_FLOW_KEYS = tuple(
    key for key in TTM_FLOW_METRICS if key not in ("eps_diluted", "dividends_per_share")
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age_seconds(iso_value: str) -> float:
    try:
        stamp = datetime.fromisoformat(iso_value)
    except ValueError:
        return float("inf")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds()


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    temp_path.replace(path)


def _get_json(url: str, timeout: float = 30.0) -> Any:
    global _SEC_LAST_REQUEST_AT
    for attempt in range(SEC_RETRY_ATTEMPTS):
        with _SEC_REQUEST_LOCK:
            now = time.monotonic()
            wait_for = SEC_MIN_REQUEST_INTERVAL_SECONDS - (now - _SEC_LAST_REQUEST_AT)
            if wait_for > 0:
                time.sleep(wait_for)
            _SEC_LAST_REQUEST_AT = time.monotonic()
        request = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise SecEdgarNotFound(f"404 for {url}") from exc
            if exc.code == 429 and attempt + 1 < SEC_RETRY_ATTEMPTS:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = max(float(retry_after or 0), SEC_RETRY_BACKOFF_SECONDS * (2**attempt))
                except ValueError:
                    delay = SEC_RETRY_BACKOFF_SECONDS * (2**attempt)
                time.sleep(delay)
                continue
            raise SecEdgarError(f"GET {url} failed: {exc}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            raise SecEdgarError(f"GET {url} failed: {exc}") from exc
    raise SecEdgarError(f"GET {url} failed after {SEC_RETRY_ATTEMPTS} attempts")


def load_cik_map(path: Optional[Path] = None, refresh: bool = False) -> Dict[str, Dict[str, str]]:
    """Ticker -> {cik, title} map cached from the official SEC tickers file."""
    cache_path = path or CIK_MAP_PATH
    if cache_path.exists() and not refresh:
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        built_at = str(payload.get("built_at") or "")
        if payload.get("tickers") and _age_seconds(built_at) < CIK_MAP_TTL_SECONDS:
            return dict(payload["tickers"])
    raw = _get_json(TICKER_MAP_URL)
    if not isinstance(raw, dict):
        raise SecEdgarError("unexpected SEC tickers file shape")
    tickers = {
        str(row.get("ticker") or "").upper(): {
            "cik": str(row.get("cik_str") or "").zfill(10),
            "title": str(row.get("title") or ""),
        }
        for row in raw.values()
        if isinstance(row, dict) and row.get("ticker")
    }
    _write_json(cache_path, {"built_at": _now_iso(), "tickers": tickers})
    return tickers


def resolve_cik(symbol: str, refresh: bool = False) -> Optional[Dict[str, str]]:
    normalized = str(symbol).upper().strip()
    sec_ticker = SEC_TICKER_ALIASES.get(normalized, normalized)
    return load_cik_map(refresh=refresh).get(sec_ticker)


def _dedupe_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the latest filing per (period end, fiscal period, duration start).

    10-Q filings carry both 3-month and YTD durations with the same end; they
    are distinct facts and must both survive (start disambiguates them)."""
    kept: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in rows:
        key = (row["end"], row["fp"], str(row.get("start") or ""))
        current = kept.get(key)
        if current is None or row["filed"] > current["filed"]:
            kept[key] = row
    return sorted(kept.values(), key=lambda item: (item["end"], item["fp"], item.get("start") or ""))


def normalize_concept_payload(payload: Any) -> Tuple[str, List[Dict[str, Any]], str]:
    """Normalize a companyconcept response to (unit, rows, entity_name)."""
    if not isinstance(payload, dict):
        return "", [], ""
    entity_name = str(payload.get("entityName") or "")
    units = payload.get("units") or {}
    best_unit, best_rows = "", []
    for unit, rows in units.items():
        if not isinstance(rows, list):
            continue
        normalized = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            form = str(row.get("form") or "")
            if not form.startswith(ANNUAL_FORM_PREFIXES + QUARTERLY_FORM_PREFIXES):
                continue
            end = str(row.get("end") or "")
            value = row.get("val")
            if not end or value is None:
                continue
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            normalized.append(
                {
                    "end": end,
                    "start": str(row.get("start") or ""),
                    "val": numeric,
                    "fy": row.get("fy"),
                    "fp": str(row.get("fp") or ""),
                    "form": form,
                    "filed": str(row.get("filed") or ""),
                }
            )
        if len(normalized) > len(best_rows):
            best_unit, best_rows = str(unit), normalized
    return best_unit, _dedupe_rows(best_rows), entity_name


def fetch_concept(cik: str, chain: Tuple[Tuple[str, str], ...]) -> Dict[str, Any]:
    """Walk a tag fallback chain; the tag with the most recent `end` wins.

    First-non-empty was wrong for filers that switched tag families mid-life:
    NVDA tags RevenueFromContractWithCustomerExcludingAssessedTax only through
    FY2022 and files current revenue under legacy `Revenues` (284 rows to
    2026-10) — first-hit froze the revenue series at 2022 while EPS (single
    tag) stayed current. Recency picks the still-filed tag; ties keep chain
    order. Tags are still NOT merged: one tag per metric, as settled."""
    best = None
    for order, (taxonomy, tag) in enumerate(chain):
        time.sleep(REQUEST_DELAY_SECONDS)
        try:
            unit, rows, entity_name = normalize_concept_payload(
                _get_json(CONCEPT_URL.format(cik=cik, taxonomy=taxonomy, tag=tag))
            )
        except SecEdgarNotFound:
            continue  # tag not filed for this company; try the next fallback
        if not rows:
            continue
        latest = max(str(r.get("end") or "") for r in rows)
        if best is None or latest > best[0] or (latest == best[0] and order < best[1]):
            best = (latest, order, {
                "taxonomy": taxonomy,
                "tag": tag,
                "unit": unit,
                "rows": rows,
                "entity_name": entity_name,
            })
    if best is None:
        return {"taxonomy": "", "tag": "", "unit": "", "rows": [], "entity_name": ""}
    return best[2]


def load_fundamentals(
    symbol: str,
    refresh: bool = False,
    cache_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Cached per-symbol XBRL facts; None when the symbol has no EDGAR data."""
    normalized = str(symbol).upper().strip()
    cache_path = (cache_dir or FUNDAMENTALS_DIR) / f"{normalized.replace('.', '_')}.json"
    if cache_path.exists() and not refresh:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cached = {}
        if (
            cached.get("schema", 1) >= SCHEMA_VERSION
            and cached.get("concepts")
            and _age_seconds(str(cached.get("fetched_at") or "")) < FUNDAMENTALS_TTL_SECONDS
        ):
            return cached
    entry = resolve_cik(symbol, refresh=refresh)
    if not entry:
        return None
    cik = str(entry.get("cik") or "")
    concepts: Dict[str, Dict[str, Any]] = {}
    entity_name = str(entry.get("title") or "")
    for key, chain in CONCEPT_CHAINS.items():
        fetched = fetch_concept(cik, chain)
        if fetched["rows"]:
            concepts[key] = {
                "taxonomy": fetched["taxonomy"],
                "tag": fetched["tag"],
                "unit": fetched["unit"],
                "rows": fetched["rows"],
            }
            entity_name = entity_name or fetched["entity_name"]
    if not concepts:
        return None
    payload = {
        "symbol": normalized,
        "cik": cik,
        "schema": SCHEMA_VERSION,
        "entity_name": entity_name,
        "fetched_at": _now_iso(),
        "source": "SEC EDGAR XBRL companyconcept",
        "concepts": concepts,
    }
    _write_json(cache_path, payload)
    return payload


def _duration_days(row: Dict[str, Any]) -> Optional[int]:
    """Duration of a fact in days; None for instant rows or bad dates."""
    start, end = str(row.get("start") or ""), str(row.get("end") or "")
    if not start or not end:
        return None
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days
    except ValueError:
        return None


def _span_days(row: Dict[str, Any]) -> int:
    days = _duration_days(row)
    return days if days is not None and days > 0 else 0


def _is_discrete_quarter(row: Dict[str, Any]) -> bool:
    """True for ~3-month duration rows (not 6/9-month YTD aggregates)."""
    days = _duration_days(row)
    return days is not None and 75 <= days <= 100


def _ytd_delta_quarters(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Quarter-sized segments derived from YTD cumulative durations.

    Filers differ in what they tag: some file discrete 3-month rows for every
    quarter, others file only cumulative durations sharing the fiscal-year
    start (90-day Q1, ~181-day H1, ~272-day 9M in 10-Qs, ~363-day FY in the
    10-K — Apple's cash flow is exactly this shape). Consecutive deltas within
    a start group recover exact discrete quarter values. Segments outside
    75-100 days (a lone H1 checkpoint, say) are not quarters and are skipped
    rather than guessed at.
    """
    by_start: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    for row in rows:
        days = _duration_days(row)
        if days is None or not (0 < days <= 400):
            continue
        start = str(row.get("start") or "")
        if not start:
            continue
        by_start.setdefault(start, []).append((days, row))
    out: List[Dict[str, Any]] = []
    for start, items in by_start.items():
        items.sort(key=lambda pair: (pair[0], str(pair[1].get("end") or "")))
        prev_days, prev_end, prev_val = 0, start, 0.0
        for days, row in items:
            seg_days = days - prev_days
            if 75 <= seg_days <= 100:
                out.append({**row, "start": prev_end, "val": row["val"] - prev_val, "derived": True})
            prev_days, prev_end, prev_val = days, str(row["end"]), row["val"]
    return out


def _annual_rows(blob: Dict[str, Any]) -> List[Dict[str, Any]]:
    # dei cover-page tags (shares outstanding) carry filing/cover dates as
    # "end", not period ends; they must never enter the period series.
    if blob.get("taxonomy") == "dei":
        return []
    return [
        row for row in blob.get("rows", [])
        if row["form"].startswith(ANNUAL_FORM_PREFIXES) and row["fp"] == ANNUAL_PERIOD
        and _spans_annual_period(row)
    ]


def _spans_annual_period(row: Dict[str, Any]) -> bool:
    """True for instant rows (no start) and for duration rows spanning ~a year.

    EDGAR carries stub rows tagged 10-K/FY with quarter-long durations (NVDA
    eps/net_income end 2019-04-28 start 2019-01-28): form+fp alone let them
    leak partial-period values into the annual series. Transition-period years
    (~18 months) stay; quarter stubs go."""
    start = row.get("start") or ""
    if not start:
        return True
    try:
        days = (date.fromisoformat(row["end"]) - date.fromisoformat(start)).days
    except ValueError:
        return True
    return days >= 270


def _fy_end_month(annual: List[Dict[str, Any]]) -> Optional[int]:
    """Modal month of the 10-K period ends — the company's fiscal year-end month.

    Fiscal-quarter labels need each filer's fiscal calendar, and EDGAR's
    per-row fp/fy metadata is unreliable for it: prior-fiscal-year-end
    comparative columns inherit the *later* filing's period (Accenture's
    Aug-31 balance sheet appears in every following 10-Q tagged fp=Q1).
    The 10-K end dates are unambiguous — every fiscal year ends in the
    same month (Accenture August, Apple late September, most others
    December)."""
    months = [int(str(row["fy_end"])[5:7]) for row in annual if row.get("fy_end")]
    if not months:
        return None
    return max(set(months), key=months.count)


def _fiscal_q_and_y(fy_end: str, fy_month: int) -> Tuple[Optional[int], Optional[int]]:
    """(fiscal quarter 1-4, fiscal year) for a period ending on `fy_end`.

    Fiscal years are named after the calendar year they end in (Accenture
    FY2025 ends 2025-08-31). A period ending in month m falls in the fiscal
    year ending in month `fy_month` of `end.year` when m <= fy_month, else of
    `end.year + 1`. Month-level resolution is exact for quarter ends: 52/53-
    week year ends (Apple late September, NVDA late January) land in the same
    calendar month as the convention."""
    try:
        end = date.fromisoformat(str(fy_end))
    except ValueError:
        return None, None
    quarter = ((end.month - fy_month - 1) % 12) // 3 + 1
    fiscal_year = end.year if end.month <= fy_month else end.year + 1
    return quarter, fiscal_year


def _safe_div(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None:
        return None
    if not denominator:
        return None
    return numerator / denominator


def _tangible_book(row: Dict[str, Any]) -> Optional[float]:
    """Tangible book = equity − goodwill − intangibles.

    Untagged goodwill/intangibles count as zero (companies without them are
    common; e.g. AAPL stopped tagging Goodwill after FY2017)."""
    equity = row.get("equity")
    if equity is None:
        return None
    return equity - (row.get("goodwill") or 0.0) - (row.get("intangible_assets") or 0.0)


def _equity_and_liabilities(row: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], bool]:
    """(equity, liabilities, liabilities_derived).

    Primary path: equity = assets − liabilities. Some filers never tag the
    aggregate Liabilities concept (e.g. ADI gets a 404 on EDGAR); there we take
    equity from StockholdersEquity and derive liabilities = assets − equity."""
    assets, liabilities, se = row.get("assets"), row.get("liabilities"), row.get("stockholders_equity")
    if assets is not None and liabilities is not None:
        return assets - liabilities, liabilities, False
    if assets is not None and se is not None:
        return se, assets - se, True
    if se is not None:
        return se, None, False
    return None, None, False


# Per-share concepts whose as-filed values change basis on a stock split.
PER_SHARE_KEYS = ("eps_diluted", "eps_basic", "dividends_per_share")


def _normalize_per_share(concepts: Dict[str, Any]) -> Dict[str, Any]:
    """Rescale as-filed per-share values to the current share basis.

    EDGAR's companyconcept feed keeps per-share rows as filed; rows from
    filings before a stock split stay on the pre-split basis while later rows
    (and the dei cover share count) move to the post-split basis (e.g. APH
    2:1 in Oct 2026). Summing them raw mixes scales and halves P/E-type
    metrics. Each row is scaled by the dei cover share count reported at its
    filing date divided by the latest cover count."""
    shares_blob = concepts.get("shares_outstanding")
    if not isinstance(shares_blob, dict):
        return concepts
    covers = sorted(_dedupe_rows(shares_blob.get("rows", [])), key=lambda r: str(r.get("filed") or ""))
    if not covers:
        return concepts
    current = covers[-1]["val"]
    if not current:
        return concepts
    out = dict(concepts)
    for key in PER_SHARE_KEYS:
        blob = concepts.get(key)
        if not isinstance(blob, dict) or not blob.get("rows"):
            continue
        scaled = []
        for row in blob["rows"]:
            filed = str(row.get("filed") or "")
            basis = covers[0]["val"]
            for cover in covers:
                if str(cover.get("filed") or "") <= filed:
                    basis = cover["val"]
                else:
                    break
            scaled.append({**row, "val": row["val"] * (basis / current)})
        out[key] = {**blob, "rows": scaled, "normalized": True}
    return out


def build_view(payload: Dict[str, Any], price: Optional[float] = None) -> Dict[str, Any]:
    """Shape cached facts into annual/quarterly series plus derived ratios."""
    concepts = _normalize_per_share(payload.get("concepts") or {})
    years: Dict[str, Dict[str, Any]] = {}
    for key, blob in concepts.items():
        for row in _annual_rows(blob):
            slot = years.setdefault(row["end"], {"fy_end": row["end"], "fiscal_year": row.get("fy")})
            slot[key] = row["val"]
    annual = [years[end] for end in sorted(years)]
    for row in annual:
        revenue = row.get("revenue")
        row["gross_margin"] = _safe_div(row.get("gross_profit"), revenue)
        row["operating_margin"] = _safe_div(row.get("operating_income"), revenue)
        row["net_margin"] = _safe_div(row.get("net_income"), revenue)
        ocf, capex = row.get("operating_cash_flow"), row.get("capex")
        row["free_cash_flow"] = None if ocf is None or capex is None else ocf - capex
        equity, liab, derived = _equity_and_liabilities(row)
        if derived:
            row["liabilities"] = liab
        row["equity"] = equity
        row["tangible_book"] = _tangible_book(row)
        row["return_on_equity"] = _safe_div(row.get("net_income"), equity)
        row["payout_ratio"] = _safe_div(row.get("dividends_per_share"), row.get("eps_diluted"))

    # Discrete quarterly display series: 10-Q rows only. YTD durations are
    # skipped (same end, longer start); instant point-in-time rows carry no
    # duration start and are kept so the balance sheet shows per quarter.
    qslots: Dict[str, Dict[str, Any]] = {}
    for key, blob in concepts.items():
        if not isinstance(blob, dict) or blob.get("taxonomy") == "dei":
            continue
        for row in blob.get("rows", []):
            if not row["form"].startswith(QUARTERLY_FORM_PREFIXES):
                continue
            start = str(row.get("start") or "")
            if start and not _is_discrete_quarter(row):
                continue
            slot = qslots.setdefault(row["end"], {"fy_end": row["end"], "fp": row.get("fp") or ""})
            slot[key] = row["val"]
    quarters = [qslots[end] for end in sorted(qslots)]
    # True fiscal quarter/year per slot. The slot's EDGAR fp is unreliable
    # (prior-fiscal-year-end comparative columns inherit the later filing's
    # fp=Q1), so derive labels from the company's 10-K end month instead.
    fy_month = _fy_end_month(annual)
    if fy_month:
        for row in quarters:
            quarter, fiscal_year = _fiscal_q_and_y(str(row.get("fy_end") or ""), fy_month)
            row["fq"], row["fy"] = quarter, fiscal_year
    # Flow-gap fill: filers that tag only cumulative (YTD) durations for some
    # flow concepts (Apple files no discrete Q2/Q3 cash flow) would otherwise
    # show empty quarters. Derive the missing quarter values from YTD deltas;
    # tagged discrete rows always win, and quarter ends without a 10-Q slot
    # are not invented (fiscal Q4 lives in the 10-K annual series).
    derived_flow: Dict[str, Dict[str, float]] = {}
    for key in ADDITIVE_FLOW_KEYS:
        blob = concepts.get(key)
        if not isinstance(blob, dict):
            continue
        segs = _ytd_delta_quarters(blob.get("rows", []))
        if segs:
            derived_flow[key] = {str(seg["end"]): seg["val"] for seg in segs}
    for end, slot in qslots.items():
        for key, by_end_vals in derived_flow.items():
            value = by_end_vals.get(end)
            if value is not None and slot.get(key) is None:
                slot[key] = value
    for row in quarters:
        revenue = row.get("revenue")
        row["gross_margin"] = _safe_div(row.get("gross_profit"), revenue)
        row["operating_margin"] = _safe_div(row.get("operating_income"), revenue)
        row["net_margin"] = _safe_div(row.get("net_income"), revenue)
        ocf, capex = row.get("operating_cash_flow"), row.get("capex")
        row["free_cash_flow"] = None if ocf is None or capex is None else ocf - capex
        equity, liab, derived = _equity_and_liabilities(row)
        if derived:
            row["liabilities"] = liab
        row["equity"] = equity
        row["tangible_book"] = _tangible_book(row)
        row["payout_ratio"] = _safe_div(row.get("dividends_per_share"), row.get("eps_diluted"))

    # TTM per concept: quarter segments tiling the timeline — tagged discrete
    # 10-Q quarters, plus YTD-delta derived quarters (filers that tag only
    # cumulative durations, e.g. Apple cash flow), plus a synthetic Q2-Q4 lump
    # for fiscal years still lacking coverage. The window walks segments
    # backwards until ~360 days are covered. The old "sum the last four rows
    # by end" double-counted whenever discrete rows existed only once per
    # fiscal year: it picked Q1 + synth-lump + Q1 + synth-lump = two years.
    point_in_time = ("assets", "liabilities", "assets_current", "liabilities_current", "long_term_debt", "cash", "goodwill", "intangible_assets", "stockholders_equity")
    ttm: Dict[str, Any] = {"as_of": None, "method": "latest_annual"}
    latest_annual = annual[-1] if annual else {}
    for key, blob in concepts.items():
        if not isinstance(blob, dict) or blob.get("taxonomy") == "dei":
            continue
        q_rows = [row for row in blob.get("rows", []) if row["form"].startswith(QUARTERLY_FORM_PREFIXES)]
        discrete = [row for row in q_rows if _is_discrete_quarter(row)]
        by_end: Dict[str, float] = {}
        for row in q_rows + _annual_rows(blob):
            by_end[row["end"]] = row["val"]
        ends = sorted(by_end)
        if key in TTM_FLOW_METRICS:
            segments: Dict[str, Dict[str, Any]] = {}
            for row in discrete:
                segments[row["end"]] = row
            if key in ADDITIVE_FLOW_KEYS:
                for row in _ytd_delta_quarters(blob.get("rows", [])):
                    segments.setdefault(row["end"], row)
            # Declared DPS is not a synthesizable flow: the annual declared
            # figure does not equal the sum of tagged quarterly dividends, so
            # a synthetic Q4 would inject nonsense. TTM DPS = last four
            # discrete quarterly declarations instead.
            if key != "dividends_per_share":
                for annual_row in _annual_rows(blob):
                    if annual_row["end"] in segments:
                        continue  # a derived Q4 from the 10-K checkpoint already tiles this year
                    in_year = [
                        seg for seg in segments.values()
                        if str(seg.get("start") or "") >= str(annual_row.get("start") or "") and seg["end"] <= annual_row["end"]
                    ]
                    if in_year and len(in_year) < 4:
                        segments[annual_row["end"]] = {
                            "end": annual_row["end"],
                            "start": max(str(seg["end"]) for seg in in_year),
                            "val": annual_row["val"] - sum(seg["val"] for seg in in_year),
                            "synthetic": True,
                        }
            picked: List[Dict[str, Any]] = []
            covered = 0
            lower: Optional[str] = None  # oldest boundary covered so far
            for seg in sorted(segments.values(), key=lambda item: str(item["end"]), reverse=True):
                seg_start = str(seg.get("start") or "")
                if lower is not None and seg_start and str(seg["end"]) > lower:
                    continue  # would overlap an already-covered newer segment
                picked.append(seg)
                covered += _span_days(seg)
                if seg_start and (lower is None or seg_start < lower):
                    lower = seg_start
                if covered >= 360:
                    break  # trailing twelve months tiled (52/53-week years run 364-366 days)
            if picked:
                ttm[key] = sum(seg["val"] for seg in picked)
                ttm["as_of"] = max(str(ttm["as_of"] or ""), max(str(seg["end"]) for seg in picked))
                ttm["method"] = "rolling_four_quarters"
            elif latest_annual.get(key) is not None:
                ttm[key] = latest_annual[key]
            else:
                ttm[key] = None
        elif key in point_in_time:
            ttm[key] = by_end[ends[-1]] if ends else latest_annual.get(key)
    if ttm.get("liabilities") is None and ttm.get("assets") is not None and ttm.get("stockholders_equity") is not None:
        ttm["liabilities"] = ttm["assets"] - ttm["stockholders_equity"]

    shares = None
    share_blob = concepts.get("shares_outstanding")
    if share_blob:
        share_rows = _dedupe_rows(share_blob.get("rows", []))
        if share_rows:
            shares = share_rows[-1]["val"]
    market_cap = None if price is None or shares is None else price * shares
    eps_ttm = ttm.get("eps_diluted")
    equity_latest = latest_annual.get("equity")
    if equity_latest is None and ttm.get("assets") is not None and ttm.get("liabilities") is not None:
        equity_latest = ttm["assets"] - ttm["liabilities"]
    if equity_latest is None and ttm.get("stockholders_equity") is not None:
        equity_latest = ttm["stockholders_equity"]
    tangible_book = latest_annual.get("tangible_book")
    if tangible_book is None and equity_latest is not None:
        tangible_book = equity_latest - (ttm.get("goodwill") or 0.0) - (ttm.get("intangible_assets") or 0.0)
    ratios = {
        "price": price,
        "shares_outstanding": shares,
        "market_cap": market_cap,
        "pe": _safe_div(price, eps_ttm) if eps_ttm and eps_ttm > 0 else None,
        "ps": _safe_div(market_cap, ttm.get("revenue")),
        "pb": _safe_div(market_cap, equity_latest),
        "dividend_yield": _safe_div(ttm.get("dividends_per_share"), price),
        "payout_ttm": _safe_div(ttm.get("dividends_per_share"), eps_ttm) if eps_ttm and eps_ttm > 0 else None,
        "equity_latest": equity_latest,
        "tangible_book": tangible_book,
        "tangible_book_per_share": _safe_div(tangible_book, shares),
    }
    return {
        "symbol": payload.get("symbol"),
        "entity_name": payload.get("entity_name"),
        "cik": payload.get("cik"),
        "source": payload.get("source"),
        "fetched_at": payload.get("fetched_at"),
        "years": annual,
        "quarters": quarters,
        "ttm": ttm,
        "ratios": ratios,
        "unavailable_from_edgar": [
            "revenue by business segment",
            "revenue by country",
            "employee count",
            "free float percentage",
            "analyst estimates",
        ],
    }