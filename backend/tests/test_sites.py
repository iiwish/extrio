from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_access_profiles import SHAPE, make_source
from test_access_profiles import cipher as cipher
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_collection_versions import client as client
from test_collector_lifecycle import validate_schema
from test_job_recovery import make_worker, prepared_run
from test_network_controls import add, create_pool
from test_users import PASSWORDS, login_client, make_user
from test_users import user_store as user_store

from extrio import app, network_controls
from extrio.integrity import IntegrityError
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE
from extrio.store_dialect import DialectConnection

SITES = "/api/v1/sites"
CLUSTERS = "/api/v1/failure-clusters"
SITE = SITES + "/example.org"
SCHEDULE = {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True, "cronExpression": "22 3 * * *"}


def source(host="example.org"):
    return app.store.create_collector("Example", "Collect", f"https://{host}/{uuid4().hex}", host)


def run(source, status, *, age=0, **details):
    key = "run_" + uuid4().hex
    app.store.save_run({"id": key, "collectorId": source["id"], "status": status, **details})
    if age:
        stamp = (datetime.now(UTC) - timedelta(hours=age)).isoformat().replace("+00:00", "Z")
        with app.store.transaction() as conn:
            conn.execute("UPDATE runs SET created_at=?, updated_at=? WHERE id=?", (stamp, stamp, key))
    return key


def count_queries(monkeypatch):
    queries = []
    execute = DialectConnection.execute

    def record(conn, sql, *args, **kwargs):
        if any(name in sql for name in ("collectors", "runs", "collector_schedules", "proxy_pools", "operations")):
            queries.append(sql)
        return execute(conn, sql, *args, **kwargs)

    monkeypatch.setattr(DialectConnection, "execute", record)
    return queries


def test_site_aggregate_windows_filters_and_single_read(client, monkeypatch):
    first, second, third = source("EXAMPLE.org."), source(), source("other.org")
    app.store.save_schedule(first["id"], SCHEDULE)
    app.store.save_schedule(second["id"], SCHEDULE)
    app.store.save_schedule(second["id"], SCHEDULE | {"enabled": False})
    run(first, "succeeded")
    run(first, "failed")
    run(second, "partially_succeeded", age=48)
    run(third, "failed", age=180)
    queries = count_queries(monkeypatch)
    result = client.get(SITES, params={"limit": 1}).json()
    assert len(queries) == 1
    validate_schema("SiteList", result)
    assert result["pagination"] == {"total": 2, "totalPages": 2, "page": 1, "pageSize": 1}
    item = result["items"][0]
    assert item.pop("lastRunAt")
    assert item == dict(host="example.org", collectorCount=2, activeScheduleCount=1, pausedScheduleCount=1,
                        authenticatedCollectorCount=0, rateLimitOverrideCount=0, health="degraded", recentRuns=2,
                        failedRuns=1, successRate=.5, egressSummary="direct")
    week = client.get(SITES + "?windowHours=168&host=AMP").json()
    assert len(week["items"]) == 1 and week["items"][0]["failedRuns"] == 2
    assert client.get(SITES + "?health=healthy").json()["items"] == []
    idle = client.get(SITES + "?health=idle").json()["items"]
    assert len(idle) == 1 and idle[0]["successRate"] is None
    assert client.get(SITES + "?page=99&limit=1").json()["items"] == idle
    assert client.get(SITES + "?health=oops").status_code == 422


