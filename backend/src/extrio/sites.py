"""Operator views over live collectors. All joins use the current normalized source host."""
import re
from datetime import UTC, datetime, timedelta

from extrio import access_profiles, network_controls, run_failure_messages
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE, utc_now
from extrio.workspace_pagination import pagination

FAILURES = "('failed','partially_succeeded','auth_expired','timed_out')"
MAX_IDS = 50


def normalize(host):
    return host.strip().lower().rstrip(".")


def _field(store, column, path):
    if "." in path and store.dialect.name == "postgresql":
        return f"({column} #>> '{{{path.replace('.', ',')}}}')"
    return store.dialect.json_extract_text(column, path)


def _host(store):
    return f"LOWER(RTRIM({_field(store, 'c.data', 'sourceHost')}, '.'))"


def _profile(store):
    candidate = _field(store, "c.data", "candidate.gatherSpec.sourceContext.accessProfileRef.profileId")
    return f"COALESCE({candidate}, {_field(store, 'c.data', 'accessProfileRef.profileId')})"


def _live(store):
    return f"""NOT EXISTS (SELECT 1 FROM deleted_collectors d WHERE d.id=c.id)
               AND COALESCE({_field(store, 'c.data', 'lifecycle')}, 'active')='active'"""


def _since(hours):
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def list_sites(store, host, health, hours, page, limit):
    field = store.dialect.json_extract_text
    # Pre-aggregate runs so multiple executions never multiply schedule or profile counts.
    sql = f"""
        WITH recent AS (
            SELECT collector_id, COUNT(*) AS runs, MAX(created_at) AS latest,
                   SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS successes,
                   SUM(CASE WHEN status IN {FAILURES} THEN 1 ELSE 0 END) AS failures
            FROM runs WHERE created_at>=? GROUP BY collector_id
        ), sources AS (
            SELECT {_host(store)} AS host, c.id, {_profile(store)} AS profile,
                   COALESCE({field('c.egress_policy_json','poolId')}, e.pool_id) AS pool,
                   c.rate_limit_override_json IS NOT NULL AS limited,
                   s.enabled, COALESCE(CAST({field('s.data','paused')} AS TEXT),
                       CASE WHEN s.last_triggered_at IS NOT NULL THEN 'true' ELSE 'false' END) AS paused
            FROM collectors c
            LEFT JOIN collector_schedules s ON s.collector_id=c.id
            LEFT JOIN proxy_endpoints e ON e.id={field('c.egress_policy_json','endpointId')}
            WHERE {_live(store)}
        )
        SELECT host, COUNT(*) AS collectors, COUNT(profile) AS authenticated,
               SUM(CASE WHEN limited THEN 1 ELSE 0 END) AS limited_count,
               SUM(CASE WHEN s.enabled THEN 1 ELSE 0 END) AS active,
               SUM(CASE WHEN NOT s.enabled AND s.paused IN ('true','1') THEN 1 ELSE 0 END) AS paused,
               COUNT(DISTINCT COALESCE(pool,'')) AS routes, MAX(p.name) AS pool_name,
               COALESCE(SUM(r.runs),0) AS recent_count, MAX(r.latest) AS latest,
               COALESCE(SUM(r.successes),0) AS successes, COALESCE(SUM(r.failures),0) AS failures
        FROM sources s LEFT JOIN recent r ON r.collector_id=s.id LEFT JOIN proxy_pools p ON p.id=s.pool
        GROUP BY host ORDER BY host"""
    term = normalize(host)
    items = []
    with store.connect() as conn:
        for row in conn.execute(sql, (_since(hours),)):
            if term not in row["host"]:
                continue
            successes, failures = int(row["successes"]), int(row["failures"])
            completed = successes + failures
            state = "idle" if not completed else "healthy" if not failures else "degraded" if successes else "failing"
            if health not in ("all", state):
                continue
            items.append({
                "host": row["host"], "health": state, "collectorCount": row["collectors"],
                "activeScheduleCount": row["active"], "pausedScheduleCount": row["paused"],
                "authenticatedCollectorCount": row["authenticated"], "rateLimitOverrideCount": row["limited_count"],
                "egressSummary": "mixed" if row["routes"] > 1 else row["pool_name"] or "direct",
                "recentRuns": int(row["recent_count"]), "failedRuns": failures, "lastRunAt": row["latest"],
                "successRate": round(successes / completed, 4) if completed else None,
            })
    info = pagination(len(items), page, limit)
    start = (info["page"] - 1) * limit
    return {"items": items[start:start + limit], "pagination": info, "windowHours": hours}


