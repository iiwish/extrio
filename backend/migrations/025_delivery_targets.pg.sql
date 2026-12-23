CREATE TABLE delivery_targets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('postgres','mysql')),
    host TEXT NOT NULL,
    port INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
    database_name TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    username TEXT NOT NULL,
    password_encrypted TEXT,
    ssl_mode TEXT NOT NULL DEFAULT 'require' CHECK (ssl_mode IN ('require','prefer','disable')),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    last_tested_at TEXT,
    last_test_ok BOOLEAN,
    last_test_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((kind='mysql' AND schema_name='') OR (kind='postgres' AND schema_name<>''))
);

ALTER TABLE sinks DROP CONSTRAINT sinks_type_check;
ALTER TABLE sinks ADD CONSTRAINT sinks_type_check CHECK (
    type IN ('webhook','postgres_sink','mysql_sink','parquet_directory_sink','duckdb_snapshot_sink','s3_parquet_sink')
);
ALTER TABLE sinks ADD COLUMN delivery_target_id TEXT REFERENCES delivery_targets(id) ON DELETE RESTRICT;
ALTER TABLE sinks ADD CHECK (delivery_target_id IS NULL OR (type IN ('postgres_sink','mysql_sink') AND secret_encrypted IS NULL));
CREATE INDEX idx_sinks_delivery_target ON sinks(delivery_target_id) WHERE delivery_target_id IS NOT NULL;
