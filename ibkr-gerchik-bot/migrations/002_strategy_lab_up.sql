CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT OR IGNORE INTO schema_migrations(version) VALUES ('002_strategy_lab');

CREATE TABLE IF NOT EXISTS strategy_lab_runs (
    run_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    mode TEXT NOT NULL CHECK(mode IN ('single','independent_batch','portfolio')),
    status TEXT NOT NULL,
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    strategy_id TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    strategy_hash TEXT NOT NULL,
    parameters_json TEXT NOT NULL,
    config_json TEXT NOT NULL,
    universe_snapshot_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    metrics_json TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    error_json TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_strategy_lab_runs_status_created
    ON strategy_lab_runs(status, created_at DESC);

CREATE TABLE IF NOT EXISTS strategy_lab_run_symbols (
    run_id TEXT NOT NULL REFERENCES strategy_lab_runs(run_id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    contract_id TEXT NOT NULL,
    status TEXT NOT NULL,
    data_fingerprint TEXT,
    data_start TEXT,
    data_end TEXT,
    metrics_json TEXT,
    error_code TEXT,
    error_message TEXT,
    PRIMARY KEY(run_id, contract_id)
);

CREATE INDEX IF NOT EXISTS idx_strategy_lab_run_symbols_run_status
    ON strategy_lab_run_symbols(run_id, status, symbol);

CREATE TABLE IF NOT EXISTS strategy_lab_trades (
    trade_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES strategy_lab_runs(run_id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_time TEXT NOT NULL,
    entry_price REAL NOT NULL,
    exit_time TEXT,
    exit_price REAL,
    quantity REAL NOT NULL,
    gross_pnl REAL,
    net_pnl REAL,
    commission REAL NOT NULL DEFAULT 0,
    exit_reason TEXT,
    flags_json TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_strategy_lab_trades_run_symbol_time
    ON strategy_lab_trades(run_id, symbol, entry_time);

CREATE TABLE IF NOT EXISTS strategy_lab_equity_points (
    run_id TEXT NOT NULL REFERENCES strategy_lab_runs(run_id) ON DELETE CASCADE,
    timestamp TEXT NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    drawdown REAL NOT NULL,
    benchmark_spy REAL,
    benchmark_buy_hold REAL,
    PRIMARY KEY(run_id, timestamp)
);

CREATE TABLE IF NOT EXISTS strategy_lab_optimization_trials (
    optimization_id TEXT NOT NULL,
    trial_number INTEGER NOT NULL,
    parameters_json TEXT NOT NULL,
    train_metrics_json TEXT NOT NULL,
    validation_metrics_json TEXT NOT NULL,
    oos_metrics_json TEXT NOT NULL,
    status TEXT NOT NULL,
    error_message TEXT,
    PRIMARY KEY(optimization_id, trial_number)
);

CREATE TABLE IF NOT EXISTS strategy_lab_optimizations (
    optimization_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
