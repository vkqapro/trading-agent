"""Real S&P 500 index history from IBKR (SPX, IND/CBOE) with a local JSON cache.

Architecture note: the dashboard API never connects to IBKR directly. The
market-data collector (and ``scripts/refresh_sp500_index.py``) refresh this
cache; the dashboard endpoint only reads it and serves the cached index level
with an explicit staleness flag.
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.config import LOGGER

ET = ZoneInfo("America/New_York")

SP500_INDEX_CACHE_PATH = (
    Path(__file__).resolve().parents[2] / "runtime" / "sp500_index_history.json"
)
# Verified 2026-12-23 via IBKR qualifyContracts: SPX IND/CBOE -> conId 416904.
# Daily closes matched the published S&P 500 quote to the cent (7378.44).
SP500_INDEX_CONTRACT = {"symbol": "SPX", "secType": "IND", "exchange": "CBOE", "currency": "USD"}
SP500_INDEX_CON_ID = 416904
SP500_INDEX_DURATION = "10 Y"
SP500_INDEX_CLIENT_ID = 92  # dedicated read-only id; override with IBKR_SP500_INDEX_CLIENT_ID


def _bar_day(value: Any) -> str | None:
    """Normalize IBKR/ISO bar dates to YYYY-MM-DD without pandas."""
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-":
        return text[:10]
    digits = text[:8]
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return None


def load_sp500_index_cache(path: Path = SP500_INDEX_CACHE_PATH) -> dict[str, Any] | None:
    """Load the cached index history; return None when missing or unreadable."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("bars"), list):
        return None
    bars = [
        {"date": day, "close": float(row["close"])}
        for row in payload["bars"]
        if isinstance(row, dict)
        and (day := _bar_day(row.get("date"))) is not None
        and _positive_float(row.get("close")) is not None
    ]
    if not bars:
        return None
    bars.sort(key=lambda row: row["date"])
    payload = dict(payload)
    payload["bars"] = bars
    payload["last_bar"] = bars[-1]["date"]
    return payload


def _positive_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _cache_is_fresh(cache: dict[str, Any], now_et: datetime, max_age_hours: float) -> bool:
    if not cache or not cache.get("bars"):
        return False
    fetched_raw = str(cache.get("fetched_at") or "")
    try:
        fetched = datetime.fromisoformat(fetched_raw)
    except ValueError:
        return False
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - fetched).total_seconds() / 3600.0
    today = now_et.date().isoformat()
    # Refresh when today's session bar is missing or the cache aged past the TTL.
    return str(cache.get("last_bar")) == today and age_hours < max_age_hours


def _fetch_sp500_bars(broker: Any) -> list[dict[str, Any]]:
    from ib_insync import Contract

    contract = Contract(**SP500_INDEX_CONTRACT)
    qualified = broker.ib.qualifyContracts(contract)
    if not qualified:
        raise RuntimeError("SPX index contract did not qualify on IBKR")
    qualified_contract = qualified[0]
    if int(getattr(qualified_contract, "conId", 0) or 0) != SP500_INDEX_CON_ID:
        raise RuntimeError(
            f"Unexpected SPX conId {getattr(qualified_contract, 'conId', None)}; "
            f"expected {SP500_INDEX_CON_ID}"
        )
    bars = broker.ib.reqHistoricalData(
        qualified_contract,
        endDateTime="",
        durationStr=SP500_INDEX_DURATION,
        barSizeSetting="1 day",
        whatToShow="TRADES",
        useRTH=True,
        formatDate=1,
    )
    rows: list[dict[str, Any]] = []
    for bar in bars or []:
        day = _bar_day(getattr(bar, "date", None))
        close = _positive_float(getattr(bar, "close", None))
        if day is None or close is None:
            continue
        rows.append({"date": day, "close": close})
    if not rows:
        raise RuntimeError("IBKR returned no SPX daily bars")
    rows.sort(key=lambda row: row["date"])
    return rows


