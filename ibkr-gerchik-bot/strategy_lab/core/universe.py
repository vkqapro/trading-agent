"""Capability-gated, provenance-preserving universe resolution."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

def load_stock_symbols() -> list[str]:
    return ["SPY", "AAPL", "MSFT", "NVDA", "AMD", "AMAT"]

def normalize_stock_symbol(value: str) -> str:
    symbol = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol):
        raise ValueError("invalid stock symbol")
    return symbol
from .models import ResolvedContract, StrategyLabError


class UniverseProvider:
    source_id: str
    classification: str

    def capabilities(self) -> dict[str, Any]:
        raise NotImplementedError

    def resolve(self, request: dict[str, Any]) -> tuple[list[ResolvedContract], list[dict[str, str]]]:
        raise NotImplementedError


def _contract(symbol: str, source_id: str, classification: str, con_id: int | None = None) -> ResolvedContract:
    return ResolvedContract(contract_id=f"STK:SMART:USD:{symbol}", symbol=symbol, con_id=con_id,
                            source_id=source_id, classification=classification)


class LocalUniverseProvider(UniverseProvider):
    source_id = "LOCAL_UNIVERSE"
    classification = "LOCAL_UNIVERSE"

    def capabilities(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "available": True, "classification": self.classification,
                "message": "Maintained local stock universe; membership is current, not point-in-time."}

    def resolve(self, request: dict[str, Any]) -> tuple[list[ResolvedContract], list[dict[str, str]]]:
        return [_contract(symbol, self.source_id, self.classification) for symbol in load_stock_symbols()], []


class ManualUniverseProvider(UniverseProvider):
    source_id = "CUSTOM"
    classification = "CUSTOM"

    def capabilities(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "available": True, "classification": self.classification,
                "message": "US-stock symbols and optional SYMBOL:conId inputs."}

    def resolve(self, request: dict[str, Any]) -> tuple[list[ResolvedContract], list[dict[str, str]]]:
        raw = str(request.get("symbols") or "")
        tokens = [item for item in re.split(r"[\s,;]+", raw.strip()) if item]
        resolved: list[ResolvedContract] = []
        errors: list[dict[str, str]] = []
        seen: set[str] = set()
        for token in tokens:
            parts = token.upper().split(":", 1)
            try:
                symbol = normalize_stock_symbol(parts[0])
                con_id = int(parts[1]) if len(parts) == 2 and parts[1] else None
                if con_id is not None and con_id <= 0:
                    raise ValueError("conId must be positive")
            except ValueError as exc:
                errors.append({"input": token, "code": "UNRESOLVED_CONTRACT", "message": str(exc)})
                continue
            identity = f"{symbol}:{con_id or ''}"
            if identity not in seen:
                resolved.append(_contract(symbol, self.source_id, self.classification, con_id))
                seen.add(identity)
        return resolved, errors


class CsvUniverseProvider(ManualUniverseProvider):
    """Explicit user-supplied universe text; never inferred from a theme."""

    source_id = "CSV_IMPORT"
    classification = "CUSTOM"

    def capabilities(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "available": True, "classification": self.classification,
                "message": "Paste CSV/text with a symbol or ticker column; only supplied memberships are used."}

    def resolve(self, request: dict[str, Any]) -> tuple[list[ResolvedContract], list[dict[str, str]]]:
        text = str(request.get("csv_text") or request.get("symbols") or "")
        # Headers and commas/newlines are accepted; semantic contract ambiguity
        # still fails via the manual resolver instead of guessing an IBKR conId.
        tokens = []
        for line in text.splitlines():
            first = line.split(",", 1)[0].strip()
            if first.lower() not in {"symbol", "ticker", "contract_id"}:
                tokens.append(first)
        return super().resolve({"symbols": " ".join(tokens)})


class UnavailableProvider(UniverseProvider):
    def __init__(self, source_id: str, classification: str, required_adapter: str) -> None:
        self.source_id, self.classification, self.required_adapter = source_id, classification, required_adapter

    def capabilities(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "available": False, "classification": self.classification,
                "code": "PROVIDER_CAPABILITY_UNAVAILABLE",
                "message": f"No verified local {self.source_id} provider. Register {self.required_adapter}; memberships will never be guessed."}

    def resolve(self, request: dict[str, Any]) -> tuple[list[ResolvedContract], list[dict[str, str]]]:
        raise StrategyLabError(self.capabilities()["message"])


class UniverseRegistry:
    def __init__(self) -> None:
        self.providers: dict[str, UniverseProvider] = {
            "LOCAL_UNIVERSE": LocalUniverseProvider(), "CUSTOM": ManualUniverseProvider(),
            "CSV_IMPORT": CsvUniverseProvider(),
            "RADAR_SETUPS": UnavailableProvider("RADAR_SETUPS", "RADAR_SETUPS", "a verified immutable radar-snapshot reader"),
            "IBKR_THEME": UnavailableProvider("IBKR_THEME", "THEME", "a read-only Client Portal/theme provider"),
            "IBKR_WATCHLIST": UnavailableProvider("IBKR_WATCHLIST", "WATCHLIST", "a read-only Client Portal/watchlist provider"),
        }

    def sources(self) -> list[dict[str, Any]]:
        return [provider.capabilities() for provider in self.providers.values()]

    def preview(self, request: dict[str, Any]) -> dict[str, Any]:
        source_id = str(request.get("source_id") or "CUSTOM").upper()
        provider = self.providers.get(source_id)
        if provider is None:
            raise StrategyLabError(f"UNKNOWN_UNIVERSE_SOURCE: {source_id}")
        contracts, unresolved = provider.resolve(request)
        exclusions = {str(value).strip().upper() for value in request.get("exclude_symbols", []) if str(value).strip()}
        contracts = [item for item in contracts if item.symbol not in exclusions]
        max_symbols = int(request.get("max_symbols", 50))
        if max_symbols not in {10, 25, 50, 100, 300}:
            raise StrategyLabError("MAX_SYMBOLS must be one of 10, 25, 50, 100, 300")
        contracts = sorted(contracts, key=lambda item: (item.symbol, item.contract_id))[:max_symbols]
        if not contracts:
            raise StrategyLabError("EMPTY_UNIVERSE: no resolved contracts remain")
        warning = "CURRENT_CONSTITUENTS / SURVIVORSHIP_BIAS_WARNING" if source_id != "CUSTOM" else None
        return {"source_id": source_id, "classification": provider.classification,
                "snapshot_at": datetime.now(timezone.utc).isoformat(), "contracts": [item.to_dict() for item in contracts],
                "count": len(contracts), "unresolved": unresolved, "excluded": sorted(exclusions),
                "warnings": [warning] if warning else [], "membership_provenance": "CURRENT_CONSTITUENTS" if warning else "USER_SUPPLIED"}
