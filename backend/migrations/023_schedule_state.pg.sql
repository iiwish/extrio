ALTER TABLE collector_schedules ADD COLUMN pause_reason TEXT
    CHECK (pause_reason IN ('manual', 'consecutive_failures', 'auth_expired'));
ALTER TABLE collector_schedules ADD COLUMN last_skipped_at TEXT;
ALTER TABLE collector_schedules ADD COLUMN last_skip_reason TEXT;

-- A trigger alone is not proof of a manual pause. Disabled cron edits may
-- postdate an automatic pause, so retain the breaker until evidence of a later dispatch.
UPDATE collector_schedules SET pause_reason='manual' WHERE NOT enabled AND data->>'paused'='true';
WITH automatic AS (
    SELECT data->>'targetId' AS collector_id, created_at, 'consecutive_failures' AS reason
    FROM audit_events WHERE data->>'action'='schedule.auto_paused'
    UNION ALL
    SELECT item.value, a.created_at, 'auth_expired'
    FROM audit_events a, jsonb_array_elements_text(a.data #> '{details,pausedCollectorIds}') item
    WHERE a.data->>'action'='access_profile.expired'
), latest AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY collector_id ORDER BY created_at DESC) AS rn FROM automatic
)
UPDATE collector_schedules AS s SET pause_reason=a.reason FROM latest a
WHERE NOT s.enabled AND s.collector_id=a.collector_id AND a.rn=1
    AND (a.created_at>=s.updated_at OR (s.pause_reason='manual' AND a.created_at>=COALESCE(s.last_triggered_at,'')));

UPDATE collector_schedules AS s SET last_triggered_at=(
    SELECT MAX(scheduled_at) FROM schedule_occurrences o WHERE o.collector_id=s.collector_id AND o.status='dispatched'
) WHERE EXISTS (SELECT 1 FROM schedule_occurrences o WHERE o.collector_id=s.collector_id
    AND o.scheduled_at=s.last_triggered_at AND o.status IN ('claimed','skipped'));
WITH skipped AS (
    SELECT collector_id,updated_at,CASE WHEN reason ~ '^[A-Z][A-Z0-9_]{0,99}$' THEN reason ELSE 'DISPATCH_BLOCKED' END AS code,
           ROW_NUMBER() OVER (PARTITION BY collector_id ORDER BY updated_at DESC,occurrence_key DESC) AS rn
    FROM schedule_occurrences WHERE status='skipped'
)
UPDATE collector_schedules AS s SET last_skipped_at=o.updated_at,last_skip_reason=o.code
FROM skipped o WHERE o.collector_id=s.collector_id AND o.rn=1;
UPDATE collector_schedules SET data=data || jsonb_build_object('pauseReason',pause_reason,'lastTriggeredAt',last_triggered_at,
    'lastSkippedAt',last_skipped_at,'lastSkipReason',last_skip_reason);
UPDATE collectors AS c SET data=jsonb_set(c.data,'{schedule}',s.data)
FROM collector_schedules AS s WHERE s.collector_id=c.id;
CREATE INDEX idx_runs_created_at_status ON runs(created_at,status);