# Never replay arbitrary worker diagnostics, URLs, headers, or user-provided text.
_SAFE_MESSAGES = {
    run_failure_messages.AUTH_EXPIRED,
    run_failure_messages.NETWORK_REJECTED,
    run_failure_messages.REQUEST_TIMEOUT,
    run_failure_messages.NAVIGATION_TIMEOUT,
    run_failure_messages.BROWSER_FAILED,
    run_failure_messages.JOB_TIMEOUT,
    run_failure_messages.JOB_FAILED,
    run_failure_messages.INTEGRITY_FAILED,
}


def failure_clusters(store, host, error_code, hours):
    def run(key):
        return _field(store, "r.data", key)

    def operation(key):
        return _field(store, "o.data", "error." + key)

    sql = f"""
        WITH failures AS (
            SELECT {_host(store)} AS host, r.collector_id, r.id, r.updated_at,
                   COALESCE({run('errorCode')}, {run('error.code')}, {operation('code')},
                       CASE WHEN r.status='auth_expired' THEN 'auth_expired'
                            WHEN r.status='timed_out' THEN 'timed_out'
                            WHEN {run('paginationStopReason')} NOT IN
                                ('not_applicable','next_link_exhausted','max_pages','checkpoint_reached','time_window_reached')
                            THEN {run('paginationStopReason')}
                            WHEN CAST(COALESCE({run('rejectedCount')}, '0') AS INTEGER)>0 THEN 'items_rejected'
                            ELSE r.status END) AS code,
                   COALESCE({run('errorMessage')}, {run('error.message')}, {operation('message')}, {run('summary')}) AS message
            FROM runs r JOIN collectors c ON c.id=r.collector_id
            LEFT JOIN operations o ON o.id={run('operationId')} AND o.collector_id=r.collector_id
            WHERE r.updated_at>=? AND r.status IN {FAILURES} AND {_live(store)}
        ), ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY host,code,collector_id ORDER BY updated_at DESC,id DESC) AS rn,
                   COUNT(*) OVER (PARTITION BY host,code) AS failures
            FROM failures WHERE (?='' OR host=?) AND (?='' OR code=?)
        ), affected AS (
            SELECT *, COUNT(*) OVER (PARTITION BY host,code) AS affected_count,
                   ROW_NUMBER() OVER (PARTITION BY host,code ORDER BY updated_at DESC,id DESC) AS pos
            FROM ranked WHERE rn=1
        )
        SELECT * FROM affected WHERE pos<=? ORDER BY failures DESC, host, code, pos"""
    host = normalize(host)
    items = []
    with store.connect() as conn:
        for row in conn.execute(sql, (_since(hours), host, host, error_code, error_code, MAX_IDS)):
            if row["pos"] == 1:
                code = row["code"]
                items.append({
                    "host": row["host"], "errorCode": code if re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", code) else "unknown",
                    "failureCount": row["failures"], "affectedCollectorCount": row["affected_count"], "affectedCollectorIds": [],
                    "latestFailedAt": row["updated_at"], "sampleRunId": row["id"],
                    "sampleErrorMessage": row["message"] if row["message"] in _SAFE_MESSAGES else "[redacted]",
                })
            items[-1]["affectedCollectorIds"].append(row["collector_id"])
    return {"items": items, "windowHours": hours}


def _batch(conn, sql, values):
    if values:
        cursor = conn.raw.cursor()
        try:
            cursor.executemany(conn.dialect.translate_sql(sql), values)
        finally:
            cursor.close()


def _apply_network(store, conn, sources, body):
    if not body:
        raise network_controls.NetworkError()
    encode = store.dialect.json_param
    columns = []
    params = []
    if "egressPolicy" in body:
        authenticated = any(access_profiles.collector_ref(source) for source in sources)
        network_controls.resolve_route(store, conn, body["egressPolicy"], bool(authenticated), for_write=True)
        columns.append("egress_policy_json=?")
        params.append(encode(body["egressPolicy"]))
    if "rateLimitOverride" in body:
        override = body["rateLimitOverride"]
        network_controls.validate_override(override)
        columns.append("rate_limit_override_json=?")
        params.append(encode(override) if override else None)
    now = utc_now()
    updates = []
    for source in sources:
        source.update(managementRevision=source.get("managementRevision", 0) + 1, updatedAt=now)
        updates.append((*params, encode(source), now, source["id"]))
    _batch(conn, f"UPDATE collectors SET {','.join(columns)}, data=?,updated_at=? WHERE id=?", updates)
    return {"updatedCount": len(updates)}


