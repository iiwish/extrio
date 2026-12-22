ALTER TABLE runs ADD COLUMN status TEXT;
ALTER TABLE runs ADD COLUMN items_revision INTEGER NOT NULL DEFAULT 0;
UPDATE runs SET status=json_extract(data, '$.status');
CREATE INDEX idx_runs_collector_status ON runs(collector_id, status);

-- Empty ownership represents legacy runs whose attribution has not been proven.
ALTER TABLE items ADD COLUMN collection_id TEXT NOT NULL DEFAULT '';
ALTER TABLE items ADD COLUMN collector_id TEXT NOT NULL DEFAULT '';
ALTER TABLE items ADD COLUMN entity_key TEXT NOT NULL DEFAULT '';
ALTER TABLE items ADD COLUMN decision TEXT;
ALTER TABLE items ADD COLUMN observed_at TEXT;
ALTER TABLE items ADD COLUMN source_host TEXT;
UPDATE items SET
    collection_id=COALESCE((SELECT collection_id FROM source_history_ownership
                            WHERE resource_type='run' AND resource_id=items.run_id), ''),
    collector_id=COALESCE(json_extract(data, '$.collectorId'), ''),
    entity_key=COALESCE(json_extract(data, '$.entityKey'), ''),
    decision=json_extract(data, '$.decision'), observed_at=json_extract(data, '$.observedAt'), source_host=json_extract(data, '$.sourceHost');

DROP INDEX IF EXISTS idx_items_cursor;
CREATE INDEX idx_items_cursor ON items(observed_at DESC, entity_key DESC, id DESC);
DROP INDEX IF EXISTS idx_items_entity_latest;
CREATE INDEX idx_items_entity_latest ON items(collector_id, collection_id, entity_key, observed_at DESC, created_at DESC, id DESC);
CREATE INDEX idx_items_entity_accepted ON items(collector_id, collection_id, entity_key, observed_at DESC, created_at DESC, id DESC)
    WHERE decision='accepted';
CREATE INDEX idx_items_collection_decision ON items(collection_id, decision, observed_at DESC);
CREATE INDEX idx_history_collection_run ON source_history_ownership(collection_id, resource_id) WHERE resource_type='run';

CREATE TABLE entity_current (
    collection_id TEXT NOT NULL,
    collector_id TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    latest_item_id TEXT NOT NULL,
    latest_decision TEXT,
    latest_observed_at TEXT,
    latest_created_at TEXT NOT NULL,
    latest_accepted_item_id TEXT,
    latest_accepted_observed_at TEXT,
    latest_accepted_created_at TEXT,
    source_host TEXT,
    collector_name TEXT,
    accepted_source_host TEXT,
    accepted_collector_name TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(collection_id, collector_id, entity_key)
);

WITH ranked AS (
    SELECT id, decision, ROW_NUMBER() OVER history AS position,
           COUNT(CASE WHEN decision='accepted' THEN 1 END) OVER history AS accepted_position,
           collection_id, collector_id, entity_key
    FROM items
    WINDOW history AS (PARTITION BY collector_id, collection_id, entity_key
                       ORDER BY observed_at DESC, created_at DESC, id DESC ROWS UNBOUNDED PRECEDING)
), heads AS (
    SELECT MAX(CASE WHEN position=1 THEN id END) AS current_id,
           MAX(CASE WHEN decision='accepted' AND accepted_position=1 THEN id END) AS accepted_id
    FROM ranked GROUP BY collection_id, collector_id, entity_key
)
INSERT INTO entity_current
SELECT i.collection_id, i.collector_id, i.entity_key, i.id, i.decision, i.observed_at, i.created_at,
       a.id, a.observed_at, a.created_at, i.source_host, json_extract(i.data, '$.collectorName'),
       a.source_host, json_extract(a.data, '$.collectorName'), i.created_at
FROM heads h JOIN items i ON i.id=h.current_id LEFT JOIN items a ON a.id=h.accepted_id;

CREATE INDEX idx_current_collector ON entity_current(collector_id, entity_key, collection_id);
CREATE INDEX idx_current_pending ON entity_current(collection_id, collector_id, latest_item_id) WHERE latest_decision='rejected';
CREATE INDEX idx_current_created ON entity_current(latest_created_at, latest_decision);
