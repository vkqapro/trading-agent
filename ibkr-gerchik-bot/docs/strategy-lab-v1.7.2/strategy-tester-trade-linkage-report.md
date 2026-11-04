# Strategy Lab Strategy Tester alignment report

Date: 2026-11-03

## Scope

The requested TradingView page was inspected interactively, including its Performance Analysis, List of Trades, chart markers, and the `Show on chart` action.  This report describes a standalone Strategy Lab UI change only.  It does not use production services, production data stores, broker orders, or live historical requests.

## Why the requested surface was absent

Strategy Lab previously rendered a frozen backtest chart and a high-level performance view, but its report area did not expose the actual per-trade ledger.  More importantly, there was no bidirectional link between a backtest trade and its entry/exit candles.  The page therefore could show a valid aggregate result while giving no way to inspect the individual transactions that produced it.

## Implemented standalone UI behavior

`strategy_lab/frontend/index.html` now provides the following from the selected immutable snapshot and the current offline backtest result:

1. A TradingView-inspired **Performance analysis** surface with total P&L, total return, maximum drawdown, profitable-trade ratio, profit factor, cumulative equity curve, gross profit/loss, commission, and closed-trade count.
2. A full **List of trades** below the chart with stable backtest trade IDs, side, entry date/price, exit date/price, size, net P&L, return, and separate **Entry** / **Exit** focus actions.
3. Entry (`▲`) and exit (`▼`) markers placed on the daily candle chart from the same frozen trade ledger used to populate the table.  The marker labels contain the corresponding trade identifier.
4. Clicking an Entry or Exit action re-renders a bounded candle window centred on that event, visually selects the ledger row, redraws the matching marker, and reports the focused trade/date in the standalone status bar.
5. Marker overlays follow range changes and chart resizing.  No values are fabricated: all shown figures are derived from the current offline backtest response.

The result deliberately follows the interaction model rather than copying TradingView branding, proprietary settings, or unavailable metrics.  Fields the offline engine does not produce are not invented.

## Browser evidence

### Reference behavior inspected

The TradingView reference showed:

- Strategy Tester Performance Analysis with key statistics, cumulative P&L, analysis tabs, and trade-analysis tabs.
- List of Trades with entry/exit details and per-event `Show on chart` actions.
- Chart panning/focus to the selected entry or exit marker after `Show on chart`.

### Strategy Lab verification

Standalone server lifecycle:

- Safely stopped the verified standalone PID `36420`.
- Started the repaired standalone Strategy Lab server as PID `10484`.
- Health result: `status=ok`, `application=strategy_lab`, `production_interaction=false`.

SPY immutable result used for verification:

- Snapshot: `SNAP-c798d219999145ee876e6c4b`
- Provider: `IBKR_TWS_RESEARCH_CLIENT`
- Bars: `1,254`
- Closed trades: `17`
- Total P&L: `+2209.12 USD`
- Profit factor: `2.055`
- Ledger focus verification: selecting trade `SPY-LONG-12` Entry changed the chart window to `2025-02-24 - 2025-08-01`, focused date `2025-05-13`, and selected exactly one ledger row.

AAPL immutable result used for a separate-symbol verification:

- Snapshot: `SNAP-e6929926f8487690306dbbd4`
- Provider: `IBKR_TWS_RESEARCH_CLIENT`
- Bars: `1,368`
- Closed trades: `18`
- Total P&L: `+3763.14 USD`
- Total return: `37.63%`
- Profit factor: `1.824`
- Ledger focus verification: selecting trade `AAPL-LONG-18` Exit changed the chart window to `2026-08-17 - 2026-11-03`, focused date `2026-11-03`, and selected exactly one ledger row.

Captured screenshots are retained outside the repository in the browser task workspace:

- `C:\Users\Vitaly\ego\strategy-tester-reference-20261103\reference-performance.png`
- `C:\Users\Vitaly\ego\strategy-tester-reference-20261103\reference-trade-focused.png`
- `C:\Users\Vitaly\ego\strategy-tester-reference-20261103\strategy-lab-performance-after.png`
- `C:\Users\Vitaly\ego\strategy-tester-reference-20261103\strategy-lab-aapl-trade-focused-after.png`

## Automated test

The existing standalone snapshot-button regression suite was executed using the isolated Strategy Lab dependencies:

```text
2 passed in 1.02s
```

## Safety

- Production files modified: `0`
- Production services restarted: `0`
- Production APIs called: `0`
- Production database reads: `0`
- IBKR historical requests: `0`
- Broker orders, changes, or cancellations: `0`

## Result

COMPLETE for the requested Strategy Tester trade-to-chart UI linkage.  The UI is available at `http://127.0.0.1:8560/` while the standalone Strategy Lab process remains running.
