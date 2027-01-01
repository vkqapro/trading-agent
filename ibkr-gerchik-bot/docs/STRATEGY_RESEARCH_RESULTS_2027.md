# Strategy Research Results — 2027-01-01

**Mission:** systematic evaluation of the Gerchik level-based LP1/LP2/PRB1/PRB2 family and the
full strategy registry against the hard gates in `docs/STRATEGY_RESEARCH_PROMPT.md`:
**$5,000 sleeve · 5% daily risk ceiling ($250/day, $25/trade) · >50% net win rate (win = net-positive
P&L after costs, measured on simulated fills) · R:R ≥ 1:2 · LONG only.**

**Branch:** `feature/rethink_Qwen4_Q6` · research only, execution DISARMED, no orders, no production changes.

---

## VERDICT (up front)

**No strategy passes both gates. LP/PRB at 1:2 does NOT clear the >50% net win rate on the locked
holdout.** The single cell that strictly exceeded 50% (PRB2 holdout, 50.85%, n=118) is a
single-month artifact and is statistically indistinguishable from a coin flip
(one-sided binomial p = 0.463 vs 50%; Wilson 95% CI [41.9%, 59.7%]; discovery 45.56%; pooled
47.16%; rr2.5 → 44.44%; excluding its best month → 35.7% win rate and −$201 net).

The $1,000/month aspiration on a $5K sleeve (20%/month) is **not reachable** with any tested
configuration. Best honest holdout monthly number: **+$150.43 (PRB2, not robust)** — 15% of target.
LP2 is the honest runner-up: +$271.18 net over the holdout (+$45.20/month), 42.86% win rate,
also month-dependent. PRB1 is decisively bad (−$1,402.53 holdout, 30.26% win rate).

Nothing is recommended for forward Paper validation against the stated gates. If a watch candidate
is wanted anyway despite the gates, it is **PRB2 LONG at rr ≥ 2** (least-bad: only positive-expectancy
cell that survives artifact exclusion, avg R +0.21…+0.33, ~2.4-day holds) — with expectations set at
~$100–150/month, sub-50% win rate, and negative months (3 of 6 holdout months negative, worst
−$124.40). That is a monitoring decision, not a gate pass.

---

## Method (what was verified, what was assumed)

### Signal source — canonical, proven equivalent
- Signals come from the **canonical detector**: `dashboard_react/market_screener.py`
  (`_pivot_levels` → `_passes_filters` → `_detect_signals`), the same pure functions the production
  scanner adapter uses (`backtest_engine_v24.4/scanner/adapters/lp_prb.py`). LONG-only, 1D bars,
  min 23 bars, `entry_day_partial=True` (adapter as-of semantics — the entry-day close is never used
  for the signal or the planned entry, so intraday-realizable fills have no look-ahead).
- A fast vectorized collector (`trading_research/strategy_research_2027/fast_signals.py`) was built
  for full-universe runtime (canonical path ≈ 526 ms/symbol-day ≈ 41 h single-core; fast path:
  **207 s for 560 symbols**). It is trusted **only because** `verify_equivalence.py` passed all
  proof obligations on 2027-01-01:
  - A. `_add_metrics` prefix stability (causality): 260/260 symbol-days
  - B. fast pivots == canonical `_pivot_levels`: 260/260
  - C. fast signals == canonical signals, full-dict equality: 260/260 (116 signal-rich days)
  - D. one-pass 4-strategy == per-strategy canonical calls: 160/160
  - E. data integrity: 0 NaN symbols; all 560 configured symbols resolve; 98 symbols flagged with
    |overnight gap| > 20% (nano-cap/split artifacts — see sensitivity below)

### Collection
- Universe: `config/STOCK_SYMBOLS.csv` — all 560 configured symbols (canonical per-symbol-day
  liquidity/price filters apply inside the detector; the older "553 eligible" screen is not used).
