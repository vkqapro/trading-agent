"""Ingest a dated market-cap reference CSV into runtime/market_cap_cache.json.

IBKR exposes no market-cap field (see src/data/market_caps.py), so the
Finviz-style cap-weighted heatmap sizes tiles from an explicit reference
dataset.  CSV format: header ``symbol,market_cap`` with market cap in USD.
The origin and as-of date are stored with the cache and shown on the
dashboard card, because cap figures age.

This job never connects to IBKR and never places orders; it is local ingest.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.data.market_caps import CAP_CACHE_PATH, load_market_caps, save_market_caps


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, help="Path to a symbol,market_cap CSV (USD).")
    parser.add_argument("--source", required=True, help="Human-readable origin of the CSV; shown on the dashboard.")
    parser.add_argument("--as-of", required=True, help="As-of date of the cap figures, YYYY-MM-DD.")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace the cache with this file instead of merging into it.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    csv_path = Path(args.csv)
    if not csv_path.is_file():
        print(f"CSV not found: {csv_path}", file=sys.stderr)
        return 2

    by_symbol = {} if args.replace else load_market_caps()["by_symbol"]
    seen = bad = 0
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = str(row.get("symbol") or "").strip().upper()
            try:
                cap = float(str(row.get("market_cap") or "").replace(",", "").strip())
            except ValueError:
                bad += 1
                continue
            if symbol and cap > 0:
                by_symbol[symbol] = cap
                seen += 1
            else:
                bad += 1
    if not seen:
        print("No valid symbol,market_cap rows found in the CSV.", file=sys.stderr)
        return 2

    save_market_caps(by_symbol, args.source, args.as_of)
    print(
        f"Market cap cache: {seen} symbols ingested from {csv_path.name} "
        f"(source: {args.source}, as of {args.as_of}); {bad} rows skipped. "
        f"Cache now holds {len(by_symbol)} symbols at {CAP_CACHE_PATH}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())