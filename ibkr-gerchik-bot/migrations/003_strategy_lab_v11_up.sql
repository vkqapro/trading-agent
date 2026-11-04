INSERT OR IGNORE INTO schema_migrations(version) VALUES ('003_strategy_lab_v11');

CREATE TABLE IF NOT EXISTS strategy_lab_order_events (
    run_id TEXT NOT NULL REFERENCES strategy_lab_runs(run_id) ON DELETE CASCADE,
    order_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    timestamp TEXT,
    payload_json TEXT NOT NULL,
    PRIMARY KEY(run_id, order_id, event_sequence)
);

CREATE INDEX IF NOT EXISTS idx_strategy_lab_order_events_run_time
    ON strategy_lab_order_events(run_id, timestamp, order_id);
