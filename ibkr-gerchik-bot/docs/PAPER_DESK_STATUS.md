# Trading bot Paper Desk rebuild — status and next steps

**Branch:** `feature/rethink_Qwen4_Q6` (Paper Desk work committed locally on this branch; not pushed)  
**Date:** 2027-01-01 · **Repo:** `ibkr-gerchik-bot`

## What was done

- **Rebuilt the Paper Desk execution path** (`src/paper_desk/`): durable reservation ledger, bracket submission, protected bracket management, partial-fill draining, residual exit with one-shot ID, halt marker, restart recovery, and read-only monitor UI (`index.html`, FastAPI monitor on port 8558).
- **Close evidence and scorecard** (`session_evidence.py`, `monthly.py`, `monitor.py`): post-close reconciliation writes dated evidence only after Paper identity, clock, zero positions, zero working orders, owned fills, and USD commissions all check out; future-dated, malformed, or noncanonical records are rejected; the dashboard separates worker evidence, replay, and candidate plans.
- **Read-only preflight** (`preflight.py`): verifies Paper TWS/Gateway (ports 7497/4002, read-only client 123), account, clock (with pacing fix after a real TWS timeout), USD funds vs. sleeve, open exposure, and local ledger/HALT state without placing orders.
- **Offline statement corroboration** (`statement_check.py`): dry-run check of a single-day IBKR Paper Activity Flex XML export against the ledger and close record; fails closed on missing, foreign, duplicate, corrected, or mismatched fills.
- **Strategy research (offline, all rejected for unattended use):**
  - Fresh 24-stock replay: −$1,137.99 over 172 trades (June 16–Dec 31).
  - Capacity screen (`capacity.py`): 29 configurations, 130 configuration-months; 73 lacked $1,000 fixed-fill capacity; best month +$278.32; max all-target payout $3,385.05.
  - Overnight gap-down reclaim (`overnight_gap.py`): 98 matched sessions, all variants lost.
  - Liquid-peer acceleration (`peer_acceleration.py`): 1,140 events but 112–124 trades, all four variants lost.
- **$5,000 sleeve option**: `--capital 5000` on preflight and worker — $250 daily planned risk (5%), $25 per-trade planned risk (0.5%), 2.5R minimum bracket R:R; ledger pins capital and rejects mismatched restarts; 75 focused tests passed.
- **Shared-account safety model**: the worker no longer requires a flat account. It blocks only on its own state — open orders in its `PD` orderRef namespace and positions on contracts it traded that day. Foreign-client fills and orders (other clientIds/refs) are ignored and never cancelled. `submit()` refuses to trade a contract that already carries a position, and `snapshot()` cross-checks the broker's net position on the traded contract against the worker's own fills, so foreign activity on a traded contract blocks instead of mis-attributing.
- **Verification**: 77 paper-desk tests green, incl. shared-account ownership and close-evidence tests. Docs updated (`docs/PAPER_DESK.md`); SecondBrain memory note updated and committed.

## What was NOT done

- No orders placed, no worker launched, no production restarts, no live trading, no strategy promoted.
- No real IBKR order/execution round trip has been tested.
- No monthly P&L is scored (account net stays unscored until a full-day account-wide statement is ingested).
- Changes are committed locally on the branch; not pushed.

## What is needed now

1. **Account ID set privately** as `PAPER_DESK_ACCOUNT` on AiDesktop (never paste it in chat). A flat account is **no longer required** — the shared-account model lets the worker run alongside your existing positions and blocks only on its own orders/positions.
2. **Available USD funds** must cover the intended trade size (preflight still compares funds vs. sleeve; open positions consume buying power).
3. Your explicit approval for **one supervised Paper bracket trade**, then a single-day Activity Flex XML export saved locally so fills can be reconciled.
4. Next trading session is **Mon 2027-01-04** (Jan 1 is a market holiday). Paper Desk work is committed locally on the branch; pushing is a separate decision.
