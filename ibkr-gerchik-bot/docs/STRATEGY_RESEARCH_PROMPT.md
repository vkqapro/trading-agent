# Strategy Research Prompt — Paper Desk (IBKR)

Handoff prompt for the strategy-research agent. Repo `ibkr-gerchik-bot`, branch
`feature/rethink_Qwen4_Q6`. Paper Desk is committed (HEAD `e3524be`) and DISARMED.
Updated 2027-01-01 with the current directives: $5K sleeve, 5% daily risk, >50% net
win rate, R:R >= 1:2, long-only, Gerchik levels, LP1/LP2/PRB1/PRB2 + full registry,
table output, full universe, any candle timeframe.

---

MISSION: Systematic strategy research for the IBKR Paper Desk — evaluate every
available trading strategy (especially the Gerchik level-based LP1/LP2/PRB1/PRB2
family) against hard profit-quality gates, and report the results as a table.
You are RESEARCHING, not deploying.

The execution infrastructure is already built, committed, tested, and DISARMED.
Your job is to find which strategies actually meet the gates under realistic,
capacity-constrained conditions — and report honestly.

============================================================
READ FIRST, BEFORE ANY CODE
============================================================
- docs/CANONICAL_DAILY_SETUP_INTRADAY_TRIGGER_V1.md — the Gerchik-level engine for
  LONG-only LP1/LP2/PRB1/PRB2 (daily setup -> intraday trigger; WATCH/READY/REJECTED).
- docs/GERCHIK_BOT_ARCHITECTURE_AUDIT.md — where levels/zones/ATR/Gerchik detectors live.
- memory/TRADING_STRATEGY.md — core rules: "deterministic Gerchik-style setups",
  "reward/risk of at least 2:1", "clean levels", liquid U.S. large-caps.
- trading_research/strategy_library/registry.json + <ID>/current.md — the strategy
  registry and per-strategy definitions (LP1, LP2, PRB1, PRB2, PB1, ...).
- docs/PAPER_DESK.md and docs/PAPER_DESK_STATUS.md — Paper Desk runbook + state.
- SecondBrain vault: Memory/2026-12-31-trading-paper-desk.md — the dated research
  journal (authoritative history of what was tested/falsified). Search it before
  proposing anything.
- Use the graphify skill to query the codebase; run `graphify extract` after changes.

Current state: branch feature/rethink_Qwen4_Q6, Paper Desk committed (HEAD e3524be),
77/77 paper-desk tests green, worker disarmed. The plumbing is done — do not rebuild it.

============================================================
HARD GATES (every candidate strategy must be judged on ALL of these)
============================================================
- Account: $5,000 Paper sleeve (the current one). Daily risk ceiling 5% = $250/day.
  Per-trade planned risk follows the engine default (0.5% = $25) as a design variable
  within the daily cap.
- WIN RATE: MORE THAN 50% of closed trades must be NET winners — a "win" = a trade
  whose P&L is positive AFTER costs (fees + slippage + gap-through), not the planned
  target. Measure this on simulated fills, never on the planned target alone.
- R:R: planned reward:risk >= 1:2 (target >= 2x the planned stop risk) on every trade.
- DIRECTION: LONG ONLY.
- LEVELS: use the Gerchik level concept where appropriate (see docs above). Levels,
  entry/stop/target must be deterministic and reproducible from the detector code.
- FREEDOM: you may test on the FULL universe available to the bot and on ANY candle
  timeframe (5m, 15m, 1h, 1D, ...) — pick the timeframe that suits each strategy.

CONTEXT (from the original brief, still relevant but NOT hard gates):
- Monthly net aspiration: $1,000 threshold / $5,000 stretch. Report each strategy's
  monthly net so we can see how close it gets.
- The original brief preferred intraday / flat-by-close. This directive explicitly
  allows ANY timeframe and includes daily-timeframe LP/PRB setups (which can hold
  multiple days — e.g. PRB2 median hold ~3 days). So holding period is a REPORTED
  variable, not a gate. State the average hold per strategy.

============================================================
STRATEGIES TO TEST
============================================================
Test the whole registry, with priority on the four Gerchik level strategies:
- LP1  — one-bar false-break / reclaim of a level (LONG, 1D, >=23 bars)
- LP2  — penetration / reclaim across two completed bars (LONG, 1D)
- PRB1 — one-bar breakout with volume + level hold (LONG, 1D)
- PRB2 — breakout + hold + entry-day (LONG, 1D)
Their signal logic: backtest_engine_v24.4/scanner/adapters/lp_prb.py
(:evaluate_symbol_canonical) and dashboard_react/market_screener.py:_detect_signals
(+ _pivot_levels). Definitions: trading_research/strategy_library/<ID>/current.md.

Also evaluate the other registry IDs where source exists (CONFIRMED_BREAKOUT,
FALSE_BREAKOUT_ONE_BAR / _TWO_BAR / _CONTINUATION / _COMPLEX, REBOUND,
INEFFICIENCY_RECLAIM). NOTE: LB1, LB2, PB1, PB2 have NO source implementation in this
checkout, and BMSB / GAUSSIAN are ANALYSIS_ONLY — list them in the table as
"untestable (no source)" / "analysis-only" rather than skipping silently.

