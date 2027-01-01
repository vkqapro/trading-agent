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
- **Full-universe LP/PRB strategy research (2027-01-01, `docs/STRATEGY_RESEARCH_PROMPT.md` gates):** canonical detector (proven equivalent to `market_screener._detect_signals`, 880 equality checks), 560 symbols, 9,586 signals (4,457 READY), $5K capacity-constrained simulation with modeled costs, locked holdout 2026-07-01→2026-12-31. **No strategy passes the >50% net-win-rate + R:R≥1:2 gates.** Holdout: LP1 38.4%, LP2 42.9% (+$271), PRB1 30.3% (−$1,403), PRB2 50.9% (single-month artifact, ex-Oct 35.7%, p=0.46 vs 50%). Best monthly +$150 vs $1,000 aspiration. Intraday registry families data-blocked (0/593 symbols cover discovery 5m history). Full table + method: `docs/STRATEGY_RESEARCH_RESULTS_2027.md`; harness: `trading_research/strategy_research_2027/` (11 sim unit tests green, incl. a daily-budget-reset regression found during the run). Nothing promoted; worker stays disarmed.
- **$5,000 sleeve option**: `--capital 5000` on preflight and worker — $250 daily planned risk (5%), $25 per-trade planned risk (0.5%), 2.5R minimum bracket R:R; ledger pins capital and rejects mismatched restarts; 75 focused tests passed.
- **Shared-account safety model**: the worker no longer requires a flat account. It blocks only on its own state — open orders in its `PD` orderRef namespace and positions on contracts it traded that day. Foreign-client fills and orders (other clientIds/refs) are ignored and never cancelled. `submit()` refuses to trade a contract that already carries a position, and `snapshot()` cross-checks the broker's net position on the traded contract against the worker's own fills, so foreign activity on a traded contract blocks instead of mis-attributing.
- **Verification**: 77 paper-desk tests green, incl. shared-account ownership and close-evidence tests. Docs updated (`docs/PAPER_DESK.md`); SecondBrain memory note updated and committed.
- **LP/PRB auto paper desk bot (2027-01-01, authorized paper-only by Vitaly)**: `src/paper_desk/lp_prb.py` — nightly `lp-prb-scan` (read-only canonical detector → PLANNED rows) + `lp-prb-paper --session … --accept-experimental-losses` (sizes at the observed open per research conventions, BUY limit parent DAY RTH + GTC stop/target bracket at 2R on the $5,000 sleeve, cancel unfilled 10:00 ET, 10 attempts/day, partial-fill drain, halt drains but never erases closed evidence). Dedicated client id 124, `PL` ref namespace, pinned config (rr 2.0 · LP2/PRB2 · LONG · $5K sleeve · universe fingerprint) refused on mismatch. Monitor gained the LP/PRB dashboard section (status, planned/attempts, net today, month + all-time win rate, budget left, open positions, session ledger, scan line). 14 new offline tests; full paper-desk suite 188 green. See `docs/PAPER_DESK.md` § "LP/PRB auto paper desk".

## What was NOT done

- No real-money orders, no live trading, no strategy promoted; the ORB worker stays disarmed and the LP/PRB worker has not been launched against TWS yet.
- No real IBKR order/execution round trip has been tested (everything runs against the offline Sim harness + read-only preflight).
- No monthly P&L is scored (account net stays unscored until a full-day account-wide statement is ingested).

## What is needed now

1. **Account ID set privately** as `PAPER_DESK_ACCOUNT` on AiDesktop (never paste it in chat). ✅ Done — set and verified. A flat account is **no longer required** — the shared-account model lets the worker run alongside your existing positions and blocks only on its own orders/positions.
2. **Available USD funds** must cover the intended trade size (preflight still compares funds vs. sleeve; open positions consume buying power).
3. **First supervised LP/PRB paper run**: nightly `lp-prb-scan`, then `lp-prb-paper --session 2027-01-04 --accept-experimental-losses` on the first trading session (Mon 2027-01-04; Jan 1 is a market holiday), with the monitor open. Optional: schedule the scan nightly (e.g. Task Scheduler after bar refresh).
4. Research + LP/PRB work is committed on `feature/rethink_Qwen4_Q6` and pushed to origin (`d51bae6`, `b2ff327`); pushing further commits is a separate decision.
