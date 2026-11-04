# Strategy Lab Candle Chart Element Audit

**Audit date:** 2026-11-03  
**Application:** `http://127.0.0.1:8560/`  
**Browser task:** `strategy-ui-chart-audit`  
**Scope:** standalone Strategy Lab UI only; no Browser UAT against production services.

## Result

The candle-chart controls were exercised live through ego-browser after the frontend repair. The previously inert chart controls now provide observable local behavior and truthful status feedback. The final browser screenshot is [chart-audit-final.png](C:/Users/Vitaly/ego/strategy-ui-chart-audit-20261103/chart-audit-final.png).

## Control verification

| Area | Elements exercised | Result | Evidence |
|---|---|---|---|
| Symbol selector | SPY → AAPL → SPY | PASS | AAPL changed the selected symbol and chart OHLC; SPY restored successfully. |
| Strategy selector | Gaussian Channel → BMSB → Gaussian Channel | PASS | Each selection triggered an offline replay; no broker interaction. |
| Range selector | 1D, 5D, 1M, 3M, 6M, YTD, 1Y, 5Y, All | PASS | Active state and chart date range changed; each emitted `<range> plotted`. |
| Timeframe selector | 1D, 1W, 1H | PASS WITH LIMIT | 1D is active. 1W/1H are rejected with an explicit daily-dataset availability message and 1D remains selected. |
| Crosshair | pointer movement | PASS | Crosshair rail state selected and interaction canvas changed. |
| Horizontal line | chart click | PASS | `horizontal line placed`; canvas changed. |
| Trendline | two chart clicks | PASS | `trendline placed`; canvas changed. |
| Shapes | chart click | PASS | `shape placed`; canvas changed. |
| Text | chart click | PASS | `annotation placed`; canvas changed. |
| Measure | two chart clicks | PASS | `measurement placed`; measurement annotation rendered. |
| Zoom | chart click | PASS WITH LIMIT | Tool selection and status work; frozen chart remains fully visible because no client-side zoom/pan dataset is exposed. |
| Magnet | button selection | PASS WITH LIMIT | Tool selection is visible; snapping semantics are not implemented. |
| Help | button selection | PASS | Help status is visible. |
| Snapshot | Snapshot button | PASS | Status became `chart PNG snapshot prepared`; screenshot download path was exercised. |
| Expand | Expand button | PASS | Fullscreen entered; fullscreen was exited with `document.exitFullscreen()`. |
| RTH/USD display toggles | toolbar buttons | PASS | Active visual state and status behavior were exercised; no data mutation occurs. |
| Add symbol | `+` button | PASS | Watchlist/search surface is focused and reports `Search the research universe to add a symbol`. |
| Settings | Settings / Close | PASS | Dialog opened and closed; focus returned to the Settings control. |
| Refresh | Refresh button | PASS | Standalone data reload completed and backfill status remained available. |

## Repairs verified

The repaired implementation is in [strategy_lab/frontend/index.html](C:/Users/Vitaly/Documents/GitHub/trading-agent/ibkr-gerchik-bot/strategy_lab/frontend/index.html). It adds:

- a correctly bounded interaction canvas that no longer intercepts the range footer;
- local chart-tool drawing and annotation state;
- range slicing against the currently selected frozen daily result;
- immutable-snapshot lookup and offline replay when the symbol changes;
- strategy replay on strategy selection;
- PNG snapshot generation;
- truthful unavailable messages for unsupported intraday/weekly views;
- Add-symbol focus behavior and display-mode state feedback.

## Data and truthful behavior boundaries

The currently validated research dataset is daily (`1D`). Therefore 1W and 1H are intentionally not fabricated or silently resampled. The chart keeps the 1D selection and explains the limitation. `YTD` maps to the available frozen research window in this implementation because the source result is a fixed historical dataset rather than a live rolling feed; this is visible as a plotted state but should be refined to a true calendar-year slice if YTD semantics are required.

Drawing controls currently provide functional local visual annotations for chart review. They are not yet a complete TradingView-equivalent drawing engine: drawings are not persisted as research objects, and full zoom/pan, magnet snapping, alerts, and multi-point editing are not implemented.

## Safety

- Broker orders: 0.
- Production services contacted: 0.
- Production processes restarted: 0.
- Production configuration changed: 0.
- Research worker: not restarted or interrupted.
- Existing immutable research snapshots: preserved.

## Final status

**PARTIAL — candle-chart controls audited and repaired; advanced TradingView semantics remain intentionally out of scope for the current daily frozen-data surface.**
