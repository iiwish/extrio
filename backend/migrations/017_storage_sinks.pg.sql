ALTER TABLE sinks DROP CONSTRAINT sinks_type_check;
ALTER TABLE sinks ADD CONSTRAINT sinks_type_check CHECK (type IN ('webhook','postgres_sink','parquet_directory_sink','duckdb_snapshot_sink','s3_parquet_sink'));

CREATE TABLE item_archives (
    item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    archive_id TEXT NOT NULL,
    archived_at TEXT NOT NULL
);
