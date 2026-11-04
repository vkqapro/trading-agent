INSERT OR IGNORE INTO schema_migrations(version) VALUES ('006_strategy_lab_v143b');

CREATE TABLE IF NOT EXISTS strategy_lab_dataset_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    manifest_hash TEXT NOT NULL UNIQUE,
    manifest_path TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    last_completed_session TEXT,
    data_as_of TEXT NOT NULL,
    created_at TEXT NOT NULL,
    disk_bytes INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS strategy_lab_dataset_snapshot_entries (
    snapshot_id TEXT NOT NULL REFERENCES strategy_lab_dataset_snapshots(snapshot_id),
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    role TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    bars INTEGER NOT NULL,
    data_start TEXT NOT NULL,
    data_end TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    PRIMARY KEY(snapshot_id, symbol, role)
);
CREATE INDEX IF NOT EXISTS idx_strategy_lab_snapshot_entries_hash ON strategy_lab_dataset_snapshot_entries(content_hash);
CREATE TABLE IF NOT EXISTS strategy_lab_run_snapshot_refs (
    run_id TEXT NOT NULL REFERENCES strategy_lab_runs(run_id) ON DELETE CASCADE,
    snapshot_id TEXT NOT NULL REFERENCES strategy_lab_dataset_snapshots(snapshot_id),
    role TEXT NOT NULL,
    PRIMARY KEY(run_id, role)
);
