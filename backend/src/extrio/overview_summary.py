"""Whole-workspace operational metrics in a single read snapshot."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from extrio import analytics
from extrio.schedule_state import overdue_before


def _windows(conn, now, field):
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
               COUNT(DISTINCT r.collector_id) AS sources,
               COALESCE(SUM(CAST({field('r.data','acceptedCount')} AS BIGINT)),0) AS records,
               COUNT(CASE WHEN r.status='succeeded' THEN 1 END) AS successful,
               COUNT(CASE WHEN r.status='partially_succeeded' THEN 1 END) AS partial,
               COUNT(CASE WHEN r.status IN ('failed','auth_expired','timed_out','cancelled') THEN 1 END) AS failed
        FROM periods p LEFT JOIN runs r ON r.created_at>=SUBSTR(p.starts,1,19) AND r.created_at<=SUBSTR(p.ends,1,19)||'Z'
          AND RTRIM(r.created_at,'Z')>=p.starts AND RTRIM(r.created_at,'Z')<p.ends
        GROUP BY p.span,p.starts,p.ends ORDER BY p.starts
    """, tuple(value for period in periods for value in period))
    result = {"throughputSeries": {"runs24h": [], "runs7d": []}}
    for row in rows:
        counts = {key: row[key] for key in ("total", "successful", "partial", "failed")}
        result["throughputSeries"][row["span"]].append({
            "start": row["starts"] + "Z", "end": row["ends"] + "Z", "records": int(row["records"]),
            "activeSources": row["sources"], "succeededRuns": row["successful"],
            "partialRuns": row["partial"], "failedRuns": row["failed"],
        })
        window = result.setdefault(row["span"], {"trend": []})
        window["trend"].append({"start": row["starts"] + "Z", "end": row["ends"] + "Z", **counts})
        for key, value in counts.items():
            window[key] = window.get(key, 0) + value
    return result


def _health(conn, field, live):
    rows = conn.execute(f"""
        WITH selected AS (
            SELECT c.id, {field('c.data','name')} AS name, {field('c.data','sourceHost')} AS host,
                   s.pause_reason, (SELECT MAX(created_at) FROM runs WHERE collector_id=c.id) AS latest
            {live} ORDER BY latest DESC NULLS LAST,c.id LIMIT 10
        ), history AS (
            SELECT r.id,r.collector_id,r.status,r.created_at,
                   ROW_NUMBER() OVER (PARTITION BY r.collector_id ORDER BY r.created_at DESC,r.id DESC) AS pos
            FROM runs r JOIN selected x ON x.id=r.collector_id
            WHERE r.status IN ('succeeded','partially_succeeded','failed','auth_expired','timed_out','cancelled')
        )
        SELECT x.*,h.status,{field('r.data','acceptedCount')} AS records,{field('r.data','paginationStopReason')} AS stop
        FROM selected x LEFT JOIN history h ON h.collector_id=x.id AND h.pos<=14 LEFT JOIN runs r ON r.id=h.id
        ORDER BY x.latest DESC NULLS LAST,x.id,h.pos DESC
    """)
    sources = {}
    for row in rows:
        item = sources.setdefault(row["id"], {
            "collectorId": row["id"], "name": row["name"], "host": row["host"], "lastRunAt": row["latest"],
            "recentRecords": 0, "recentStatuses": [], "healthRate": None, "status": "idle", "limitReached": False,
        })
        if status := row["status"]:
            statuses = item["recentStatuses"]
            statuses.append({"succeeded": "succeeded", "partially_succeeded": "partial"}.get(status, "failed"))
            item["recentRecords"] += int(row["records"] or 0)
            item["healthRate"] = round(1 - statuses.count("failed") / len(statuses), 4)
            item["status"] = {"succeeded": "healthy", "partial": "partial", "failed": "degraded"}[statuses[-1]]
            item["limitReached"] = statuses[-1] == "partial" and row["stop"] in ("max_items", "max_pages")
        if row["pause_reason"] == "auth_expired" or status == "auth_expired":
            item["status"] = "auth_expired"
        elif row["pause_reason"] == "consecutive_failures":
            item["status"] = "degraded"
    return list(sources.values())


