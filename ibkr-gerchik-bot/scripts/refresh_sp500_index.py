"""Refresh the real S&P 500 index cache (IBKR SPX, IND/CBOE) used by the dashboard.

Read-only metadata/history job: it never requests quotes for orders and never
places orders. The market-data collector refreshes the same cache automatically
each cycle; run this script manually to seed or force-refresh it.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.brokers.ibkr import IBKRClient
from src.data.index_history import (
    SP500_INDEX_CACHE_PATH,
    SP500_INDEX_CLIENT_ID,
    refresh_sp500_index_cache,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--client-id",
        type=int,
        default=SP500_INDEX_CLIENT_ID,
        help=f"IBKR API client ID (default: {SP500_INDEX_CLIENT_ID}, dedicated read-only id).",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=2.0,
        help="Skip the fetch when the cache is newer than this and holds today's bar (default: 2).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Rewrite the cache even when it is already fresh.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    client = IBKRClient()
    client.config = replace(
        client.config,
        client_id=args.client_id,
        reconnect_retries=1,
        reconnect_delay_seconds=0,
    )
    try:
        client.connect()
        result = refresh_sp500_index_cache(
            broker=client,
            path=SP500_INDEX_CACHE_PATH,
            max_age_hours=args.max_age_hours,
            force=args.force,
        )
    except Exception as exc:  # noqa: BLE001 - report and exit non-zero for schedulers
        print(f"SPX index refresh failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    cache = result["cache"]
    bars = cache.get("bars") or []
    print(
        f"status={result['status']} bars={len(bars)} "
        f"first={bars[0]['date'] if bars else '-'} last={cache.get('last_bar')} "
        f"last_close={bars[-1]['close'] if bars else '-'} path={result['path']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())