def test_commands_preserve_schedule_skip_default_and_expired(client):
    a, b, untouched, other = source(), source(), source(), source("other.org")
    for _ in range(2):
        app.store.save_schedule(untouched["id"], SCHEDULE | {"enabled": False})
    for value in (a, b, other):
        app.store.save_schedule(value["id"], SCHEDULE)
    b = app.store.get_collector(b["id"])
    b["latestRunId"] = run(b, "auth_expired")
    app.store.save_collector(b)
    result = client.post(SITES + "/EXAMPLE.Org./pause-schedules").json()
    validate_schema("SitePauseResult", result)
    assert result == {"host": "example.org", "pausedCount": 2}
    assert client.post(SITE + "/pause-schedules").json()["pausedCount"] == 0
    assert client.get(SITES).json()["items"][0]["pausedScheduleCount"] == 2
    missing = client.post(SITES + "/absent/pause-schedules")
    assert missing.status_code == 404 and missing.json()["code"] == "SITE_NOT_FOUND"
    validate_schema("PlatformError", missing.json())
    result = client.post(SITE + "/resume-schedules").json()
    validate_schema("SiteResumeResult", result)
    assert result == {"host": "example.org", "resumedCount": 1, "skippedAuthExpiredCount": 1}
    for item, enabled in [(a, True), (b, False), (untouched, False), (other, True)]:
        current = app.store.get_collector(item["id"])["schedule"]
        assert current["enabled"] == enabled == bool(current["nextRunAt"])
        if item != untouched:
            assert current["cronExpression"] == SCHEDULE["cronExpression"]
    assert client.get(SITES).json()["items"][0]["activeScheduleCount"] == 1
    assert {e["action"] for e in app.store.list_audit_events() if e["targetType"] == "site"} == {
        "site.pause_schedules", "site.resume_schedules"
    }


def test_atomic_network_profile_conflicts_and_shared_expiry(admin, cipher):
    profile = admin.post("/api/v1/access-profiles", json=SHAPE | {"secret": "x-key"}).json()
    bound = make_source(admin, "https://example.org/private", profile)
    peer = source()
    pool = create_pool(admin)
    static = add(admin, pool)
    tunnel = create_pool(admin, "tunnel")
    dynamic = add(admin, tunnel)
    path = SITE + "/network-policy"
    for policy in ({"mode": "pool", "poolId": pool}, {"mode": "pool", "poolId": tunnel}, {"mode": "endpoint", "endpointId": dynamic}):
        failure = admin.post(path, json={"egressPolicy": policy, "rateLimitOverride": {"maxConcurrency": 5}})
        assert failure.status_code == 422 and failure.json()["code"] == "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT"
        validate_schema("PlatformError", failure.json())
    with app.store.connect() as conn:
        assert network_controls.routing(app.store, conn, peer["id"]) == {"egressPolicy": {"mode": "direct"}, "rateLimitOverride": None}
    for bad in ({}, {"extra": True}, {"rateLimitOverride": {"maxConcurrency": False}}):
        assert admin.post(path, json=bad).status_code == 422
    payload = {"egressPolicy": {"mode": "endpoint", "endpointId": static}, "rateLimitOverride": {"maxConcurrency": 5}}
    result = admin.post(path, json=payload).json()
    validate_schema("SiteNetworkResult", result)
    assert result["updatedCount"] == 2
    site = admin.get(SITES).json()["items"][0]
    assert site["authenticatedCollectorCount"] == 1 and site["egressSummary"] == "Pool" and site["rateLimitOverrideCount"] == 2
    assert admin.post(path, json={"rateLimitOverride": None}).status_code == 200
    with app.store.connect() as conn:
        assert network_controls.routing(app.store, conn, bound["id"]) == payload | {"rateLimitOverride": None}
    assert any(e["action"] == "site.network_policy" for e in app.store.list_audit_events())
    app.store.save_schedule(bound["id"], SCHEDULE)
    admin.post(SITE + "/pause-schedules")
    with app.store.transaction() as conn:
        conn.execute("UPDATE access_profiles SET secret_state='expired' WHERE id=?", (profile["id"],))
    assert admin.post(SITE + "/resume-schedules").json()["skippedAuthExpiredCount"] == 1
    assert not app.store.get_collector(bound["id"])["schedule"]["enabled"]


def test_failure_cluster_preserves_worker_integrity_message(client):
    store, _, operation, job = prepared_run(client)
    make_worker(store, None).fail(job, IntegrityError("private diagnostic"))
    error = store.get_operation(operation["id"])["error"]
    assert error["message"] == "规则签名或受信任密钥校验失败，请重新审核规则与密钥状态"
    cluster, = client.get(CLUSTERS, params={"errorCode": error["code"]}).json()["items"]
    assert cluster["sampleErrorMessage"] == error["message"]


