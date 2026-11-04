# Performance Analysis Symbol-Switch Audit

**Date:** 2026-11-03  
**Application:** `http://127.0.0.1:8560/`  
**Scope:** standalone Strategy Lab candle chart and Performance Analysis.

## Reproduction

The original sequence was:

1. Select `SPY`.
2. Open `Performance`.
3. Select `AAPL`.
4. Open `Performance` again.

The UI initially selected the first matching 1D snapshot returned by the API. That caused SPY to use a 180-bar `TEST` fixture instead of the validated 1,254-bar IBKR snapshot. AAPL also used a 180-bar `TEST` fixture. Both fixtures produced zero trades, so the Performance Analysis appeared identical.

## Live evidence before repair

| Symbol | Snapshot selected | Provider | Bars | Performance result |
|---|---|---|---:|---|
| SPY | `SNAP-efbd9f95f206b0b058d0bc72` | TEST | 180 | Gross profit 0.00; Net P&L 0.00; 0 wins |
| AAPL | `SNAP-90bf7d206f8a925ba96316a6` | TEST | 180 | Gross profit 0.00; Net P&L 0.00; 0 wins |

## Repair

Updated [strategy_lab/frontend/index.html](C:/Users/Vitaly/Documents/GitHub/trading-agent/ibkr-gerchik-bot/strategy_lab/frontend/index.html) so symbol selection:

- excludes corrupted snapshots;
- requires a validated IBKR-backed 1D snapshot;
- prefers the largest validated snapshot when multiple valid snapshots exist;
- never presents `TEST` fixtures as research performance data;
- clears the previous chart and report when no validated snapshot exists;
- shows an explicit unavailable state instead of stale or zero-filled metrics.

## Live evidence after repair

| Symbol | Snapshot selected | Provider | Bars | Performance result |
|---|---|---|---:|---|
| SPY | `SNAP-c798d219999145ee876e6c4b` | `IBKR_TWS_RESEARCH_CLIENT` | 1,254 | Gross profit 4303.57; Gross loss 2094.45; Profit factor 2.055; Net P&L 2209.12; 7 winning trades; 41.18% |
| AAPL | none | none | 0 | `No validated immutable snapshot is available for this symbol` |

SPY date range after repair: `2021-11-03 - 2026-11-02`.

AAPL date state after repair: `No validated snapshot`.

Screenshots:

- [SPY Performance Analysis before the AAPL switch](C:/Users/Vitaly/ego/strategy-ui-performance-20261103/spy-performance-fixed.png)
- [AAPL unavailable state after the AAPL switch](C:/Users/Vitaly/ego/strategy-ui-performance-20261103/performance-final.png)

## Safety

- Broker orders: 0.
- Production services contacted: 0.
- Production databases read: 0.
- Research worker restarted: 0.
- SPY historical data redownloaded: 0.

## Status

**FIXED / PARTIAL DATA AVAILABILITY** — SPY now shows the validated IBKR Performance Analysis. AAPL is correctly identified as unavailable because no validated immutable IBKR 1D snapshot exists for it; its test fixture is no longer exposed as research performance.
