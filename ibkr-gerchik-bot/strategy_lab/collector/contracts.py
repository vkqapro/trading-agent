from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResearchContract:
    symbol: str
    con_id: int
    security_type: str = "STK"
    exchange: str = "SMART"
    currency: str = "USD"

    def validate(self) -> "ResearchContract":
        if not self.symbol or self.con_id <= 0 or self.security_type != "STK" or self.currency != "USD":
            raise ValueError("RESEARCH_CONTRACT_INVALID")
        return self

