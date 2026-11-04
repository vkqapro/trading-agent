# Strategy Lab UI Audit

Date: 2026-11-03  
Target: `http://127.0.0.1:8560/`  
Scope: Read-only standalone Strategy Lab UI inspection. No production services, APIs, databases, logs, or broker actions were used.

## Executive assessment

The UI is operational but not presentation-ready. The strongest problems are stale product labeling, broken UTF-8 rendering, an outdated symbol selector, weak information hierarchy, and no visible integration of the active 396-instrument backfill job. The page looks like an old V1.6 prototype while the standalone research system is running the V1.7.2 workflow.

## Evidence observed

### 1. Broken character encoding

The rendered page displays mojibake in user-facing text:

- `INDEPENDENT RESEARCH APPLICATION Â· V1.6`
- `Chart-first workspace Â· simulation only Â· production branch not connected`
- `Loading cache coverageâ€¦`
- `Loadingâ€¦`

This is visible in the DOM text and in the screenshot, not just a source-code inspection issue. The HTML source contains the same corrupted byte sequences in the strings.

### 2. Stale version and stale workflow messaging

The document title and eyebrow still identify the application as `Strategy Lab V1.6`. The page also says that genuine IBKR history is unavailable until a collector command is run, while the current workflow already has a validated five-year SPY snapshot and an authorized standalone universe worker running.

The visible status is therefore misleading even though the API health badge reports `STANDALONE READY`.

### 3. Outdated symbol selector

The main Symbol selector contains only:

`SPY`, `AAPL`, `MSFT`, `NVDA`, `AMD`, `AMAT`

The confirmed V1.7.2 immutable research manifest contains 396 instruments. The selector is still the old six-symbol development fixture and does not represent the active research universe.

### 4. Active backfill is invisible

The page has no visible card or route for the current V1.7.2 job, including:

- job ID;
- worker status;
- completed, pending, and failed counts;
- current symbol;
- historical request count;
- last request time;
- checkpoint path;
- pacing state;
- resume availability.

This is a major mismatch for a research application whose most important current operation is a durable, resumable historical backfill.

### 5. Poor information hierarchy and density

The page leads with a large chart area and generic controls, while operationally important research state is pushed into a long, low-signal drawer. The historical coverage list is rendered as a very long flat list, and snapshot entries are visually similar to buttons without clear grouping by symbol, date range, provider, validation state, or immutability.

The safety message is useful but visually separated from the data provenance and worker status that should accompany it.

### 6. Narrow viewport usability is weak

At the browser's narrow in-app viewport (approximately 643 CSS pixels wide), the page becomes a tall single-column layout. It technically avoids document-level horizontal overflow, but the header and control row become cramped, the large chart dominates the first screen, and the research drawer appears far below the primary analysis surface. The screenshot makes the page feel clipped and unfinished because important context is below the fold and the heading copy is long and noisy.

### 7. Accessibility and semantics are thin

The main navigation tabs are buttons without an explicit tablist/tab/tabpanel relationship. The snapshot list uses full-width buttons styled as rows, but has no visible selected-state label or compact metadata hierarchy. Several controls have labels only through surrounding text rather than explicit accessible names. The page has no clear landmark or heading structure for the research status, backfill, snapshots, and backtest sections.

## Runtime result

- Page load: passed.
- Standalone health badge: `STANDALONE READY`.
- Browser console warnings/errors during inspection: none observed.
- UI source changed during this audit: no.
- Production interaction: 0.
- Broker orders: 0.

## Recommended repair scope

1. Replace all corrupted strings with valid UTF-8 text and update the app label to V1.7.2.
2. Add a compact research command center at the top: validated SPY snapshot, current backfill job, progress counts, pacing state, and checkpoint/resume state.
3. Load the confirmed manifest dynamically for symbol selection; keep the six-symbol fixture clearly separated as legacy/demo data.
4. Rework the page into clear sections: Backfill status, Frozen datasets, Backtest controls, Results, and Safety boundary.
5. Make snapshot rows compact and provenance-first, with explicit validated/IBKR/date-range badges.
6. Add responsive behavior for narrow widths: stacked header, full-width controls, compact metric cards, and a dedicated scroll region for long coverage lists.
7. Add explicit tab semantics and accessible labels for controls and result panels.
8. Add standalone UI tests for version text, encoding, manifest symbol loading, backfill progress rendering, snapshot selection, and narrow viewport layout.

## Repair applied

The standalone frontend was rebuilt around the inspected TradingView reference pattern while preserving the existing research-only API behavior:

- TradingView-style dark workspace with compact top command bar, left tool rail, dominant chart, right research sidebar, and bottom strategy report.
- Correct UTF-8-safe user-facing strings and current `V1.7.2` labeling.
- Dynamic symbol selector populated from the active research job, with the validated SPY snapshot retained as the initial selection.
- Visible frozen snapshot provenance and validated IBKR badges.
- Research sidebar with Watchlist, Historical Backfill, and Safety views.
- Live backfill progress using the standalone research endpoint, including job ID, status, completed/pending/failed counts, current symbol, and request count.
- Fixed viewport sizing and narrow-layout rules so the strategy report is visible instead of being pushed below an oversized sidebar.
- Preserved offline backtest, snapshot selection, replay, optimization, settings, and zero-order safety behavior.

## Validation after repair

- Browser page title: `Strategy Lab V1.7.2`.
- Standalone health: `STANDALONE READY`.
- Selected symbol: `SPY`.
- Symbol options: 397, consisting of SPY plus the 396-symbol research universe.
- Research universe count: 396.
- Backfill state observed: `RUNNING`, 35 completed, 361 pending, 0 failed.
- Research tab: passed; live job details rendered.
- Safety tab: passed; offline/research/zero-order boundary rendered.
- Document scroll width matched the browser viewport during the final check.
- Browser console/runtime errors: none observed.

## Status

`UI_REPAIRED_AND_BROWSER_VALIDATED` — the Strategy Lab UI now follows the requested TradingView-inspired layout and exposes the standalone research workflow clearly. This is a visual and interaction adaptation, not a copy of TradingView's proprietary implementation or live broker functionality.