def _schedule(conn, field, live, now):
    midnight = now.astimezone(ZoneInfo("Asia/Shanghai")).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = conn.execute(f"""
        WITH sources AS (
            SELECT c.id,{field('c.data','name')} AS name,{field('c.data','sourceHost')} AS host,
                   s.enabled,s.next_run_at,s.pause_reason,s.updated_at {live}
        ), events AS (
            SELECT x.id,o.scheduled_at AS stamp,r.status,{field('r.data','acceptedCount')} AS records
            FROM sources x JOIN schedule_occurrences o ON o.collector_id=x.id
            LEFT JOIN runs r ON r.id=o.run_id
            WHERE o.scheduled_at>=? AND o.status IN ('claimed','dispatched')
            UNION ALL
            SELECT id,CASE WHEN enabled THEN next_run_at ELSE updated_at END,
                   CASE WHEN enabled THEN 'scheduled' ELSE 'paused' END,NULL FROM sources
            WHERE (enabled AND next_run_at IS NOT NULL) OR (NOT enabled AND pause_reason IS NOT NULL)
        )
        SELECT x.*,e.stamp,e.status,e.records FROM events e JOIN sources x ON x.id=e.id
        ORDER BY e.stamp,x.id LIMIT 60
    """, (midnight.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S"),))
    states = {"succeeded": "completed", "partially_succeeded": "completed", "scheduled": "scheduled", "paused": "paused",
              "failed": "failed", "timed_out": "failed", "cancelled": "failed", "auth_expired": "failed"}
    return [{"collectorId": r["id"], "name": r["name"], "host": r["host"], "scheduledAt": r["stamp"],
             "state": states.get(r["status"], "running"), "recordsCount": int(r["records"] or 0),
             "nextRunAt": r["next_run_at"]} for r in rows]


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
                   (SELECT COUNT(*) FROM items WHERE decision='accepted') AS accepted,
                   NOT EXISTS (SELECT 1 FROM runs r WHERE COALESCE({field('r.data','integrityStatus')},'')<>'verified'
                               AND EXISTS (SELECT 1 FROM items i WHERE i.run_id=r.id AND i.decision='accepted')) AS verified,
                   (SELECT COUNT(*) FROM agent_proposals WHERE status='pending' AND expires_at>?) AS pending,
                   COUNT(*) AS live_count,
                   COUNT(CASE WHEN s.enabled THEN 1 END) AS active,
                   COUNT(CASE WHEN NOT s.enabled AND s.pause_reason IS NOT NULL THEN 1 END) AS paused,
                   COUNT(CASE WHEN s.pause_reason IN ('auth_expired','consecutive_failures') THEN 1 END) AS tripped,
                   COUNT(CASE WHEN {overdue} THEN 1 END) AS overdue
            {live}
        """, (now.isoformat().replace("+00:00", "Z"), cutoff)).fetchone()
        health = _health(conn, field, live)
        schedule = _schedule(conn, field, live, now)
        ids = [r["id"] for r in conn.execute("SELECT id FROM collections")]
        windows = _windows(conn, now, field)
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
            SELECT *,COUNT(*) OVER () AS total,COUNT(CASE WHEN priority<=5 THEN 1 END) OVER () AS incidents
            FROM ranked WHERE priority IS NOT NULL ORDER BY priority,updated_at DESC,id LIMIT ?
        """, (cutoff, limit)).fetchall()
    snapshots = analytics.snapshot_status(store, ids)["items"]
    reasons = ("auth_expired", "consecutive_failures", "delivery_failed", "overdue", "run_failed", "partial", "needs_review")
    return {
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
        "verifiedRecordsTotal": totals["accepted"], "rulesVerified": bool(totals["accepted"] and totals["verified"]),
        "analyticsReady": bool(snapshots) and all(not s["needsRebuild"] for s in snapshots),
        "analyticsRows": sum(s.get("rowCount", 0) for s in snapshots),
        "pendingProposalsCount": totals["pending"], "incidentCount": attention[0]["incidents"] if attention else 0,
        "sourceHealth": health, "dailySchedule": schedule,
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