- 9,586 signals collected (4,457 READY/LONG tradeable): LP1 943, LP2 1,192, PRB1 1,878, PRB2 444.
  Discovery (≤ 2026-06-30): 3,176 READY; holdout: 1,281 READY. Zero collection errors.
- Canonical lifecycle rejections observed: `chased_gap_skip` PRB1 1,199 / PRB2 1,273 (the chase
  filter removes ~74% of PRB2 setups — it is doing real work), `missed_due_to_gap`, `invalidated`,
  `overextended` (LP2 249), `pending_entry`, `capital_insufficient`.
- READY-by-year concentration: 2016–2024 = 1,114 signals; 2025 = 993; 2026 = 2,350 (74% of all
  signals are 2025–26; the "discovery" era is effectively late-2024 → 2026-06 for most symbols).

### Portfolio simulation — mirrors the Paper Desk engine exactly
`trading_research/strategy_research_2027/simulate.py`, $5,000 sleeve in integer cents:
- `engine.py`: DAILY = capital·5% = $250; per-trade cap = capital//200 = $25; FEES = $2.00/round
  trip; SLIP = 2¢/share; MAX_ATTEMPTS = 10 entries/day; `budget()` = max(0, DAILY − today's realized
  losses − reserved open risk), recomputed per candidate; cash = capital + min(0, Σ closed pnl);
  `size()` qty formula identical; target = entry + ceil(rr·gap); Plan.risk = (gap + SLIP)·qty + FEES.
- `replay.py::settle()` exits: adverse-first (stop before target); STOP at min(stop, open) − SLIP
  (gap-through penalty); TARGET exact fill; entry bar with open ≤ stop → no trade; entry rejected
  when the bar opens at/below the stop (`minutes.py` precedent).
- Costs on fills: stop/time/gap exits and gap-up entries carry 2¢/share slip; limit-style fills at
  the planned entry carry none. Win = net P&L after costs > 0.
- Documented sim-only conventions (beyond canonical): same-day stop/target resolution on the entry
  day; carried positions reserve risk against later days' budgets; candidates ordered by
  (score desc, symbol asc); one position per symbol; positions open at window end force-closed at
  last close − SLIP (flagged FORCED).
- **11 unit tests** (`test_sim.py`) cover target/stop/gap-through/adverse-first/open-gap/same-day
  exits, budget, sizing caps, forced closes, gap-up slip, rr2.5 targets, and a daily-loss-reset
  regression. All green.

