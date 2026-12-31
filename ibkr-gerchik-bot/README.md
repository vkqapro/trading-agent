# IBKR Gerchik Bot

Deterministic paper-trading bot for Interactive Brokers TWS / IB Gateway using Gerchik-style level strategies. Python executes the trades. NewsAPI.ai is used only as a risk filter, not as a signal generator.

## Install

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Configure `.env`

Create `.env` from `.env.template` and fill in at least:

```env
IBKR_HOST=127.0.0.1
IBKR_PORT=7497
IBKR_CLIENT_ID=1
PAPER_TRADING=true
NEWS_API_KEY=
SLACK_WEBHOOK=
RISK_PER_TRADE=0.01
MAX_DAILY_LOSS=0.02
MAX_OPEN_POSITIONS=5
```

Important:
- `PAPER_TRADING=true` is the default safety mode.
- `DRY_RUN_MODE=true` prevents real order submission even against paper TWS.
- `AUTO_GIT_PUSH=true` is optional and will commit/push workflow memory updates to `Test`.

## TWS Connection

1. Launch TWS or IB Gateway.
2. In TWS open `Edit > Global Configuration > API > Settings`.
3. Enable socket/API clients.
4. Confirm the socket port matches your `.env`.
5. Use paper trading first.

## Project Layout

```text
ibkr-gerchik-bot/
├── src/
│   ├── main.py
│   ├── config.py
│   ├── scheduler.py
│   ├── brokers/ibkr.py
│   ├── data/
│   ├── strategy/
│   ├── risk/
│   ├── execution/order_manager.py
│   ├── alerts/slack.py
│   └── jobs/
├── memory/
│   ├── TRADE_LOG.md
│   ├── RESEARCH_LOG.md
│   ├── LEVELS_LOG.md
│   └── WEEKLY_LOG.md
├── tests/
├── requirements.txt
├── .env.template
├── .gitignore
└── README.md
```

## Gerchik Strategies

### Rebound From Level
- Price approaches a strong level and rejects it.
- Confirmation candle must close back in the intended direction.
- Target is the next strong level.
- Minimum reward:risk is `3:1`.

### Breakout
- Price compresses under resistance or above support.
- Breakout must confirm with a close through the level.
- Overextended breakout candles are rejected.
- ATR room and spread filters must pass.

### One-Bar False Breakout
- A single candle pierces the level with a wick.
- It closes back inside the prior range.
- Entry is taken only after confirmation.

### Two-Bar False Breakout
- First candle creates the illusion of a real breakout.
- Second candle closes back through the level.
- Entry happens only on that recovery/failure confirmation.

### Complex False Breakout
- Price spends 3+ candles beyond the level.
- No clean impulse continuation appears.
- Price returns back through the level and confirms.

## Risk Controls

- Paper trading is enforced by default.
- No trade without stop-loss and target.
- Risk per trade is capped by `RISK_PER_TRADE`.
- Daily loss guardrail defaults to `2%`.
- Max open positions defaults to `5`.
- Weak levels, high spread, insufficient ATR room, duplicate positions, and high-risk news all block trades.

## Running Jobs

```powershell
python -m src.main --job premarket
python -m src.main --job open
python -m src.main --job intraday
python -m src.main --job eod
python -m src.main --job weekly
python -m src.main --job irs_scan --irs-mode HOURLY_SETUP_SCAN
python -m src.main --job irs_scan --irs-mode FIFTEEN_MIN_CONFIRMATION_SCAN
python -m src.main --job manual_watch --symbol SANM --entry 241.97 --stop 237.09 --target 255.22
python -m src.main --job manual_watch --symbol SANM --entry 241.97 --stop 237.09 --target 255.22 --execute
```

`manual_watch` is a one-shot validation / replay command for a single setup.
- By default it runs in simulation mode, even if `DRY_RUN_MODE=false`.
- Add `--execute` to actually submit the order to your connected paper account.
- If `--signal` is omitted, the bot infers `BUY` or `SELL` from the entry / stop / target relationship.

## Windows Task Scheduler

Use:
- `Program/script`: full path to `python.exe`
- `Add arguments`: `-m src.main --job premarket`
- `Start in`: full path to `ibkr-gerchik-bot`

Suggested cadence:
- `premarket`: weekday early morning
- `open`: shortly after the open
- `intraday`: repeated during market hours
- `eod`: after the close
- `weekly`: Friday after the close

### IBKR Flex statement catch-up

The EOD job can import historical executions through an IBKR Flex Query. Configure
the query in Account Management with a rolling period that covers the configured
lookback (7 calendar days by default), then set these values in `.env`:

```text
IBKR_FLEX_STATEMENT_ENABLED=true
IBKR_FLEX_STATEMENT_TOKEN=<local-secret>
IBKR_FLEX_STATEMENT_QUERY_ID=<query-id>
IBKR_FLEX_STATEMENT_LOOKBACK_DAYS=7
IBKR_TRADE_REPORT_DIR=C:\\Users\\Vitaly\\Documents\\GitHub\\trading-agent\\ibkr-gerchik-bot\\reports
```

The EOD job first checks the TWS Export Reports directory for the newest
`trade_report.csv`/`.txt` file, then falls back to Flex when no usable local report
is available. Configure that directory with `IBKR_TRADE_REPORT_DIR` (the default is
the repository `reports` folder). Raw Flex statements are archived under
`memory/runtime/flex_statements/`. Each successful EOD run deduplicates executions
by IBKR execution ID, reconciles statement fills to local
bracket requests, and advances its checkpoint only after reconciliation succeeds. A missed
one- or two-day connection is recovered by the rolling statement window. Missing
credentials, an unavailable statement, an overlong gap, or an unmatched fill leaves
the checkpoint unchanged and reports the issue for review; it never guesses a fill
or submits an order.

## Dashboard

The React/FastAPI dashboard visualizes the watchlist, levels, candle charts,
intraday decisions, positions, reports, and the manually controlled
Inefficiency Reclaim scanner.

```powershell
pip install -r requirements-dashboard.txt
python dashboard_react/server.py
```

Open `http://127.0.0.1:8550`. Candle charts read OHLCV bars persisted under
`memory/bars/`.

### Mobile AI Trade Desk (v2)

The mobile AI Trade Desk now exposes the control surface:

```text
https://<tailscale-host>/trading/mobile/ai-trade-desk
```

A query string is ignored by the route (for example `?v2=1` is harmless); the
mobile shell is detected from the pathname. The route hides the desktop
navigation and system controls and opens directly on AI Trade Desk, with a
horizontally scrollable section switcher offering five tabs:

- **Desk** — review proposal details, move cards between human workflow
  columns, run AI review, mark cards READY, reject cards, edit a manual
  setup, and queue a Paper order after an explicit second confirmation.
- **Heatmap** — the read-only sector heatmap (saved daily bars, equal-weight
  moves, period switcher, sector drill-down).
- **Watchlist** — current stock symbols with status, sector filter, and the
  daily change table (horizontally scrollable on phones).
- **Orders** — Orders Journal with PnL chart, filters, and the trade review
  panel (the expanded review panel stacks to a single column below 700px).
- **Reports** — generated session workbooks with download links.

All tabs fetch through the same prefix-aware API. Additional mobile tabs are
added by extending the `mobileTabs` whitelist and the switcher list in
`dashboard_react/index.html`. The recommended remote path is Tailscale Serve,
which keeps the dashboard bound to localhost and publishes it only inside the
tailnet:

```bat
run_dashboard_api.cmd
tailscale serve --bg 8550
```

On the configured `AiDesktop` node, the Hermes WebUI owns the Tailscale root
and the trading dashboard is mounted below `/trading` so the existing Hermes
mobile link continues to open Hermes:

```text
https://aidesktop.tail667965.ts.net/                 Hermes WebUI
https://aidesktop.tail667965.ts.net/trading/mobile/ai-trade-desk  AI Trade Desk v2
```

Do not publish port `8550` directly to the public internet. The server bind
address and port are configurable with `DASHBOARD_BIND_HOST` and
`DASHBOARD_PORT` when a direct network bind is explicitly required.

Paper-only and fail-closed safeguards remain in force. Live order placement is
not exposed by this mobile surface; placing a card still requires the existing
READY gate, revision check, explicit confirmation, and DRY_RUN/Paper controls.
Broker-controlled lifecycle states continue to be updated by IBKR reconciliation.

## Inefficiency Reclaim

The Inefficiency Reclaim subsystem is disabled by default and permanently
paper-only. It uses completed D1/1H/15m bars, immutable zones, forward-only
setup state, cost-aware stop-limit planning, SQLite audit persistence, and
conservative lower-timeframe replay. Enabling it does not automatically submit
orders.

See
[docs/strategies/inefficiency_reclaim.md](docs/strategies/inefficiency_reclaim.md)
for formulas, jobs, activation, safety gates, and limitations.

## Tests

```powershell
python -m unittest discover -s tests
```

The suite covers ATR, levels, level strength, breakout/false-breakout logic,
stop calculation, reward:risk validation, position sizing, news blocking,
kill-switch behavior, Inefficiency Reclaim state/idempotency, paper brackets,
and conservative replay.
