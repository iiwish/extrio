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
    assert item.pop("effectiveRateLimit") == {"maxConcurrency": 4, "requestsPerSecond": 4}
    assert item.pop("scheduleSummary") == {
        "cronExpression": SCHEDULE["cronExpression"], "timezone": "Asia/Shanghai", "overdueCount": 0,
        "nextRunAt": app.store.get_collector(first["id"])["schedule"]["nextRunAt"],
    }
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
    assert result == {"host": "example.org", "resumedCount": 1, "skippedAuthExpiredCount": 1, "skippedFailurePausedCount": 0}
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
    value = source()
    expected = 200 if role == "engineer" else 403
    policy = {"items": [{"collectorId": value["id"], "expectedRevision": 1}], "cronExpression": "0 3 * * *"}
    assert actor.post(SITE + "/schedule-policy", json=policy).status_code == expected
    assert actor.get("/api/v1/overview/summary").status_code == 200
    for path in (SITES, CLUSTERS):
        assert actor.get(path).status_code == expected
    for action in ("pause-schedules", "resume-schedules", "network-policy"):
        assert actor.post(SITE + "/" + action, json={"rateLimitOverride": None}).status_code == expected


def test_sites_exclude_agents(admin):
    _, headers = create(admin, scopes=["read:all", "collectors:write"])
    assert admin.get(SITES, headers=headers).status_code == admin.get(CLUSTERS, headers=headers).status_code == 403
    assert admin.post(SITE + "/pause-schedules", headers=headers).status_code == 403
    assert admin.post(SITE + "/schedule-policy", headers=headers, json={}).status_code == 403
    assert admin.get("/api/v1/overview/summary", headers=headers).status_code == 403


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


def test_legacy_trigger_alone_cannot_authorize_resume_and_mixed_egress(client):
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
    assert site["egressSummary"] == "mixed" and site["pausedScheduleCount"] == 0
    assert client.post(SITE + "/resume-schedules").json()["resumedCount"] == 0
    assert not app.store.get_collector(a["id"])["schedule"]["enabled"]
    assert not app.store.get_collector(b["id"])["schedule"]["enabled"]


def test_resume_only_manual_and_stagger_in_request_order(client, monkeypatch):
    values = sorted([source() for _ in range(5)], key=lambda item: item["id"], reverse=True)
    ids = [value["id"] for value in values]
    for key in ids:
        app.store.save_schedule(key, SCHEDULE)
    for _ in range(3):
        run(values[1], "failed")
    assert make_worker(app.store, None).maybe_pause_schedule_after_failures(ids[1])
    disabled = SCHEDULE | {"enabled": False}
    app.store.save_schedule(ids[1], disabled)
    app.store.save_schedule(ids[2], disabled, pause_reason="auth_expired")
    app.store.save_schedule(ids[3], disabled)
    other = source("other.org")
    items = [{"collectorId": key, "expectedRevision": rev} for key, rev in zip(ids, [2, 4, 3, 3, 1], strict=True)]
    items.append({"collectorId": other["id"], "expectedRevision": 1})
    policy = {"items": items, "cronExpression": "0 8 * * *", "staggerMinutes": 59}
    queries = count_queries(monkeypatch)
    result = client.post(SITE + "/schedule-policy", json=policy).json()
    validate_schema("SiteScheduleResult", result)
    assert result["updatedCount"] == 4
    assert result["conflicts"] == [items[4] | {"actualRevision": 2}, items[5] | {"actualRevision": None}]
    lock = next(q for q in queries if "SELECT c.id FROM collectors c" in q)
    assert "ORDER BY c.id" in lock
    if app.store.dialect.name == "postgresql":
        assert lock.endswith(" FOR UPDATE")
    schedules = [app.store.get_collector(key)["schedule"] for key in ids]
    assert [s["cronExpression"] for s in schedules] == ["0 8 * * *", "10 8 * * *", "20 8 * * *", "30 8 * * *", "22 3 * * *"]
    assert [s["pauseReason"] for s in schedules] == [None, "consecutive_failures", "auth_expired", "manual", None]
    assert [bool(s["nextRunAt"]) for s in schedules] == [True, False, False, False, True]
    assert client.get(SITES).json()["items"][0]["scheduleSummary"]["cronExpression"] == "mixed"
    assert any(event["action"] == "site.schedule_policy" for event in app.store.list_audit_events())
    assert client.post(SITE + "/resume-schedules").json() == {
        "host": "example.org", "resumedCount": 1, "skippedAuthExpiredCount": 1, "skippedFailurePausedCount": 1,
    }
    assert app.store.get_collector(ids[3])["schedule"]["pauseReason"] is None
    assert app.store.save_schedule(ids[1], SCHEDULE)["schedule"]["pauseReason"] is None
    assert client.post(SITE + "/schedule-policy", json=policy).json()["updatedCount"] == 0