You may also propose NEW long-only, level-based hypotheses, but each must be distinct
and clearly justified — not a rename of a falsified family below.

============================================================
KNOWN NEGATIVE RESULTS (do not blindly re-run these)
============================================================
Prior 5-MINUTE intraday research falsified several families: opening-range breakout,
relative strength / momentum, liquidity & dynamic selection, daily compression, VWAP
mean-reversion (dip-buy), overnight gap-down reclaim, liquid-peer acceleration, and
volatility-normalized brackets. Those were 5-minute pattern studies. The Gerchik-level
/ LP-PRB daily-setup direction is DISTINCT and is the focus here. Still, do not re-run
an exact falsified 5-minute configuration without a genuinely new hypothesis.

============================================================
METHOD (non-negotiable — this is where prior work got burned)
============================================================
Documented trap: per-signal numbers looked positive (+$867) but flipped to NEGATIVE
(-$2.48/trade) under a capacity-constrained portfolio backtest. So evaluate EVERY
candidate with the capacity-constrained method, never per-signal:
- Concurrent positions allowed, but the DAILY RISK BUDGET where realized losses never
  replenish ($250/day on the $5K sleeve).
- ADVERSE-FIRST FILLS with gap-through-stop penalty: exit = max(stop, bar.open).
- Modeled costs: ~$2 fee + ~2c slippage per side (see src/paper_desk/fills.py,
  minutes.py). Win rate and P&L measured on these fills.
- VALIDATE ON A LOCKED HOLDOUT / fresh out-of-sample window, NOT the same dates used
  for discovery. "Not a fresh holdout" is the journal's recurring weakness — don't
  repeat it.
- R:R floor for this research is 1:2. The paper_desk engine's size() accepts an `rr`
  parameter (default 2.5); some research screens (capacity.py, monthly.py) assume a
  2.5R floor. Parameterize/bypass those FOR RESEARCH RUNS ONLY. Never change production
  risk defaults.
- Tools: python -m src.paper_desk.capacity (capacity screen),
  python -m src.paper_desk.walk_forward --through <date> (rolling eval), plus the
  backfill/recover scripts for missing history.

============================================================
DATA
============================================================
- Universe: config/STOCK_SYMBOLS.csv (560 configured, 553 eligible). Test the full
  universe, not just the 24-stock pilot.
- Local bars: memory/bars/<SYMBOL>__intraday_5m.csv (may mix NASDAQ/IBKR — verify).
  Daily bars and other timeframes as needed per strategy.
- IBKR READ-ONLY Paper TWS for extra history (backfill client 122, feed observer 121,
  preflight client 123). Never write. Recover missing gaps WITHOUT overwriting bars
  (src/paper_desk/recover.py).

============================================================
HARD CONSTRAINTS
============================================================
- EXECUTION STAYS DISARMED. No orders, no worker launch, no arming, no live trading,
  no production restart — without Vitaly's explicit, specific approval. Forward Paper
  validation is a SEPARATE, approval-gated step needing a real trading session.
- Work on branch feature/rethink_Qwen4_Q6.
- PATH-SCOPED COMMITS ONLY. Do NOT commit memory/RESEARCH_LOG.md (~4.9M lines),
  memory/decision_lab.db (247MB), graphify-out/*, or runtime/* logs. Commit only your
  source/test/doc changes.
- TDD at public seams (red -> green); tests only at public boundaries.
- Update SecondBrain memory (Memory/ note) for significant findings; commit
  (`memory: <topic>`).
- Never infer a hard loss guarantee from a planned stop; never treat a missing
  heartbeat as proof of flat positions.
- Set IBKR account IDs / credentials privately in the environment; never paste them
  into chat or files.

============================================================
DELIVERABLE — A RESULTS TABLE (primary output)
============================================================
Produce ONE row per strategy tested, with at least these columns:

| Strategy | Timeframe | Period & Universe | # Trades | Net Win % | Avg R/trade | Total Net P&L | Monthly Net | Passes Win%>50? | Passes R:R>=1:2? | Avg Hold | Verdict |

Then:
- A shortlist of the strategy/strategies that pass BOTH gates, ranked by monthly net.
- The closest-to-goal candidates that fail one gate, and which gate they fail.
- A clear recommendation: what is viable for forward Paper validation, what the best
  realistic monthly number is, and what evidence is still missing.
- Updated docs/PAPER_DESK.md + SecondBrain memory.

============================================================
BE HONEST
============================================================
Win rate >50% (net) at 1:2 R:R is a strong edge and is NOT guaranteed to exist in the
data. If strategies fail the gates, SAY SO and report the closest configuration and why.
Do NOT fabricate, cherry-pick, or over-fit a result to pass the gates. A rigorous
"LP/PRB at 1:2 does/does not clear >50% net win rate on a locked holdout; here is the
table and the best marginal option" is a valid and valuable result.