"""Refresh stored IBKR candle history for the symbols missing from a screener run.

This data-only utility never creates orders or edits the trading watchlist.
Requests are sent sequentially to avoid a burst of IBKR historical-data calls.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace

from src.brokers.ibkr import IBKRClient
from src.config import SETTINGS
from src.data.bar_store import load_bars, save_bars


SYMBOLS = ("ATAI", "BBBY", "BRKB", "BRKH", "BTM", "CRMT", "KVUE", "NCEW", "NXTC", "TGHL", "VAL")
TIMEFRAMES = (
    ("daily", "2 Y", "1 day"),
    ("weekly", "2 Y", "1 week"),
    ("intraday_4h", "180 D", "4 hours"),
    ("intraday_5m", "5 D", "5 mins"),
)


def main() -> int:
    broker = IBKRClient()
    broker.config = replace(SETTINGS.broker, client_id=117)
    report: list[dict[str, object]] = []
    try:
        broker.connect()
        for symbol in SYMBOLS:
            symbol_result: dict[str, object] = {"symbol": symbol, "timeframes": {}}
            aliases = ("BRK B", "BRK.B") if symbol == "BRKB" else (symbol,)
            fetch_symbol = None
            for alias in aliases:
                try:
                    contract = broker.create_stock_contract(alias)
                    if contract is not None and int(getattr(contract, "conId", 0) or 0) > 0:
                        fetch_symbol = alias
                        break
                except Exception:
                    continue
            if fetch_symbol is None:
                symbol_result["status"] = "IBKR_CONTRACT_UNAVAILABLE"
                symbol_result["timeframes"] = {}
                report.append(symbol_result)
                print(json.dumps(symbol_result, default=str), flush=True)
                continue
            symbol_result["ibkr_contract"] = fetch_symbol
            for timeframe, duration, bar_size in TIMEFRAMES:
                try:
                    bars = broker.get_historical_bars(
                        symbol=fetch_symbol,
                        duration=duration,
                        bar_size=bar_size,
                        use_rth=timeframe != "intraday_5m",
                    )
                    saved_path = save_bars(symbol, timeframe, bars)
                    stored = load_bars(symbol, timeframe)
                    latest = str(stored["date"].iloc[-1]) if not stored.empty else None
                    symbol_result["timeframes"][timeframe] = {
                        "received": int(len(bars)) if bars is not None else 0,
                        "saved": saved_path is not None,
                        "stored_rows": int(len(stored)),
                        "latest_bar": latest,
                    }
                except Exception as exc:
                    symbol_result["timeframes"][timeframe] = {"error": str(exc)}
                time.sleep(2)
            report.append(symbol_result)
            print(json.dumps(symbol_result, default=str), flush=True)
    finally:
        broker.disconnect()
    successes = sum(
        1
        for symbol in report
        if any(item.get("saved") for item in symbol["timeframes"].values() if isinstance(item, dict))
    )
    print(json.dumps({"symbols": len(report), "symbols_with_saved_data": successes, "report": report}, default=str))
    return 0 if successes == len(SYMBOLS) else 2


if __name__ == "__main__":
    raise SystemExit(main())
