"""Whole-workspace operational metrics in a single read snapshot."""

from datetime import UTC, datetime, timedelta

from extrio.schedule_state import overdue_before


def _windows(conn, now):
    periods = []
    for window, count, step in (("runs24h", 24, timedelta(hours=1)), ("runs7d", 7, timedelta(days=1))):
        for index in range(count, 0, -1):
            start = now.replace(tzinfo=None) - step * index
            periods.append((window, start.isoformat(), (start + step).isoformat()))
    bounds = ",".join("(?, ?, ?)" for _ in periods)
    # The prefix range uses the created_at index. Compare without Z for mixed whole and fractional seconds.
    rows = conn.execute(f"""
        WITH periods(span,starts,ends) AS (VALUES {bounds})
        SELECT p.span,p.starts,p.ends,COUNT(r.id) AS total,
               COUNT(CASE WHEN r.status='succeeded' THEN 1 END) AS successful,
               COUNT(CASE WHEN r.status='partially_succeeded' THEN 1 END) AS partial,
               COUNT(CASE WHEN r.status IN ('failed','auth_expired','timed_out','cancelled') THEN 1 END) AS failed
        FROM periods p LEFT JOIN runs r ON r.created_at>=SUBSTR(p.starts,1,19) AND r.created_at<=SUBSTR(p.ends,1,19)||'Z'
          AND RTRIM(r.created_at,'Z')>=p.starts AND RTRIM(r.created_at,'Z')<p.ends
        GROUP BY p.span,p.starts,p.ends ORDER BY p.starts
    """, tuple(value for period in periods for value in period))
    result = {}
    for row in rows:
        counts = {key: row[key] for key in ("total", "successful", "partial", "failed")}
        window = result.setdefault(row["span"], {"trend": []})
        window["trend"].append({"start": row["starts"] + "Z", "end": row["ends"] + "Z", **counts})
        for key, value in counts.items():
            window[key] = window.get(key, 0) + value
    return result


def overview_summary(store, limit):
    field = store.dialect.json_extract_text
    with store.read_transaction() as conn:
        now = datetime.now(UTC)
        cutoff = overdue_before(now)
        # Exclude archived sources from operational counts, retain historical runs.
        live = f"""FROM collectors c LEFT JOIN collector_schedules s ON s.collector_id=c.id
                   WHERE NOT EXISTS (SELECT 1 FROM deleted_collectors d WHERE d.id=c.id)
                   AND COALESCE({field('c.data','lifecycle')},'active')='active'"""
        overdue = "s.enabled AND RTRIM(s.next_run_at,'Z') < ?"
        totals = conn.execute(f"""
            SELECT (SELECT COUNT(*) FROM collectors a WHERE NOT EXISTS
                       (SELECT 1 FROM deleted_collectors d WHERE d.id=a.id)) AS collectors,
                   COUNT(*) AS live_count,
                   COUNT(CASE WHEN s.enabled THEN 1 END) AS active,
                   COUNT(CASE WHEN NOT s.enabled AND s.pause_reason IS NOT NULL THEN 1 END) AS paused,
                   COUNT(CASE WHEN s.pause_reason IN ('auth_expired','consecutive_failures') THEN 1 END) AS tripped,
                   COUNT(CASE WHEN {overdue} THEN 1 END) AS overdue
            {live}
        """, (cutoff,)).fetchone()
        windows = _windows(conn, now)
        attention = conn.execute(f"""
            WITH failures AS (
                SELECT t.collector_id,COUNT(*) AS failures FROM sinks t JOIN deliveries d ON d.sink_id=t.id
                WHERE d.status IN ('failed','dead_lettered') AND SUBSTR(d.item_event_id,1,5)<>'test_'
                GROUP BY t.collector_id
            ), sources AS (
                SELECT c.id,c.updated_at,{field('c.data','name')} AS name,{field('c.data','sourceHost')} AS host,
                       {field('c.data','latestRunId')} AS latest,{field('c.data','status')} AS state,
                       {field('c.data','activeOperationId')} AS operation,{field('c.data','activeRuleVersion')} AS rule,
                       {field('c.data','pendingCollectionVersion')} AS pending,s.pause_reason,{overdue} AS overdue
                {live}
            ), ranked AS (
                SELECT c.*,COALESCE(f.failures,0) AS failures,r.status AS run_status,
                    CASE WHEN c.pause_reason='auth_expired' OR r.status='auth_expired' THEN 1
                         WHEN c.pause_reason='consecutive_failures' THEN 2
                         WHEN f.failures>0 THEN 3
                         WHEN c.overdue THEN 4
                         WHEN c.operation IS NOT NULL OR r.status IN ('queued','running','finalizing') THEN NULL
                         WHEN r.status IN ('failed','timed_out','cancelled') THEN 5
                         WHEN r.status='partially_succeeded' OR CAST({field('r.data','rejectedCount')} AS INTEGER)>0 THEN 6
                         WHEN c.pending IS NOT NULL OR c.state<>'published' OR c.rule IS NULL OR r.id IS NULL THEN 7 END AS priority
                FROM sources c LEFT JOIN failures f ON f.collector_id=c.id
                LEFT JOIN runs r ON r.id=c.latest AND r.collector_id=c.id
            )
            SELECT *,COUNT(*) OVER () AS total FROM ranked WHERE priority IS NOT NULL ORDER BY priority,updated_at DESC,id LIMIT ?
        """, (cutoff, limit)).fetchall()
    reasons = ("auth_expired", "consecutive_failures", "delivery_failed", "overdue", "run_failed", "partial", "needs_review")
    return {
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
        "collectorCount": totals["collectors"], "activeCollectorCount": totals["live_count"],
        "activeScheduleCount": totals["active"], "pausedScheduleCount": totals["paused"],
        "trippedScheduleCount": totals["tripped"], "overdueScheduleCount": totals["overdue"], **windows,
        "totalAttentionCount": attention[0]["total"] if attention else 0,
        "attention": [
            {"collectorId": r["id"], "name": r["name"], "host": r["host"], "reason": reasons[r["priority"] - 1],
             "deliveryFailureCount": r["failures"], "latestRunStatus": r["run_status"], "pauseReason": r["pause_reason"],
             "overdue": bool(r["overdue"])}
            for r in attention
        ],
    }
