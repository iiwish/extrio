CREATE TABLE agent_tokens (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('administrator','engineer','reviewer','viewer')),
    scopes_json JSONB NOT NULL,
    created_by_user_id TEXT NOT NULL REFERENCES auth_users(id),
    expires_at TEXT,
    revoked_at TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_agent_tokens_created_by_user_id ON agent_tokens(created_by_user_id);
CREATE INDEX idx_agent_tokens_created_at ON agent_tokens(created_at DESC);
