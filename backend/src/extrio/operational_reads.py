"""Scoped operator projections. Aggregate after source and immutable run ownership checks."""

from datetime import UTC, datetime, timedelta

from extrio import sites
from extrio.schedule_state import overdue_before
from extrio.workspace_pagination import pagination


def _sources(store, allowed_ids, collection_id):
    field = store.dialect.json_extract_text
    owner = field("c.data", "collectionId")
    ids = tuple(allowed_ids)
    scope = f"AND {owner} IN ({','.join('?' for _ in ids)})" if ids else ""
    if collection_id:
        scope += f" AND {owner}=?"
        ids += (collection_id,)
    return f"""SELECT c.id,{owner} AS owner,c.egress_policy_json,
        {field('c.data','name')} AS name,COALESCE({field('a.data','name')},{field('c.data','collectionName')}) AS collection_name,
        {field('c.data','sourceHost')} AS host,s.enabled,s.next_run_at,s.pause_reason
        FROM collectors c LEFT JOIN collections a ON a.id={owner}
        LEFT JOIN collector_schedules s ON s.collector_id=c.id
        WHERE {sites._live(store)} {scope}""", ids


def _runs(store, sources):
    field = store.dialect.json_extract_text
    return f"""SELECT c.id AS source_id,r.id,r.data,r.status,
        RTRIM(COALESCE({field('r.data','finishedAtIso')},r.updated_at),'Z') AS ended
        FROM {sources} c JOIN source_history_ownership h ON h.resource_type='run'
          AND h.collector_id=c.id AND h.collection_id=c.owner
        JOIN runs r ON r.id=h.resource_id AND r.collector_id=c.id"""


def freshness(store, allowed_ids, collection_id, page, limit):
    sources, ids = _sources(store, allowed_ids, collection_id)
    field = store.dialect.json_extract_text
    now = datetime.now(UTC)
    start = (now - timedelta(hours=24)).replace(tzinfo=None).isoformat()
    end = now.replace(tzinfo=None).isoformat()
    with store.read_transaction() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM ({sources}) src", ids).fetchone()["n"]
        info = pagination(total, page, limit)
        rows = conn.execute(f"""
            WITH sources AS ({sources} ORDER BY owner,c.id LIMIT ? OFFSET ?),
            history AS ({_runs(store, 'sources')}),
            effective AS (
                SELECT source_id,ended,CAST({field('data','newItems')} AS INTEGER) AS added,
                    CAST({field('data','acceptedCount')} AS INTEGER) AS accepted
                FROM history WHERE status IN ('succeeded','partially_succeeded') AND ended<?
            ), metrics AS (
                SELECT source_id,MAX(ended) AS latest, SUM(CASE WHEN ended>=? THEN added END) AS added,
                    SUM(CASE WHEN ended>=? THEN accepted END) AS accepted
                FROM effective GROUP BY source_id
            )
            SELECT c.*,m.latest,m.added,m.accepted,c.enabled AND RTRIM(c.next_run_at,'Z')<? AS overdue
            FROM sources c LEFT JOIN metrics m ON m.source_id=c.id ORDER BY c.owner,c.id
        """, (*ids, limit, (info["page"] - 1) * limit, end, start, start, overdue_before(now))).fetchall()
    return {"generatedAt": end + "Z", "pagination": info, "items": [
        {"collectionId": row["owner"], "collectionName": row["collection_name"], "collectorId": row["id"],
         "collectorName": row["name"], "sourceHost": row["host"], "latestCollectedAt": row["latest"] + "Z" if row["latest"] else None,
         "newItems24h": row["added"] or 0, "acceptedCount24h": row["accepted"] or 0,
         "scheduleEnabled": bool(row["enabled"]), "nextRunAt": row["next_run_at"], "pauseReason": row["pause_reason"],
         "overdue": bool(row["overdue"]), "tripped": row["pause_reason"] in ("consecutive_failures", "auth_expired")}
        for row in rows
    ]}


