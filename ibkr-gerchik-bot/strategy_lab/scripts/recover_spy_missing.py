from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from strategy_lab.app.config import StrategyLabConfig
from strategy_lab.collector.ibkr_client import IBKRHistoricalClient
from strategy_lab.collector.pacing import ResearchPacing
from strategy_lab.core.research_cache import ResearchCache, canonical_frame

config = StrategyLabConfig.from_env()
client = IBKRHistoricalClient(config.ibkr_host, config.ibkr_port, 101)
pacing = ResearchPacing(30, config.data_root / "request-audit.log")
client.connect()
try:
    contract = client.resolve_contract("SPY")
    pacing.before_request()
    try:
        frame = canonical_frame(client.historical_bars(contract, end="20250110 23:59:59 US/Eastern", duration="2 D", bar_size="1 day", use_rth=True))
        pacing.after_request()
    except Exception as exc:
        pacing.after_request(str(exc)); raise
    ResearchCache(config.data_root).merge("SPY", "1D", frame, provenance={"provider":"IBKR_TWS_RESEARCH_CLIENT", "contract": contract.__dict__, "request":{"symbol":"SPY","end":"20250110 23:59:59 US/Eastern","duration":"2 D","bar_size":"1 day","use_rth":True}, "retrieved_at":datetime.now(timezone.utc).isoformat(), "request_count":1}, last_completed_session="2026-11-03")
    print("SPY_RECOVERY_COMPLETED", len(frame))
finally:
    client.disconnect()
