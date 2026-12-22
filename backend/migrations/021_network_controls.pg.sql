CREATE TABLE proxy_pools (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('tunnel','static_pool')),
    enabled BOOLEAN NOT NULL,
    default_rps_per_egress DOUBLE PRECISION NOT NULL CHECK (default_rps_per_egress > 0 AND default_rps_per_egress <= 32),
    max_concurrency_per_egress INTEGER NOT NULL CHECK (max_concurrency_per_egress BETWEEN 1 AND 32),
    sticky_ttl_seconds INTEGER NOT NULL CHECK (sticky_ttl_seconds BETWEEN 0 AND 86400),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE proxy_endpoints (
    id TEXT PRIMARY KEY,
    pool_id TEXT NOT NULL REFERENCES proxy_pools(id) ON DELETE CASCADE,
    scheme TEXT NOT NULL CHECK (scheme IN ('http','https','socks5')),
    host TEXT NOT NULL,
    port INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
    region_tag TEXT,
    auth_encrypted TEXT,
    state TEXT NOT NULL CHECK (state IN ('healthy','degraded','tripped','disabled')),
    cooldown_until TEXT,
    consecutive_transport_errors INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX proxy_endpoints_pool ON proxy_endpoints(pool_id, state);
CREATE TABLE platform_network_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    http_slots INTEGER NOT NULL DEFAULT 8 CHECK (http_slots BETWEEN 1 AND 32),
    browser_slots INTEGER NOT NULL DEFAULT 2 CHECK (browser_slots BETWEEN 1 AND 8),
    ai_slots INTEGER NOT NULL DEFAULT 2 CHECK (ai_slots BETWEEN 1 AND 16),
    default_host_max_concurrency INTEGER NOT NULL DEFAULT 4 CHECK (default_host_max_concurrency BETWEEN 1 AND 32),
    default_host_max_rps DOUBLE PRECISION NOT NULL DEFAULT 4 CHECK (default_host_max_rps > 0 AND default_host_max_rps <= 32)
);
ALTER TABLE collectors ADD COLUMN egress_policy_json JSONB NOT NULL DEFAULT '{"mode":"direct"}';
ALTER TABLE collectors ADD COLUMN rate_limit_override_json JSONB;
ALTER TABLE runs ADD COLUMN egress_summary_json JSONB;
ALTER TABLE worker_instances ADD COLUMN slots_json JSONB;
