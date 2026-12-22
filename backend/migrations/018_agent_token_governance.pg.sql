ALTER TABLE agent_tokens ADD COLUMN allowed_collection_ids_json JSONB;
ALTER TABLE agent_tokens ADD COLUMN owner_type TEXT NOT NULL DEFAULT 'user' CHECK (owner_type IN ('user','service'));
ALTER TABLE agent_tokens ADD COLUMN replaced_by_token_id TEXT REFERENCES agent_tokens(id);
ALTER TABLE agent_tokens ADD COLUMN grace_until TEXT;
ALTER TABLE auth_sessions ADD COLUMN reauthenticated_at TEXT;
-- Freeze proposal ownership at submission. Legacy proposals with unproven attribution
-- remain visible to instance-wide principals only.
ALTER TABLE agent_proposals ADD COLUMN collection_id TEXT;
CREATE INDEX idx_proposals_collection ON agent_proposals(collection_id, created_at DESC);