def diagnostics(store, allowed_ids, collection_id, hours):
    sources, ids = _sources(store, allowed_ids, collection_id)
    field = store.dialect.json_extract_text
    now = datetime.now(UTC)
    end = now.replace(tzinfo=None).isoformat()
    start = (now - timedelta(hours=hours)).replace(tzinfo=None).isoformat()
    # Never project arbitrary error codes, exception text, URLs, endpoint IDs or addresses.
    failures = f"""WITH sources AS ({sources}), history AS ({_runs(store, 'sources')}),
        recent AS (
            SELECT r.source_id,r.ended,r.status,COALESCE({field('r.data','errorCode')},
                {sites._field(store,'r.data','error.code')},{sites._field(store,'o.data','error.code')}) AS code
            FROM history r LEFT JOIN operations o ON o.id={field('r.data','operationId')} AND o.collector_id=r.source_id
            WHERE r.status IN {sites.FAILURES} AND r.ended>=? AND r.ended<?
        )"""
    with store.read_transaction() as conn:
        clusters = conn.execute(f"""{failures}, classified AS (
                SELECT source_id,ended,CASE WHEN code IN ('SOURCE_NETWORK_REJECTED','JOB_TIMED_OUT','RULE_INTEGRITY_INVALID',
                    'AUTH_EXPIRED_REQUIRES_CREDENTIAL','PROXY_UNAVAILABLE','INTERNAL_ERROR','SOURCE_RATE_LIMITED')
                    THEN code ELSE status END AS reason FROM recent
            )
            SELECT reason,COUNT(*) AS failures,COUNT(DISTINCT source_id) AS affected,MAX(ended) AS latest
            FROM classified GROUP BY reason ORDER BY failures DESC,reason""", (*ids, start, end)).fetchall()
        totals = conn.execute(f"""{failures}, flags AS (
                SELECT id,pause_reason IN ('auth_expired','consecutive_failures') AS tripped,
                    enabled AND RTRIM(next_run_at,'Z')<? AS overdue FROM sources
            )
            SELECT COUNT(CASE WHEN tripped THEN 1 END) AS tripped,COUNT(CASE WHEN overdue THEN 1 END) AS overdue,
                COUNT(CASE WHEN tripped OR overdue OR id IN (SELECT source_id FROM recent) THEN 1 END) AS abnormal
            FROM flags""", (*ids, start, end, overdue_before(now))).fetchone()
        scoped = ""
        if ids:
            scoped = f"""WHERE EXISTS (SELECT 1 FROM ({sources}) src WHERE
                {field('src.egress_policy_json','poolId')}=p.id OR {field('src.egress_policy_json','endpointId')}=e.id)"""
        pools = conn.execute(f"""WITH health AS (
                SELECT p.id,CASE WHEN NOT p.enabled THEN 'disabled'
                    WHEN COUNT(CASE WHEN e.state='healthy' THEN 1 END)>0 THEN 'healthy'
                    WHEN COUNT(CASE WHEN e.state='degraded' THEN 1 END)>0 THEN 'degraded'
                    WHEN COUNT(CASE WHEN e.state='tripped' THEN 1 END)>0 THEN 'tripped'
                    ELSE 'empty' END AS state
                FROM proxy_pools p LEFT JOIN proxy_endpoints e ON e.pool_id=p.id {scoped} GROUP BY p.id,p.enabled
            ) SELECT state,COUNT(*) AS n FROM health GROUP BY state""", ids).fetchall()
    health = dict.fromkeys(("healthy", "degraded", "tripped", "disabled", "empty"), 0)
    health.update({row["state"]: row["n"] for row in pools})
    return {"generatedAt": end + "Z", "windowHours": hours, "abnormalSourceCount": totals["abnormal"],
            "trippedSourceCount": totals["tripped"], "overdueSourceCount": totals["overdue"], "proxyPoolHealth": health,
            "failureClusters": [{"reason": row["reason"], "failureCount": row["failures"],
                                 "affectedSourceCount": row["affected"], "latestFailedAt": row["latest"] + "Z"} for row in clusters]}
