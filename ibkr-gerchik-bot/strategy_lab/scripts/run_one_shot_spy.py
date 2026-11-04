"""Explicit operator-invoked live test; never called by startup or tests."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from strategy_lab.app.config import StrategyLabConfig
from strategy_lab.collector.historical_collector import HistoricalCollector
from strategy_lab.collector.ibkr_client import IBKRHistoricalClient
from strategy_lab.core.calendar import last_completed_session


def main() -> int:
    parser = argparse.ArgumentParser(description="One SPY historical request; research storage only")
    parser.add_argument("--confirm", action="store_true", help="explicit operator confirmation")
    args = parser.parse_args()
    if not args.confirm:
        parser.error("refusing live request without --confirm")
    config = StrategyLabConfig.from_env()
    if not config.historical_enabled:
        parser.error("historical collection disabled; set STRATEGY_LAB_HISTORICAL_ENABLED=true")
    now = datetime.now(ZoneInfo("America/New_York"))
    completed = last_completed_session(now)
    end = completed.strftime("%Y%m%d 16:00:00 US/Eastern")
    result = HistoricalCollector(IBKRHistoricalClient(config.ibkr_host, config.ibkr_port, config.ibkr_client_id), config.data_root, interval_seconds=config.min_request_interval_seconds, max_queue_size=1).collect_one("SPY", end=end, duration="1 Y", bar_size="1 day", use_rth=True)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

