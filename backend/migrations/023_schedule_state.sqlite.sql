ALTER TABLE collector_schedules ADD COLUMN pause_reason TEXT
    CHECK (pause_reason IN ('manual', 'consecutive_failures', 'auth_expired'));
ALTER TABLE collector_schedules ADD COLUMN last_skipped_at TEXT;
ALTER TABLE collector_schedules ADD COLUMN last_skip_reason TEXT;

-- Claims and skips are not dispatches. Restore the original timestamp text
-- before comparing audit events with the last real dispatch.
UPDATE collector_schedules AS s SET last_triggered_at=(
    SELECT o.scheduled_at FROM schedule_occurrences o
    WHERE o.collector_id=s.collector_id AND o.status='dispatched'
    ORDER BY RTRIM(o.scheduled_at,'Z') DESC, o.occurrence_key DESC LIMIT 1
) WHERE EXISTS (SELECT 1 FROM schedule_occurrences o WHERE o.collector_id=s.collector_id
    AND RTRIM(o.scheduled_at,'Z')=RTRIM(s.last_triggered_at,'Z') AND o.status IN ('claimed','skipped'));

-- A trigger alone is not proof of a manual pause. Disabled cron edits may
-- postdate an automatic pause, so retain the breaker until evidence of a later dispatch.
UPDATE collector_schedules SET pause_reason='manual' WHERE NOT enabled AND json_extract(data,'$.paused');
WITH automatic AS (
    SELECT json_extract(data,'$.targetId') AS collector_id, created_at, sequence, 'consecutive_failures' AS reason
    FROM audit_events WHERE json_extract(data,'$.action')='schedule.auto_paused'
    UNION ALL
    SELECT item.value, a.created_at, a.sequence, 'auth_expired'
    FROM audit_events a CROSS JOIN json_each(
        CASE WHEN json_type(a.data,'$.details.pausedCollectorIds') = 'array'
             THEN json_extract(a.data,'$.details.pausedCollectorIds')
             WHEN COALESCE(json_type(a.data,'$.details.pausedCollectorIds'),'null') = 'null'
                  AND json_type(a.data,'$.details.schedulePaused') = 'true'
             THEN json_array(json_extract(a.data,'$.details.collectorId'))
             ELSE '[]' END
    ) item
    WHERE json_extract(a.data,'$.action')='access_profile.expired'
), latest AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY collector_id ORDER BY RTRIM(created_at,'Z') DESC, sequence DESC) AS rn FROM automatic
)
UPDATE collector_schedules AS s SET pause_reason=a.reason FROM latest a
WHERE NOT s.enabled AND s.collector_id=a.collector_id AND a.rn=1
    AND (RTRIM(a.created_at,'Z')>=RTRIM(s.updated_at,'Z')
         OR (s.pause_reason='manual' AND RTRIM(a.created_at,'Z')>=COALESCE(RTRIM(s.last_triggered_at,'Z'),'')));

WITH skipped AS (
    SELECT collector_id,updated_at,CASE WHEN length(reason) BETWEEN 1 AND 100 AND reason GLOB '[A-Z]*' AND reason NOT GLOB '*[^A-Z0-9_]*' THEN reason ELSE 'DISPATCH_BLOCKED' END AS code,
           ROW_NUMBER() OVER (PARTITION BY collector_id ORDER BY RTRIM(updated_at,'Z') DESC,occurrence_key DESC) AS rn
    FROM schedule_occurrences WHERE status='skipped'
)
UPDATE collector_schedules AS s SET last_skipped_at=o.updated_at,last_skip_reason=o.code
FROM skipped o WHERE o.collector_id=s.collector_id AND o.rn=1;
UPDATE collector_schedules SET data=json_set(data,
    '$.paused',json(CASE WHEN pause_reason IS NULL THEN 'false' ELSE 'true' END),
    '$.pauseReason',pause_reason,'$.lastTriggeredAt',last_triggered_at,
    '$.lastSkippedAt',last_skipped_at,'$.lastSkipReason',last_skip_reason);
UPDATE collectors AS c SET data=json_set(c.data,'$.schedule',json(s.data))
FROM collector_schedules AS s WHERE s.collector_id=c.id;
CREATE INDEX idx_runs_created_at_status ON runs(created_at,status);