def test_policy_rejects_unsafe_or_ambiguous_input(client):
    item = {"collectorId": source()["id"], "expectedRevision": 1}
    base = {"items": [item], "cronExpression": "0 8 * * *", "staggerMinutes": 20}
    for change in ({"items": []}, {"items": [item, item]}, {"items": [item | {"expectedRevision": True}]},
                   {"cronExpression": "*/5 * * * *"}, {"cronExpression": "45 8 * * *"}, {"cronExpression": "0 8 31 2 *"},
                   {"staggerMinutes": 60}, {"staggerMinutes": True}, {"preserveEnabled": False}, {"timezone": "invalid"}):
        assert client.post(SITE + "/schedule-policy", json=base | change).status_code == 422
    assert app.store.get_collector(item["collectorId"])["schedule"]["revision"] == 1


def test_effective_host_limit_on_site_detail_and_worker(client):
    a, b, c = source("EXAMPLE.org."), source(), source("other.org")
    with app.store.transaction() as conn:
        for item, cap in [(a, {"maxConcurrency": 2}), (b, {"maxConcurrency": 8, "requestsPerSecond": 1.5}), (c, {"maxConcurrency": 1})]:
            network_controls.save_routing(app.store, conn, item, {"rateLimitOverride": cap})
    expected = {"maxConcurrency": 2, "requestsPerSecond": 1.5}
    assert client.get(SITES).json()["items"][0]["effectiveRateLimit"] == expected
    assert client.get("/api/v1/collectors/" + b["id"]).json()["effectiveRateLimit"] == expected
    assert make_worker(app.store, None)._egress(b).host_limits == {"example.org": expected}


