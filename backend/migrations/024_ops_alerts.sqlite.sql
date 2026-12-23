CREATE TABLE ops_alert_channels (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    secret_encrypted TEXT,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    events_json TEXT NOT NULL,
    cooldown_minutes INTEGER NOT NULL DEFAULT 30 CHECK (cooldown_minutes BETWEEN 1 AND 10080),
    last_sent_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- One coalescing outbox slot per incident. Reserve cooldown before external I/O.
CREATE TABLE ops_alert_dedup (
    channel_id TEXT NOT NULL REFERENCES ops_alert_channels(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN ('auth_expired','consecutive_failures','proxy_pool_tripped','schedule_overdue')),
    dedup_key TEXT NOT NULL,
    pending_at TEXT,
    last_sent_at TEXT,
    PRIMARY KEY(channel_id,event_type,dedup_key)
);
CREATE INDEX ops_alert_pending ON ops_alert_dedup(pending_at) WHERE pending_at IS NOT NULL;
