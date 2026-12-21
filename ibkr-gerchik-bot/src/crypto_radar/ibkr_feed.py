"""Read-only IBKR crypto contract and candle adapter.

The caller owns the already connected, read-only broker session. Contract IDs
and venues remain part of each instrument key; no OKX symbols or bars are used.
"""
from __future__ import annotations

from typing import Any

import pandas as pd


def instrument_key(contract: dict[str, Any]) -> str:
    symbol = str(contract.get("symbol") or "").strip().upper()
    currency = str(contract.get("currency") or "").strip().upper()
    provider = str(contract.get("provider") or "").strip().upper()
    con_id = int(contract.get("conId") or 0)
    if not symbol or currency != "USD" or not provider or con_id <= 0 or str(contract.get("secType") or "").upper() != "CRYPTO":
        raise ValueError("IBKR crypto contract identity is incomplete")
    return f"{symbol}-{currency}@{provider}:{con_id}"


def discover_contracts(broker: Any) -> dict[str, dict[str, Any]]:
    """Discover unique IBKR crypto instruments; preserve provider and conId."""
    instruments: dict[str, dict[str, Any]] = {}
    for item in broker.discover_crypto_contracts():
        key = instrument_key(item)
        # Symbol discovery and historical data do not establish paper-order permission.
        normalized = {**item, "accountQualified": False, "qualificationStatus": "DISCOVERED_NOT_VERIFIED_FOR_ORDER"}
        if key in instruments and instruments[key] != normalized:
            raise ValueError("Conflicting IBKR crypto contract identities")
        instruments[key] = normalized
    return instruments


def load_bars(broker: Any, contract: dict[str, Any], timeframe: str) -> pd.DataFrame:
    """Return only IBKR bars with the fields the production screener needs."""
    instrument_key(contract)
    frame = broker.get_crypto_historical_bars(contract, timeframe)
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    required = {"date", "open", "high", "low", "close", "volume"}
    if not required.issubset(frame.columns):
        raise ValueError("IBKR crypto bars are missing required OHLCV fields")
    return frame.copy()


def scan_with_ibkr(broker: Any, params: Any) -> dict[str, Any]:
    """Run the existing strategy screener on a discovered IBKR crypto universe."""
    from dashboard_react.market_screener import run_market_screener

    if str(params.asset_class).lower() != "crypto":
        raise ValueError("IBKR crypto feed requires crypto screener parameters")
    contracts = discover_contracts(broker)
    if not contracts:
        raise ValueError("No IBKR crypto contracts were returned by the connected account")
    frames: dict[str, pd.DataFrame] = {}
    errors: dict[str, str] = {}
    for key, contract in contracts.items():
        try:
            frames[key] = load_bars(broker, contract, params.timeframe)
            if frames[key].empty:
                errors[key] = "IBKR returned no historical bars"
        except Exception as exc:
            errors[key] = f"IBKR historical data unavailable ({type(exc).__name__})"
            frames[key] = pd.DataFrame()
    if all(frame.empty for frame in frames.values()):
        raise ValueError("IBKR returned no crypto historical data for the discovered universe")
    result = run_market_screener(symbols=sorted(contracts), bars_loader=lambda symbol, _: frames[symbol],
                                 watchlist={}, params=params)
    for section in ("signals", "rejected", "near_misses"):
        for row in result.get(section, []):
            contract = contracts.get(row.get("ticker"))
            if contract:
                row["ibkr_contract"] = {key: contract.get(key) for key in ("conId", "symbol", "currency", "secType", "provider")}
                row["market_data_source"] = "IBKR"
    result.update(market_data_source="IBKR", broker_contracts=contracts, data_errors=errors,
                  ready_count=sum(str(row.get("status") or "").upper() == "READY" for row in result.get("signals", [])),
                  orders_submitted=0)
    return result
