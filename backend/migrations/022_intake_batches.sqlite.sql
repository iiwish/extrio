CREATE TABLE intake_batches (
    id TEXT PRIMARY KEY,
    collection_id TEXT REFERENCES collections(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    created_by TEXT NOT NULL,
    auto_explore INTEGER NOT NULL CHECK (auto_explore IN (0,1)),
    total_count INTEGER NOT NULL CHECK (total_count BETWEEN 1 AND 1000),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX intake_batches_recent ON intake_batches(created_at DESC, id DESC);
CREATE TABLE intake_batch_items (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES intake_batches(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    source_url TEXT NOT NULL,
    collector_id TEXT REFERENCES collectors(id) ON DELETE SET NULL,
    status TEXT NOT NULL CHECK (status IN ('created','duplicate','invalid','exploring','ready_for_review','failed')),
    ai_run_id TEXT REFERENCES ai_runs(id) ON DELETE SET NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(batch_id, position)
);
