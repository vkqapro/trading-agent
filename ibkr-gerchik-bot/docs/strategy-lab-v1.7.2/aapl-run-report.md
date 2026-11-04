# AAPL Backtest Run Report

**Date:** 2026-11-03  
**Application:** `http://127.0.0.1:8560/`  
**Browser validation:** ego-browser live run.

## Requested workflow

The following steps were executed in the standalone Strategy Lab UI:

1. Open Strategy Lab.
2. Select `AAPL`.
3. Select `Gaussian Channel`.
4. Open Settings.
5. Confirm parameters:
   - Initial capital: `10000`
   - Commission: `1`
   - Slippage: `0`
   - Poles: `4`
   - Sampling period: `144`
   - TR multiplier: `1.414`
6. Click `Run frozen backtest`.
7. Open `Performance`.
8. Open `Trades`.

## Result

AAPL cannot run yet because there is no validated immutable IBKR 1D snapshot for AAPL.

The UI now reports:

> Backtest unavailable: no validated immutable snapshot

Performance and Trades report:

> No validated immutable snapshot is available for this symbol. Performance analysis is unavailable until a validated research dataset is selected.

The selected snapshot is empty, the prior SPY snapshot is cleared, and the previous chart/equity data is cleared. The AAPL `TEST` fixtures are not used.

## Root cause

The research snapshot inventory contains AAPL 1D `TEST` fixtures, but no validated `IBKR_TWS_RESEARCH_CLIENT` AAPL 1D immutable snapshot. Those test fixtures previously produced empty zero-result performance data and made AAPL appear to behave like SPY.

## Repair

Symbol selection now:

- accepts only non-corrupted validated IBKR-backed 1D snapshots;
- rejects `TEST` fixtures for research replay;
- clears stale chart/report state when no valid snapshot exists;
- makes `Run`, `Replay`, and strategy changes explicitly report the missing snapshot.

## Safety

- Broker orders: 0.
- Production calls: 0.
- Production services restarted: 0.
- Historical requests initiated by this UI test: 0.
- Existing SPY snapshot modified: 0.

## Final status

**BLOCKED_DATA_VALIDATION** — AAPL requires a validated immutable IBKR historical dataset before it can be backtested.