def test_summary_counts_all_sources_runs_and_delivery_failures(client, monkeypatch):
    items = [source() for _ in range(55)]
    key = items[-1]["id"]
    sink = app.store.create_sink(key, cipher=None, url="https://example.org/delivery")
    for event in ("record", "test_ignored"):
        delivery = app.store.enqueue_delivery(collector_id=key, sink_id=sink["id"], item_event_id=event)
        app.store.mark_delivery_dead_lettered(delivery["id"])
    with app.store.transaction() as conn:
        for index in range(205):
            app.store.save_run({"id": f"r{index}", "collectorId": key, "status": "succeeded"}, conn)
    run(items[0], "failed")
    run(items[1], "partially_succeeded", age=48)
    run(items[2], "auth_expired", age=180)
    app.store.save_schedule(items[0]["id"], SCHEDULE)
    app.store.save_schedule(items[0]["id"], SCHEDULE | {"enabled": False}, pause_reason="consecutive_failures")
    app.store.save_schedule(items[1]["id"], SCHEDULE)
    app.store.save_schedule(items[1]["id"], SCHEDULE | {"enabled": False})
    now = datetime.now(UTC)
    for item, minutes in zip(items[2:4], (11, 9), strict=True):
        due = (now - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
        with monkeypatch.context() as patch:
            patch.setattr(app.store, "next_schedule_time", lambda *_, stamp=due: stamp)
            app.store.save_schedule(item["id"], SCHEDULE)
        detail = client.get("/api/v1/collectors/" + item["id"]).json()
        validate_schema("ScheduleSummary", detail["scheduleSummary"])
        assert detail["scheduleSummary"]["overdue"] is (minutes == 11)
    for path in ("?limit=100", "?page=1&limit=100"):
        listed = client.get("/api/v1/collectors" + path).json()["items"]
        assert [row["id"] for row in listed if row["scheduleSummary"]["overdue"]] == [items[2]["id"]]
    assert client.get(SITES).json()["items"][0]["scheduleSummary"]["overdueCount"] == 1
    queries = count_queries(monkeypatch)
    summary = client.get("/api/v1/overview/summary?limit=3").json()
    assert len(queries) == 5
    validate_schema("OverviewSummary", summary)
    assert summary["collectorCount"] == summary["totalAttentionCount"] == 55
    assert summary["activeScheduleCount"] == summary["pausedScheduleCount"] == 2
    assert summary["trippedScheduleCount"] == summary["overdueScheduleCount"] == 1
    assert [v["reason"] for v in summary["attention"]] == ["consecutive_failures", "delivery_failed", "overdue"]
    assert summary["attention"][1]["deliveryFailureCount"] == 1
    assert summary["incidentCount"] == 3
    for name, size, partial in [("runs24h", 24, 0), ("runs7d", 7, 1)]:
        window = summary[name]
        assert len(window["trend"]) == size
        for field, count in dict(total=206 + partial, successful=205, failed=1, partial=partial).items():
            assert window[field] == count == sum(row[field] for row in window["trend"])


def test_racing_reverse_order_policies_update_each_revision_once(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from extrio import sites

    items = [{"collectorId": source()["id"], "expectedRevision": 1} for _ in range(6)]
    barrier = Barrier(2)

    def submit(reverse):
        audit = {"tenantId": "tests", "actorId": "operator", "requestId": str(reverse)}
        body = {"items": items[::-1] if reverse else items, "cronExpression": "0 9 * * *", "staggerMinutes": 29}
        barrier.wait(timeout=5)
        return sites.change_site(app.store, "example.org", "schedule-policy", audit, body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (True, False)))
    assert sorted((r["updatedCount"], len(r["conflicts"])) for r in results) == [(0, 6), (6, 0)]
    for item in items:
        schedule = app.store.get_collector(item["collectorId"])["schedule"]
        assert schedule["revision"] == 2 and not schedule["enabled"] and schedule["pauseReason"] is None


def test_summary_throughput_health_and_schedule(client, monkeypatch):
    item = source()
    key = item["id"]
    for index in range(14):
        run(item, "failed" if index == 0 else "succeeded", age=16-index)
    rid = run(item, "partially_succeeded", acceptedCount=1, integrityStatus="verified", paginationStopReason="max_items")
    app.store.save_items(rid, [
        {"id": decision, "collectorId": key, "entityKey": decision, "decision": decision, "observedAt": "2026-01-01T00:00:00Z"}
        for decision in ("accepted", "rejected")
    ])
    now = datetime.now(UTC)
    due = now.isoformat().replace("+00:00", "Z")
    with monkeypatch.context() as patch:
        patch.setattr(app.store, "next_schedule_time", lambda *_: due)
        app.store.save_schedule(key, SCHEDULE)
    occurrence, = app.store.claim_due_schedules(now)
    app.store.finish_schedule_occurrence(occurrence["occurrenceKey"], status="dispatched", run_id=rid, reason=None)
    summary = client.get("/api/v1/overview/summary").json()
    validate_schema("OverviewSummary", summary)
    assert summary["verifiedRecordsTotal"] == 1 and summary["rulesVerified"]
    assert not summary["analyticsReady"] and summary["analyticsRows"] == 0
    assert summary["pendingProposalsCount"] == summary["incidentCount"] == 0
    completed, upcoming = summary["dailySchedule"]
    assert completed["state"] == "completed" and completed["recordsCount"] == 1
    assert upcoming["state"] == "scheduled" and upcoming["scheduledAt"] == completed["nextRunAt"]
    health, = summary["sourceHealth"]
    assert health["status"] == "partial" and health["limitReached"]
    assert health["recentStatuses"] == ["succeeded"] * 13 + ["partial"]
    assert health["healthRate"] == 1 and health["recentRecords"] == 1
    for series in summary["throughputSeries"].values():
        assert sum(point["records"] for point in series) == 1
        assert series[-1]["partialRuns"] == 1
        assert sum(point["failedRuns"] for point in series) == 1
