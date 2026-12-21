PRAGMA legacy_alter_table=ON;
ALTER TABLE sinks RENAME TO sinks_legacy;
CREATE TABLE sinks (
    id TEXT PRIMARY KEY,
    collector_id TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('webhook','postgres_sink','parquet_directory_sink','duckdb_snapshot_sink','s3_parquet_sink')),
    url TEXT NOT NULL,
    secret_encrypted TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (collector_id) REFERENCES collectors(id)
);
INSERT INTO sinks SELECT * FROM sinks_legacy;
DROP TABLE sinks_legacy;
CREATE INDEX idx_sinks_collector ON sinks(collector_id, created_at DESC);
PRAGMA legacy_alter_table=OFF;

CREATE TABLE item_archives (
    item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    archive_id TEXT NOT NULL,
    archived_at TEXT NOT NULL
);