def test_failure_clusters_count_latest_sample_redaction_and_truncation(client, monkeypatch):
    a, b, other = source(), source(), source("other.org")
    run(a, "failed", errorCode="ERR", age=4)
    run(a, "failed", errorCode="ERR", age=2)
    run(a, "failed", errorCode="OTHER", age=48)
    run(a, "succeeded", errorCode="ERR")
    run(other, "failed", errorCode="ERR")
    app.store.save_operation({"id": "op_test", "error": {"code": "ERR", "message": "Bearer private-token"}}, b["id"])
    latest = run(b, "partially_succeeded", operationId="op_test", summary="https://example.org/?key=private-token")
    queries = count_queries(monkeypatch)
    response = client.get(CLUSTERS)
    assert len(queries) == 1
    validate_schema("FailureClusterList", response.json())
    assert "private-token" not in response.text
    clusters = response.json()["items"]
    assert len(clusters) == 2 and clusters[0]["latestFailedAt"]
    assert clusters[0] == dict(host="example.org", errorCode="ERR", failureCount=3, affectedCollectorCount=2,
                               affectedCollectorIds=[b["id"], a["id"]], sampleRunId=latest, sampleErrorMessage="[redacted]",
                               latestFailedAt=clusters[0]["latestFailedAt"])
    assert client.get(CLUSTERS + "?windowHours=169").status_code == 422
    assert client.get(CLUSTERS + "?windowHours=168&errorCode=OTHER").json()["items"][0]["failureCount"] == 1
    for _ in range(49):
        run(source(), "failed", errorCode="ERR")
    results = client.get(CLUSTERS + "?host=EXAMPLE.org.&errorCode=ERR").json()["items"]
    assert len(results) == 1 and results[0]["affectedCollectorCount"] == 51 and len(results[0]["affectedCollectorIds"]) == 50


@pytest.mark.parametrize("role", ["engineer", "reviewer", "viewer"])
def test_site_roles(user_store, role):
    make_user(user_store, role, role)
    actor = login_client(role, PASSWORDS[role])
    source()
    expected = 200 if role == "engineer" else 403
    for path in (SITES, CLUSTERS):
        assert actor.get(path).status_code == expected
    for action in ("pause-schedules", "resume-schedules", "network-policy"):
        assert actor.post(SITE + "/" + action, json={"rateLimitOverride": None}).status_code == expected


def test_sites_exclude_agents(admin):
    _, headers = create(admin, scopes=["read:all", "collectors:write"])
    assert admin.get(SITES, headers=headers).status_code == admin.get(CLUSTERS, headers=headers).status_code == 403
    assert admin.post(SITE + "/pause-schedules", headers=headers).status_code == 403


def test_expiry_requires_verification_and_audit_failure_rolls_back(client, monkeypatch):
    item = source()
    app.store.save_schedule(item["id"], SCHEDULE)
    client.post(SITE + "/pause-schedules")
    run(item, "auth_expired", age=30)
    run(item, "failed", age=1)
    assert client.post(SITE + "/resume-schedules").json()["skippedAuthExpiredCount"] == 1
    run(item, "succeeded")
    assert client.post(SITE + "/resume-schedules").json()["resumedCount"] == 1

    def refuse(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(app.store, "_append_audit_event", refuse)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        client.post(SITE + "/pause-schedules")
    assert app.store.get_collector(item["id"])["schedule"]["enabled"]
    assert client.get(SITES).json()["items"][0]["activeScheduleCount"] == 1


def test_legacy_resume_requires_prior_trigger_and_mixed_egress(client):
    a, b = source(), source()
    pool = create_pool(client)
    add(client, pool)
    with app.store.transaction() as conn:
        network_controls.save_routing(app.store, conn, a, {"egressPolicy": {"mode": "pool", "poolId": pool}})
        for value, triggered in [(a, "2026-01-01T00:00:00Z"), (b, None)]:
            schedule = dict(value["schedule"], revision=5, lastTriggeredAt=triggered)
            schedule.pop("paused", None)
            conn.execute("UPDATE collector_schedules SET data=?,revision=5,last_triggered_at=? WHERE collector_id=?",
                         (app.store.dialect.json_param(schedule), triggered, value["id"]))
    site = client.get(SITES).json()["items"][0]
    assert site["egressSummary"] == "mixed" and site["pausedScheduleCount"] == 1
    assert client.post(SITE + "/resume-schedules").json()["resumedCount"] == 1
    assert app.store.get_collector(a["id"])["schedule"]["enabled"]
    assert not app.store.get_collector(b["id"])["schedule"]["enabled"]
