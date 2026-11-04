from __future__ import annotations

import asyncio
from typing import Any, Protocol

import pandas as pd

from .contracts import ResearchContract


class HistoricalDataClient(Protocol):
    """Allowlisted historical-only surface. No order methods are defined."""
    def connect(self) -> None: ...
    def disconnect(self) -> None: ...
    def resolve_contract(self, symbol: str) -> ResearchContract: ...
    def historical_bars(self, contract: ResearchContract, *, end: str, duration: str, bar_size: str, use_rth: bool) -> pd.DataFrame: ...


class IBKRHistoricalClient:
    """Lazy ib_insync adapter, instantiated only by an explicitly run command."""
    def __init__(self, host: str, port: int, client_id: int) -> None:
        if client_id == 17:
            raise ValueError("PRODUCTION_CLIENT_ID_FORBIDDEN")
        self.host, self.port, self.client_id = host, port, client_id
        self._ib: Any = None

    def connect(self) -> None:
        # ib_insync/eventkit expects a current loop in the owning thread.  The
        # standalone command creates it explicitly; it never borrows a loop
        # from a production service or starts another process.
        try:
            loop = asyncio.get_event_loop_policy().get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        if loop.is_closed():
            asyncio.set_event_loop(asyncio.new_event_loop())
        from ib_insync import IB  # type: ignore
        self._ib = IB()
        self._ib.connect(self.host, self.port, clientId=self.client_id, readonly=True, timeout=10)

    def disconnect(self) -> None:
        if self._ib is not None:
            self._ib.disconnect()
            self._ib = None

    def resolve_contract(self, symbol: str) -> ResearchContract:
        if self._ib is None:
            raise RuntimeError("RESEARCH_CLIENT_NOT_CONNECTED")
        from ib_insync import Stock  # type: ignore
        matches = self._ib.qualifyContracts(Stock(symbol.upper(), "SMART", "USD"))
        if len(matches) != 1 or not getattr(matches[0], "conId", 0):
            raise RuntimeError("RESEARCH_CONTRACT_UNRESOLVED")
        item = matches[0]
        return ResearchContract(symbol.upper(), int(item.conId), str(item.secType), str(item.exchange or "SMART"), str(item.currency or "USD")).validate()

    def historical_bars(self, contract: ResearchContract, *, end: str, duration: str, bar_size: str, use_rth: bool) -> pd.DataFrame:
        if self._ib is None:
            raise RuntimeError("RESEARCH_CLIENT_NOT_CONNECTED")
        from ib_insync import Stock  # type: ignore
        item = Stock(contract.symbol, contract.exchange, contract.currency)
        rows = self._ib.reqHistoricalData(item, endDateTime=end, durationStr=duration, barSizeSetting=bar_size, whatToShow="TRADES", useRTH=use_rth, formatDate=2, keepUpToDate=False)
        return pd.DataFrame([{field: getattr(bar, field, None) for field in ("date", "open", "high", "low", "close", "volume")} for bar in rows])