### Bug found and fixed during this research (process honesty)
The first capped-run results were **invalid**: `day_losses` was never reset between days, so after
the first cumulative $250 of realized losses (reached in 2016–2017) the account's available budget
pinned at $0 and capped runs silently stopped trading. Signature: capped discovery trades all from
2016–2017, `size_zero` rejecting ~99% of later candidates. The bug also flattered early reads
(LP1 holdout *appeared* 24 trades / 50.0% / +$129.90; truth: 146 / 38.36% / −$79.19). Fixed with a
per-day reset (engine semantics: budget covers today's closed losses only), locked in by a red→green
regression test. **Nocap cells are byte-identical before/after the fix** (the bug only touched the
capped path). All numbers in this report are post-fix.

### Holdout lock
`HOLDOUT_LOCK.md` (written before any discovery result was inspected): discovery ≤ 2026-06-30;
**locked holdout 2026-07-01 → 2026-12-31**; identical conventions both windows; rr 2.0 primary,
2.5 sensitivity; no tuning after seeing holdout results. Verdicts below come from the holdout.

---

## RESULTS TABLE

Primary runs: $5K sleeve (capacity-constrained), rr = 2.0, LONG-only, canonical detector,
capacity-constrained simulation with modeled costs. "Monthly Net" normalizes total net P&L over the
calendar span of the window (discovery span starts at the first READY signal, 2016-10).

### Discovery window (2016-10 → 2026-06-30 · 560 symbols · 3,176 READY signals)

| Strategy | Timeframe | Period & Universe | # Trades | Net Win % | Avg R/trade | Total Net P&L | Monthly Net | Win%>50? | R:R≥1:2? | Avg Hold | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| LP1 | 1D | discovery, 560 sym | 521 | 36.08 | −0.054 | −$428.67 | −$3.79 | NO | YES | 6.8 d | **FAIL** |
| LP2 | 1D | discovery, 560 sym | 521 | 40.12 | +0.029 | +$519.47 | +$4.48 | NO | YES | 11.2 d | **FAIL** (win%) |
| PRB1 | 1D | discovery, 560 sym | 989 | 31.85 | −0.186 | −$4,168.10 | −$35.62 | NO | YES | 2.7 d | **FAIL** |
| PRB2 | 1D | discovery, 560 sym | 270 | 45.56 | +0.207 | +$1,380.08 | +$11.80 | NO | YES | 2.4 d | **FAIL** (win%) |
| COMBINED (all 4, one account) | 1D | discovery, 560 sym | 1,336 | 33.53 | −0.144 | −$3,360.03 | −$28.72 | NO | YES | 6.1 d | **FAIL** |

### LOCKED HOLDOUT (2026-07-01 → 2026-12-31 · 560 symbols · 1,281 READY signals)

| Strategy | Timeframe | Period & Universe | # Trades | Net Win % | Avg R/trade | Total Net P&L | Monthly Net | Win%>50? | R:R≥1:2? | Avg Hold | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| LP1 | 1D | holdout, 560 sym | 146 | 38.36 | −0.037 | −$79.19 | −$13.20 | NO | YES | 7.1 d | **FAIL** |
| LP2 | 1D | holdout, 560 sym | 140 | 42.86 | +0.081 | +$271.18 | +$45.20 | NO | YES | 9.7 d | **FAIL** (win%, closest) |
| PRB1 | 1D | holdout, 560 sym | 304 | 30.26 | −0.235 | −$1,402.53 | −$233.75 | NO | YES | 2.6 d | **FAIL** |
| PRB2 | 1D | holdout, 560 sym | 118 | 50.85 | +0.321 | +$902.60 | +$150.43 | MARGINAL\* | YES | 2.4 d | **FAIL** (not robust) |
| COMBINED (all 4, one account) | 1D | holdout, 560 sym | 252 | 35.32 | −0.136 | −$479.10 | −$79.85 | NO | YES | 5.9 d | **FAIL** |

\* PRB2 holdout strictly exceeds 50% (60/118) but fails every robustness check:
one-sided binomial p = 0.463 vs 50%; Wilson 95% CI [41.9%, 59.7%] contains 50%;
discovery 45.56% (n=270); pooled 47.16% (183/388); rr2.5 → 44.44%; and **October 2026 alone
(34 trades, 88.2% win, +$1,103.39) is the entire profit — excluding it: 84 trades, 35.7% win,
−$200.79 net.** It also does not survive as-deployed: in the COMBINED account (shared $250/day
budget, score-ordered) the holdout is 35.32% / −$479.10.

R:R column: at rr = 2.0 every trade's target = entry + 2×(entry−stop) by construction → planned
R:R = 2.0 ≥ 2.0 ✓ for all rows (the gate is structural; realized avg R is the Avg R column).

### Sensitivity: rr = 2.5 (holdout, capped)

| Strategy | # Trades | Net Win % | Total Net P&L | Monthly Net | Win%>50? |
|---|---|---|---|---|---|
| LP1 | 131 | 35.88 | −$22.03 | −$3.67 | NO |
| LP2 | 120 | 37.50 | −$77.39 | −$12.90 | NO |
| PRB1 | 277 | 27.44 | −$978.72 | −$163.12 | NO |
| PRB2 | 117 | 44.44 | +$907.77 | +$151.30 | NO |
| COMBINED | 217 | 32.72 | −$626.17 | −$104.36 | NO |

### Nocap isolation (unlimited budget — separates strategy edge from capacity)

| Run (rr2.0) | discovery net | holdout net |
|---|---|---|
| LP1 | −$670.44 (551 tr, 35.75%) | −$447.91 (185 tr, 36.22%) |
| LP2 | +$1,018.58 (665 tr, 41.05%) | +$65.53 (279 tr, 40.50%) |
| PRB1 | −$4,595.05 (1,098 tr, 30.87%) | −$1,906.19 (381 tr, 30.18%) |
| PRB2 | +$1,380.08 (270 tr, 45.56%) | +$936.70 (118 tr, 50.85%) |
| COMBINED | −$3,114.94 (2,102 tr, 35.97%) | −$2,189.29 (736 tr, 34.38%) |

Reading: the raw strategy edge (nocap) is negative for LP1/PRB1/COMBINED in both windows. LP2 and
PRB2 are the only positive-expectancy families, and even uncapped they never approach the gates.
For PRB2 the $5K budget is almost never binding alone (118 cap = 118 nocap trades) — its problem is
signal quality/density, not capacity. In COMBINED, budget competition + score ordering changes which
trades fund, and the portfolio loses money in both windows.

### Rest of the registry (required table rows)

| Strategy | Status | Reason |
|---|---|---|
| CONFIRMED_BREAKOUT | **not evaluated — data-blocked** | source exists (`src/strategy/breakout.py`) but intraday-only: needs production `Level` objects + current-session bars |
| FALSE_BREAKOUT_ONE_BAR / _TWO_BAR / _CONTINUATION / _COMPLEX | **not evaluated — data-blocked** | intraday-only detectors (`src/strategy/false_breakout_*.py`, ZoneContext/Level, intraday ATR) |
| REBOUND | **not evaluated — data-blocked** | intraday two-candle confirmation (`src/strategy/rebound.py`, `_current_session_bars` + Level) |
| INEFFICIENCY_RECLAIM | **not evaluated — data-blocked** | saved-bar scanner resampling 1m/5m/15m/1h (`src/scanners/inefficiency_reclaim.py` + `src/strategy/inefficiency_reclaim.py`) |
| LB1, LB2, PB1, PB2 | **untestable (no source)** | no implementation in this checkout |
| BMSB, GAUSSIAN | **analysis-only** | registry marks them analysis-only |

Data-blocked evidence (measured 2027-01-01, `coverage_5m.py`): 593 symbols have 5m caches
(4,369,089 rows), but **0/593 cover the discovery window (2025-01 → 2026-06)** and only
**162/593 cover the full holdout**; most caches start 2026-10 (299 symbols) or 2025-12 (117).
A faithful full-period, full-universe intraday test is impossible with current data; a
partial-subset test would not be comparable to the rows above, and the adjacent 5-minute families
(opening-range breakout, VWAP dip-buy, gap-down reclaim, peer acceleration, dynamic selection) were
already falsified in prior research (see `docs/PAPER_DESK.md` verdicts and the SecondBrain journal).
To evaluate these families properly: backfill 5m history via read-only TWS (`src/paper_desk/recover.py`)
and build the production level-engine harness. That is a data investment decision for Vitaly.

### "Most popular strategies" mapping (directive: use popular strategies too)

The popular retail archetypes are all represented in the registry — and all are accounted for:
- **Momentum / breakout** → PRB1/PRB2 (tested, FAIL) and CONFIRMED_BREAKOUT (data-blocked);
  the 5-minute opening-range-breakout ancestor was falsified earlier (−$1,137.99 / 172 trades).
- **Mean reversion / dip-buy** → LP1/LP2 (tested, FAIL) and INEFFICIENCY_RECLAIM (data-blocked);
  the 5-minute VWAP dip-buy ancestor was falsified earlier (negative under every selection rule).
- **Fade / false-breakout reversal** → FALSE_BREAKOUT_* (data-blocked); LP family covers the daily
  analogue (tested, FAIL).
- **Rebound / gap recovery** → REBOUND (data-blocked); overnight gap-down reclaim falsified earlier
  (98 sessions, all variants lost).

No popular strategy remains that could be faithfully tested with current data.

---

## Shortlist (pass BOTH gates)

**None.** No strategy/ configuration passes >50% net win rate on the locked holdout with a robust
result. (80 cells were evaluated: 2 windows × 5 scopes × 2 rr × 2 budget modes. One cell's point
estimate exceeded 50% — PRB2 holdout rr2.0 — and it dissolves under every significance,
sensitivity, and artifact-exclusion check. Reporting it as a pass would be exactly the
cherry-picking the prompt forbids.)

## Closest to goal (and which gate they fail)

1. **PRB2 LONG rr2.0** — holdout 50.85% (n=118), +$902.60 (+$150.43/mo), avg R +0.321, 2.4-day
   holds. Fails: robustness (p=0.46 vs 50%; discovery 45.56%; pooled 47.16%; rr2.5 → 44.44%;
   ex-October → 35.7% / −$201; COMBINED deployment → −$479). Best marginal candidate.
2. **LP2 LONG rr2.0** — holdout 42.86% (n=140), +$271.18 (+$45.20/mo), avg R +0.081, 9.7-day holds.
   Fails: win% gate by 7.1 pp; also month-dependent (ex-Oct → +$17.63; Sept was 13% win / −$252.59).
   Only other positive-expectancy holdout cell. Longest holds of the family (max 71 d in holdout,
   198 d in discovery) — capital efficiency is poor on a $5K sleeve.
3. **PRB2 discovery** (+$11.80/mo) — best discovery monthly; 1/85th of the $1,000 target.

## Recommendation

1. **Do not promote anything to forward Paper validation against these gates.** The gates were not
   met by any configuration, on a locked holdout, with capacity constraints and modeled costs.
2. **The $1,000/month target on $5K is not reachable with the tested families.** Arithmetic check:
   even at full budget utilization (10 trades/day × $25 risk × avg R +0.25 ≈ $62.50/day theoretical
   max), PRB2's actual density is ~20 signals/month (~1/day), and the COMBINED portfolio at ~2
   trades/day realized *losses* in both windows. Signal density × edge, not budget, is the binding
   constraint. Best honest expectation for the strongest family (PRB2, pooled ~47% win, avg R
   +0.21…+0.32): **~$100–150/month**, with real drawdown months.
3. **Drop PRB1** from consideration: most signals, worst quality (30.3% win, −$1,402.53 holdout,
   −$233.75/mo). Its chase filter already removes 74% of setups; the survivors still lose.
4. **If a watch candidate is wanted anyway** (separate, approval-gated decision): PRB2 LONG at
   rr ≥ 2 on the $5K sleeve — clearly labeled as *below-gates monitoring*, expectations ~$100–150/mo,
   win rate < 50%, 3-of-6 negative months. It would generate forward evidence for the pooled-47%
   question instead of burning more discovery cycles.
5. **Missing evidence** (what would change the verdict):
   - More PRB2/LP2 samples: 2–3 forward Paper months would tighten the win-rate CI materially.
   - 5m history backfill (read-only TWS, `recover.py`) + level-engine harness → finally test the
     intraday registry families on equal footing.
   - Nothing here tested short-side setups (excluded by the LONG-only gate; borrow costs unmodeled).

## Addendum (2027-01-01, post-verdict): selection-filter research

**Question:** can post-hoc selection filters lift net WR to/past the >50% gate?

**Method:** 8 pre-declared filter configurations × 5 scopes × 2 windows, identical
capacity-constrained sim (cap, rr2.0). Filters as-of `signal_bar_date` (no look-ahead),
natural ex-ante thresholds — none tuned to cross the gate:
F1 trend (close>EMA50 & EMA50 rising vs 20d ago), F2 leader (20d return ≥ universe
median), F3 breadth (≥50% of universe above EMA50), plus combos.

**Result: no filter reaches >50% holdout WR for any family.**

| Filter | PRB2 disc→hold win% | LP2 disc→hold win% | LP1 disc→hold win% |
|---|---|---|---|
| base | 45.6 → 50.9 | 40.1 → 42.9 | 36.1 → 38.4 |
| F1 trend | 47.1 → **39.6** | 41.6 → **32.4** | 36.3 → 34.1 |
| F2 leader | 43.4 → 46.6 | 43.3 → 40.5 | **38.8 → 40.3** |
| F3 breadth | 45.2 → 39.7 | 38.6 → 42.9 | 37.9 → 37.2 |
| F1F2F3 | 42.0 → 29.0 | 39.5 → 36.0 | **47.3 → 26.1** |

Findings:
- **Trend filtering actively hurts** these pullback/reclaim families (PRB2 holdout
  50.9→39.6; LP2 42.9→32.4) — consistent with mechanism: pullback entries buy weakness
  at levels; a trend filter selects chasing entries, the opposite.
- **Leader filter** is the only mild two-window improver (LP1 +2.7pp disc / +1.9pp hold,
  flips LP1 net positive both windows) but holdout n=67 — noise-grade, still ~10pp short.
- **Breadth filter** neutral-to-harmful.
- **Cautionary example:** LP1 with all three filters shows 47.3% on discovery and
  26.1% on holdout — discovery-only filter tuning would have manufactured a false
  "almost there" result. The locked holdout caught it.

**Conclusion:** selection filters cannot bridge the 3–15pp gap to the gate for this
family. Remaining honest levers: (1) intraday-precision entries via 5m backfill (tighter
stops raise WR without breaking the R:R gate — needs data investment), (2) earlier
profit-taking (raises WR but breaks the ≥1:2 gate — rejected by design), (3) regime
timing at portfolio level (must be pre-registered and validated forward; testing it on
these 6 holdout months is a multiple-comparisons trap), (4) accept ~45–47% at 2:1 —
already positive expectancy (+0.35–0.45R/trade) — and validate PRB2/LP2 forward in
paper months. Raw results: scratch `out/filter_results.json`.

## Reproduction

```
trading_research/strategy_research_2027/
  HOLDOUT_LOCK.md        # window lock, written before discovery inspection
  fast_signals.py        # fast canonical collector (proved equivalent)
  verify_equivalence.py  # proof suite A–E (run before trusting any collection)
  collect.py             # full-universe collection -> out/signals.jsonl
  simulate.py            # $5K capacity-constrained simulation (engine-exact)
  test_sim.py            # 11 unit tests incl. daily-loss-reset regression
  coverage_5m.py         # 5m coverage audit (data-blocked evidence)
```

Run order (venv python, `-B`): `verify_equivalence.py` → `collect.py` → `simulate.py` →
`test_sim.py`. Raw outputs live in the scratch workspace
(`%LOCALAPPDATA%\hermes\cache\scratch\strategy-research\out\`: signals.jsonl, collect_stats.json,
sim_results.json, verify_results.json) — regenerate via the commands above; scratch is pruned after
24 h idle, the harness in-repo is the durable artifact.

## Honesty notes

- **Verified:** detector equivalence (260+260+260+160 checks), sim engine conventions (11 unit
  tests, red→green on the regression), collection completeness (560/560, 0 errors), nocap
  invariance across the bug fix, artifact sensitivity (98 flagged symbols; PRB2 holdout survives
  exclusion at 51.52% — the artifact symbols were a *drag*, not the source, of the October spike).
- **Assumed/documented:** same-day resolution order, carryover risk reservation, score-ordered
  candidate priority, forced closes at window end (sim-only conventions, all listed in the
  simulate.py docstring); 2¢ slip on gap-up entries (market-like) vs none on limit fills.
- **Not done:** no parameter tuning after holdout inspection; no new hypotheses proposed; no
  re-runs of falsified 5-minute configurations; production code untouched (research harness is
  additive under `trading_research/`).