def _unverified_expirations(store, conn, host):
    # A queued retry or a failed request is not verification of refreshed credentials.
    rows = conn.execute(
        f"""SELECT r.collector_id FROM runs r JOIN collectors c ON c.id=r.collector_id
            WHERE r.status IN ('auth_expired','succeeded') AND {_host(store)}=?
            GROUP BY r.collector_id
            HAVING MAX(CASE WHEN r.status='auth_expired' THEN r.updated_at END)
                >= COALESCE(MAX(CASE WHEN r.status='succeeded' THEN r.updated_at END), '')""", (host,)
    )
    return {row["collector_id"] for row in rows}


def _schedules(store, conn, sources, profiles, resume, host):
    expired = _unverified_expirations(store, conn, host) if resume else set()
    encode = store.dialect.json_param
    skipped = 0
    schedules, collectors = [], []
    now = utc_now()
    for source, row in sources:
        if not row["schedule"]:
            continue
        schedule = store.dialect.decode_json(row["schedule"])
        # Legacy disabled rows have no pause flag. A prior trigger proves they were enabled.
        if schedule["enabled"] == resume or (resume and not schedule.get("paused", schedule.get("lastTriggeredAt"))):
            continue
        ref = access_profiles.collector_ref(source)
        if resume and (source["id"] in expired or row["latest_status"] == "auth_expired" or source.get("status") == "auth_expired"
                       or (ref and profiles.get(ref["profileId"]) != ("configured", ref.get("version")))):
            skipped += 1
            continue
        values = {key: schedule[key] for key in DEFAULT_COLLECTOR_SCHEDULE}
        store.validate_schedule(values)
        next_run = store.next_schedule_time(schedule["cronExpression"], schedule["timezone"]) if resume else None
        schedule.update(enabled=resume, paused=not resume, revision=schedule["revision"] + 1, nextRunAt=next_run, updatedAt=now)
        source.update(schedule=schedule, updatedAt=now)
        schedules.append((store.dialect.bool_param(resume), schedule["revision"], next_run, encode(schedule), now, source["id"]))
        collectors.append((encode(source), now, source["id"]))
    _batch(conn, "UPDATE collector_schedules SET enabled=?,revision=?,next_run_at=?,data=?,updated_at=? WHERE collector_id=?", schedules)
    _batch(conn, "UPDATE collectors SET data=?,updated_at=? WHERE id=?", collectors)
    return {"resumedCount": len(schedules), "skippedAuthExpiredCount": skipped} if resume else {"pausedCount": len(schedules)}


def change_site(store, host, action, audit, body=None):
    host = normalize(host)
    pg = store.dialect.name == "postgresql"
    where = f"{_live(store)} AND {_host(store)}=?"
    with store.transaction() as conn:
        profiles = {}
        if action == "resume-schedules":
            # Same profile -> collector lock order as access_profiles.expire, including shared profiles.
            rows = conn.execute(
                f"""SELECT id,secret_state,version FROM access_profiles WHERE id IN
                    (SELECT {_profile(store)} FROM collectors c WHERE {where}) ORDER BY id""" + (" FOR SHARE" if pg else ""),
                (host,),
            )
            profiles = {r["id"]: (r["secret_state"], r["version"]) for r in rows}
        locked = conn.execute(
            f"SELECT c.id FROM collectors c WHERE {where} ORDER BY c.id" + (" FOR UPDATE" if pg else ""), (host,)
        )
        ids = {row["id"] for row in locked}
        if not ids:
            return None
        # Re-read schedule and run state after waiting on writers. Exclude concurrent new sources.
        rows = conn.execute(
            f"""SELECT c.id,c.data,s.data AS schedule,r.status AS latest_status
                FROM collectors c LEFT JOIN collector_schedules s ON s.collector_id=c.id
                LEFT JOIN runs r ON r.id={_field(store,'c.data','latestRunId')} AND r.collector_id=c.id
                WHERE {where} ORDER BY c.id""", (host,)
        )
        sources = [(store._decode(row), row) for row in rows if row["id"] in ids]
        if action == "network-policy":
            result = _apply_network(store, conn, [source for source, _ in sources], body)
        else:
            result = _schedules(store, conn, sources, profiles, action == "resume-schedules", host)
        store._append_audit_event(
            conn, tenant_id=audit["tenantId"], target_type="site", target_id=host,
            audit={**audit, "action": "site." + action.replace("-", "_"), "details": {**result, **(body or {})}},
            before_digest=None, after_digest=None,
        )
        return {"host": host, **result}
