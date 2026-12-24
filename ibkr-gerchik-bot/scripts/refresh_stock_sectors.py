"""Refresh the local 11-sector stock map from IBKR ContractDetails.

This is an explicit, read-only metadata job. It does not request quotes or
place orders. Run it while TWS/IB Gateway is available and API access is enabled.
"""
from __future__ import annotations

import argparse
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.brokers.ibkr import IBKRClient
from src.data.stock_sectors import (
    GICS_SECTORS,
    SECTOR_CACHE_PATH,
    classify_ibkr_sector,
    load_sector_cache,
    save_sector_cache,
)
from src.symbol_universe import load_stock_symbols


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--symbols",
        help="Optional comma-separated ticker subset, useful for a small first check.",
    )
    parser.add_argument(
        "--client-id",
        type=int,
        help="IBKR API client ID. Default: configured client ID + 100 to avoid the bot's usual ID.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.2,
        help="Pause between symbols in seconds (default: 0.2).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Refresh all contract metadata even symbols that already have a mapped sector and company name.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.delay < 0:
        print("--delay must be zero or greater", file=sys.stderr)
        return 2

    symbols = (
        list(dict.fromkeys(part.strip().upper() for part in args.symbols.split(",") if part.strip()))
        if args.symbols
        else load_stock_symbols()
    )
    if not symbols:
        print("No stock symbols found to refresh.", file=sys.stderr)
        return 2

    records = load_sector_cache(SECTOR_CACHE_PATH)
    pending = [
        symbol
        for symbol in symbols
        if (
            args.force
            or records.get(symbol, {}).get("sector") not in GICS_SECTORS
            or not str(records.get(symbol, {}).get("company_name") or "").strip()
        )
    ]
    if not pending:
        print(f"Cache already has mapped sectors and company names for all {len(symbols)} requested symbols; nothing to do.")
        return 0

    client = IBKRClient()
    selected_client_id = args.client_id if args.client_id is not None else client.config.client_id + 100
    client.config = replace(client.config, client_id=selected_client_id)

    fetched = mapped = unresolved = failed = 0
    try:
        client.connect()
        for index, symbol in enumerate(pending, start=1):
            try:
                detail = client.get_stock_contract_details(symbol)
                if not detail:
                    failed += 1
                    continue
                fetched += 1
                existing = records.get(symbol) or {}
                company_name = str(detail.get("company_name") or "").strip()
                if existing.get("sector") in GICS_SECTORS and not args.force:
                    # Name-only backfills must not rewrite reviewed sectors or raw IBKR taxonomy.
                    if company_name:
                        records[symbol] = {**existing, "company_name": company_name}
                    mapped += 1
                else:
                    sector = classify_ibkr_sector(
                        detail.get("industry"),
                        detail.get("category"),
                        detail.get("subcategory"),
                        symbol=symbol,
                    )
                    if sector is None:
                        unresolved += 1
                    else:
                        mapped += 1
                    records[symbol] = {
                        **detail,
                        "sector": sector,
                        "source": "IBKR ContractDetails",
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                    }
            except Exception as exc:  # keep processing the rest of the symbol universe
                failed += 1
                print(f"{symbol}: lookup failed ({type(exc).__name__})", file=sys.stderr)
            if index < len(pending) and args.delay:
                time.sleep(args.delay)
    except Exception as exc:
        print(f"IBKR refresh could not start: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        client.disconnect()

    if fetched:
        save_sector_cache(records, SECTOR_CACHE_PATH)

    total_mapped = sum(record.get("sector") in GICS_SECTORS for record in records.values())
    print(
        f"IBKR sector refresh: {len(pending)} attempted, {fetched} details received, "
        f"{mapped} mapped this run, {unresolved} details without a safe 11-sector match, "
        f"{failed} lookup failures. Cached mapped symbols: {total_mapped}."
    )
    if unresolved:
        print("Unmapped IBKR industry/category values are preserved in the JSON cache for review.")
    if fetched:
        print(f"Cache written to: {SECTOR_CACHE_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
