CREATE TABLE agent_proposals (
    id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    action TEXT NOT NULL,
    expected_revision INTEGER NOT NULL,
    target_digest TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    payload_digest TEXT NOT NULL,
    impact_summary_json JSONB NOT NULL,
    rationale TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','expired','executed','failed')),
    proposed_by_actor_type TEXT NOT NULL,
    proposed_by_id TEXT NOT NULL,
    proposed_by_name TEXT NOT NULL,
    decided_by_user_id TEXT REFERENCES auth_users(id),
    decision_note TEXT,
    web_review_path TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    executed_at TEXT,
    receipt_json JSONB
);
CREATE INDEX idx_agent_proposals_pending ON agent_proposals(status, expires_at);
CREATE INDEX idx_agent_proposals_created ON agent_proposals(created_at DESC, id DESC);
CREATE INDEX idx_agent_proposals_target ON agent_proposals(target_type, target_id);
CREATE INDEX idx_agent_proposals_actor ON agent_proposals(proposed_by_id, created_at DESC);
