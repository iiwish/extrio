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
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    last_tested_at TEXT,
    last_test_ok INTEGER CHECK (last_test_ok IN (0,1)),
    last_test_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((kind='mysql' AND schema_name='') OR (kind='postgres' AND schema_name<>''))
);

PRAGMA legacy_alter_table=ON;
ALTER TABLE sinks RENAME TO sinks_legacy;
CREATE TABLE sinks (
    id TEXT PRIMARY KEY,
    collector_id TEXT NOT NULL REFERENCES collectors(id),
    type TEXT NOT NULL CHECK (type IN ('webhook','postgres_sink','mysql_sink','parquet_directory_sink','duckdb_snapshot_sink','s3_parquet_sink')),
    url TEXT NOT NULL,
    secret_encrypted TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivery_target_id TEXT REFERENCES delivery_targets(id) ON DELETE RESTRICT,
    CHECK (delivery_target_id IS NULL OR (type IN ('postgres_sink','mysql_sink') AND secret_encrypted IS NULL))
);
INSERT INTO sinks (id,collector_id,type,url,secret_encrypted,enabled,version,created_at,updated_at)
    SELECT id,collector_id,type,url,secret_encrypted,enabled,version,created_at,updated_at FROM sinks_legacy;
DROP TABLE sinks_legacy;
CREATE INDEX idx_sinks_collector ON sinks(collector_id, created_at DESC);
PRAGMA legacy_alter_table=OFF;
CREATE INDEX idx_sinks_delivery_target ON sinks(delivery_target_id) WHERE delivery_target_id IS NOT NULL;
