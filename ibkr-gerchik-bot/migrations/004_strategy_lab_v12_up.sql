INSERT OR IGNORE INTO schema_migrations(version) VALUES ('004_strategy_lab_v12');

CREATE TABLE IF NOT EXISTS strategy_lab_comparisons (
    comparison_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_strategy_lab_comparisons_status_created
    ON strategy_lab_comparisons(status, created_at DESC);