def refresh_sp500_index_cache(
    broker: Any | None = None,
    *,
    path: Path = SP500_INDEX_CACHE_PATH,
    max_age_hours: float = 2.0,
    force: bool = False,
    now_provider: Any | None = None,
) -> dict[str, Any]:
    """Fetch fresh SPX history and rewrite the cache.

    With ``broker`` supplied (collector hook) the existing IBKR session is
    reused; without one a dedicated read-only client connects and disconnects.
    Returns ``{"status": "fresh"|"refreshed", "cache": ..., "path": ...}``.
    """
    now_et = (now_provider or (lambda: datetime.now(ET)))()
    existing = load_sp500_index_cache(path)
    if existing and not force and _cache_is_fresh(existing, now_et, max_age_hours):
        return {"status": "fresh", "cache": existing, "path": str(path)}

    owns_broker = broker is None
    if owns_broker:
        from src.brokers.ibkr import IBKRClient

        broker = IBKRClient()
        client_id = int(os.getenv("IBKR_SP500_INDEX_CLIENT_ID", str(SP500_INDEX_CLIENT_ID)) or SP500_INDEX_CLIENT_ID)
        broker.config = replace(
            broker.config, client_id=client_id, reconnect_retries=1, reconnect_delay_seconds=0
        )
        broker.connect()
    try:
        bars = _fetch_sp500_bars(broker)
    finally:
        if owns_broker:
            try:
                broker.disconnect()
            except Exception:  # noqa: BLE001 - cleanup must not mask the refresh result
                pass

    payload = {
        "schema_version": 1,
        "source": "ibkr_spx",
        "contract": dict(SP500_INDEX_CONTRACT),
        "con_id": SP500_INDEX_CON_ID,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "last_bar": bars[-1]["date"],
        "bars": bars,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temp_path, path)
    LOGGER.info("SPX index cache refreshed: %s bars, last %s", len(bars), bars[-1]["date"])
    return {"status": "refreshed", "cache": payload, "path": str(path)}


def build_sp500_index_history(
    cache: dict[str, Any] | None,
    *,
    breadth_by_date: dict[str, dict[str, Any]] | None = None,
    total_tickers: int = 0,
) -> dict[str, Any]:
    """Shape cached SPX closes into the ticker-index history payload contract.

    ``index_value`` is the real index level (not rebased). Breadth counts come
    from the caller (equal-weighted local universe) and are labeled as such;
    they are not S&P 500 constituent breadth.
    """
    bars = list((cache or {}).get("bars") or [])
    breadth = breadth_by_date or {}
    points: list[dict[str, Any]] = []
    previous_close: float | None = None
    for row in bars:
        day = str(row.get("date"))
        close = float(row.get("close"))
        day_change_pct = (
            None
            if previous_close is None or previous_close <= 0
            else (close / previous_close - 1.0) * 100.0
        )
        day_breadth = breadth.get(day) or {}
        points.append({
            "date": day,
            "index_value": close,
            "day_change_pct": day_change_pct,
            "advancers": int(day_breadth.get("advancers") or 0),
            "decliners": int(day_breadth.get("decliners") or 0),
            "unchanged": int(day_breadth.get("unchanged") or 0),
            "coverage": int(day_breadth.get("coverage") or 0),
        })
        previous_close = close

    last_coverage = int(points[-1]["coverage"]) if points else 0
    return {
        "points": points,
        "coverage": {
            "available_tickers": last_coverage,
            "total_tickers": int(total_tickers or 0),
        },
        "as_of": points[-1]["date"] if points else None,
        "basis": (
            "Real S&P 500 index level (daily closes) from IBKR contract SPX "
            "(IND, CBOE, conId 416904). Breadth counts are computed from the "
            "equal-weighted local universe of saved daily bars, not from S&P "
            "500 constituents."
        ),
    }