# Strategy Research 2027-01-01 — LP/PRB full-universe evaluation

Research harness for the gates in `docs/STRATEGY_RESEARCH_PROMPT.md`
($5K sleeve · 5% daily risk · >50% net win rate · R:R ≥ 1:2 · LONG-only).
Results & verdict: **`docs/STRATEGY_RESEARCH_RESULTS_2027.md`** (TL;DR: no strategy passes).

Research only — nothing here places orders, arms workers, or touches production code.

## Files

| File | Role |
|---|---|
| `HOLDOUT_LOCK.md` | Window lock written BEFORE any discovery result was inspected. Discovery ≤ 2026-06-30; holdout 2026-07-01 → 2026-12-31. Verdicts come from the holdout; no tuning after inspection. |
| `fast_signals.py` | Fast canonical signal collector. Same pure functions as production (`dashboard_react.market_screener._detect_signals/_pivot_levels/_passes_filters`, via the `lp_prb` adapter's frame contract), vectorized pivots + precomputed causal `_add_metrics`. 560 symbols in ~207 s (canonical path ≈ 41 h single-core). `entry_day_partial=True` as-of semantics — no entry-day-close look-ahead. |
| `verify_equivalence.py` | Proof suite that the fast path IS the canonical path: A metrics prefix-stability, B pivot equality, C full-dict signal equality (signal-rich + blind samples), D one-pass vs per-strategy, E data integrity. **Run before trusting any collection.** Last run 2027-01-01: all checks passed (260/260/260/160). |
| `collect.py` | Full-universe collection → `out/signals.jsonl` + `out/collect_stats.json` (14 workers). Universe: `config/STOCK_SYMBOLS.csv`. |
| `simulate.py` | $5K capacity-constrained portfolio simulation, engine-exact (`src/paper_desk/engine.py` budget/size/cash + `replay.py::settle()` adverse-first exits, gap-through penalty, FEES $2/round trip, SLIP 2¢/share). Sim-only conventions documented in its docstring. |
| `test_sim.py` | 11 unit tests for the simulation (exits, budget, sizing, forced closes, daily-loss-reset regression). All green. |
| `coverage_5m.py` | 5m bar coverage audit — the evidence that intraday registry strategies are data-blocked (0/593 symbols cover discovery; 162/593 cover holdout). |

## Run order

```bash
cd <repo>
PY=../.venv/Scripts/python.exe   # from trading_research/strategy_research_2027
$PY -B verify_equivalence.py     # must pass before collecting
$PY -B collect.py                # ~4 min, writes out/
$PY -B simulate.py               # ~1 min, writes out/sim_results.json
$PY -B test_sim.py               # 11 tests
```

Outputs (`out/`) are regenerable and gitignored-by-convention (scratch): the durable artifacts
are this harness + `docs/STRATEGY_RESEARCH_RESULTS_2027.md`.

## Known pitfalls (hit during the 2027-01-01 run)

- **Daily budget reset**: the engine's `budget()` covers *today's* closed losses only. A simulation
  that carries `day_losses` across days silently kills the account after the first cumulative $250
  of losses (it pins `available` at 0 forever). This bug produced invalid first-pass capped results;
  `test_daily_loss_reset` is the regression lock.
- Exits must resolve on EVERY trading day, not just candidate days (positions carried between
  signals would otherwise ride to forced window-end closes).
- `size_zero` vs `budget_exhausted`: with `available ≤ FEES` the engine's qty formula goes negative —
  label it budget, not sizing, or the reject histogram misleads.
- Verify before trusting speed: never run the fast collector without a passing `verify_equivalence.py`.