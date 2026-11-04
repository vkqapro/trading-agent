CREATE TABLE IF NOT EXISTS strategy_lab_ingestion_jobs (
    ingestion_id TEXT PRIMARY KEY,
    idempotency_key TEXT,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_strategy_lab_ingestion_created ON strategy_lab_ingestion_jobs(created_at);
-- The unique idempotency index is created by StrategyLabStore.initialize()
-- after it has added the column to older V1.3 tables.

-- Optimization lifecycle columns are added idempotently by StrategyLabStore
-- for databases created by earlier migrations.
-- StrategyLabStore also adds the nullable optimization idempotency column and
-- its partial unique index so retries cannot create duplicate experiments.
