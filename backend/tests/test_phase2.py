import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import pytest
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_api import ready_review_collector
from test_collection_versions import client as client
from test_item_query import seed_entity_query
from test_job_recovery import DETAIL_HTML, LIST_HTML, make_worker, prepared_run, result_for
from test_mcp_server import REVIEW_DECISIONS

from extrio import analytics, app, user_cli
from extrio.auth import hash_password
from extrio.harvest import build_candidate
from extrio.run_dispatch import RunDispatcher
from extrio.store import DEFAULT_COLLECTION_POLICY, DEFAULT_COLLECTOR_SCHEDULE, Store, payload_hash

API = "/api/v1"
P = API + "/proposals"


def test_parquet_catalog_and_sandbox(admin, monkeypatch):
    source, _ = seed_entity_query(app.store)
    cid = source["collectionId"]
    _, agent = create(admin, scopes=["analytics:query"])
    rebuild = API + "/analytics/rebuild"
    assert admin.post(rebuild, headers=agent).status_code == 403
    assert admin.post(rebuild).status_code == 200
    summary = admin.get(API + "/overview/summary").json()
    assert summary["analyticsReady"] and summary["analyticsRows"] == 207
    folder = analytics.directory(app.store, cid)
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["rowCount"] == 207 and manifest["pendingQualityCount"] == 1
    file = folder / manifest["partitions"]["run_old"]["file"]
    stamp = file.stat().st_ino
    with duckdb.connect(str(folder.parent / "analytics.duckdb"), read_only=True) as db:
        assert db.execute("SELECT count(*) FROM latest_entities").fetchone() == (206,)
        assert db.execute("SELECT count(*) FROM latest_accepted_entities").fetchone() == (206,)
        assert set(analytics.COLUMNS) <= set(db.sql("SELECT * FROM observations").columns)
        assert admin.post(rebuild, json={"collectionId": cid}).status_code == 200
        assert db.execute("SELECT count(*) FROM observations").fetchone() == (207,)
    assert stamp == file.stat().st_ino
    file.unlink()
    assert admin.post(rebuild).status_code == 200 and file.exists()

    def query(sql, **extra):
        return admin.post(API + "/analytics/query", headers=agent, json={"collectionId": cid, "sql": sql, **extra})

    for sql in [
        "select 1;select 2",
        "PRAGMA version",
        "SELECT * FROM (SHOW ALL TABLES)",
        "call foo()",
        "copy observations to 'x'",
        "delete from observations",
        "create table example(id int)",
        "attach 'data'",
        "load httpfs",
        "install httpfs",
        "with x as (select 1) delete from observations",
        "select * from duckdb_settings()",
        "select current_setting('allowed_paths')",
        "select current_setting('enable_external_access')",
        "select * from pragma_version()",
        "select * from information_schema.tables",
        "select * from sqlite_master",
        "select * from visible",
        "select * from query_table('observations')",
        "select * from query('select 1')",
        "select * from json_execute_serialized_sql('{}')",
        "select * from glob('*.csv')",
        "select * from sniff_csv('test')",
        "select * from parquet_metadata('test')",
        "with t as (select * from duckdb_settings()) select * from t",
        "select * from observations where exists (select 1 from pragma_version())",
        "select * from observations union all select * from visible",
        "select * from read_csv('/etc/passwd')",
        "select * from read_parquet('https://example.invalid/file')",
    ]:
        assert query(sql).status_code == 422, sql
    assert query("select 'duckdb_settings()' as label").json()["rows"] == [{"label": "duckdb_settings()"}]
    assert query("select json_extract_string(extracted_json, '$.title') as title from observations limit 1").status_code == 200
    assert query("with t as (select * from observations), u as (select * from t) select count(*) as n from u").json()["rows"] == [
        {"n": 206}
    ]
    assert query("select count(*) as n from observations").json()["rows"] == [{"n": 206}]
    assert query("select count(*) as n from latest_entities").json()["rows"] == [{"n": 205}]
    assert query("select count(*) as n from latest_accepted_entities").json()["rows"] == [{"n": 206}]
    assert query("select count(*) as n from observations where _decision='rejected'").json()["rows"] == [{"n": 0}]
    assert query("select count(*) as n from observations", includeRejected=True).json()["rows"] == [{"n": 207}]
    bounded = query("select repeat('a', 60000) as field from range(10)").json()
    assert len(bounded["rows"]) == 8 and bounded["truncated"]
    result = query("with t as (select * from observations) select * from t", limit=2, includeRejected=True).json()
    assert len(result["rows"]) == 2 and result["truncated"] and result["untrustedContentNotice"]
    assert result["latestRunId"] and "coverageComplete" in result
    assert query("select repeat('x',70000)").json()["truncated"]
    assert query("select 1", limit=501).status_code == 422
    monkeypatch.setattr(analytics, "TIMEOUT", 0.05)
    assert query("select sum(sin(i)) from range(1000000000) t(i)").status_code == 408


async def test_failed_materialization_cannot_undo_run(client, monkeypatch, caplog):
    store, source, op, job = prepared_run(client)

    class Runtime:
        async def run(self, source, run, progress):
            return result_for(source, run)

    def fail(*args):
        raise OSError("out of space")

    monkeypatch.setattr(analytics, "partition", fail)
    await make_worker(store, Runtime()).process(job)
    assert store.get_operation(op["id"])["status"] == "succeeded" and store.list_items()
    assert analytics.status(store, source["collectionId"])["items"][0]["needsRebuild"]
    assert "retry analytics rebuild" in caplog.text


def propose(admin, agent, target, action="toggle_schedule", payload=None, **extra):
    result = admin.post(
        P,
        headers=agent,
        json={
            "targetType": "collector",
            "targetId": target["id"],
            "action": action,
            "expectedRevision": target.get("managementRevision", 0),
            "payload": payload if payload is not None else {"enabled": True},
            "rationale": "Review this change",
            **extra,
        },
    )
    assert result.status_code == 201, result.text
    p = result.json()
    assert p["proposedBy"]["type"] == "agent" and p["payloadDigest"] and p["webReviewPath"].endswith(p["id"])
    return P + "/" + p["id"]


def test_proposals_and_signed_review(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    source.update(
        status="ready_review", candidate=build_candidate(source, app.contracts, LIST_HTML, [("https://example.com/detail/a", DETAIL_HTML)])
    )
    store.save_collector(source)
    key = propose(admin, agent, source, "publish_rule", {"reviewDecisions": REVIEW_DECISIONS})
    assert admin.post(key + "/approve", headers=agent).status_code == 403
    toggle = propose(admin, agent, source)
    assert admin.get(API + "/overview/summary").json()["pendingProposalsCount"] == 2
    reviewer = store.create_user(
        username="reviewer", display_name="Reviewer", role="reviewer", password_hash=hash_password("review-fixture")
    )
    assert admin.post(API + "/auth/login", json={"username": "reviewer", "password": "review-fixture"}).status_code == 200
    assert admin.post(toggle + "/approve").status_code == 403
    signed = admin.post(key + "/approve")
    assert signed.status_code == 200, signed.text
    result = signed.json()
    assert result["status"] == "executed" and result["receipt"]["auditEventId"]
    integrity = app.verified_run_integrity(store.get_collector(source["id"]))
    assert store.get_rule_attestation(integrity["attestationId"])["approval"]["reviewerSubjectIds"] == [reviewer["id"]]
    assert admin.post(key + "/approve").status_code == 409
    event = store.list_audit_events()[0]
    assert event["details"]["approvedBy"] == reviewer["id"] and event["details"]["proposedBy"]["name"] == "Test"
    assert store.verify_audit_chain(app.settings.tenant_id)
    assert admin.post(toggle + "/reject", json={"note": "invalid"}).json()["status"] == "rejected"


def test_proposal_drift_expiry_and_execution(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    source = app.store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    first = propose(admin, agent, source)
    stale = propose(admin, agent, source)
    assert admin.post(first + "/approve").json()["receipt"]["afterSummary"]["schedule"]["enabled"]
    assert admin.post(stale + "/approve").status_code == 409
    expire = propose(admin, agent, source)
    with app.store.transaction() as conn:
        conn.execute("UPDATE agent_proposals SET expires_at='2001-01-01T00:00:00Z' WHERE id=?", (expire.split("/")[-1],))
    assert admin.post(expire + "/approve").status_code == 409
    assert admin.get(expire, headers=agent).json()["status"] == "expired"
    change = propose(admin, agent, source, "update_collector_intent", {"intent": "Changed"})
    assert admin.post(change + "/approve").json()["receipt"]["afterSummary"]["intent"] == "Changed"
    delete = propose(admin, agent, app.store.get_collector(source["id"]), "delete_collector", {})
    assert admin.post(delete + "/approve").json()["receipt"]["afterSummary"]["deleted"]


async def test_cli(admin, monkeypatch):
    source, _ = seed_entity_query(app.store)
    cid = source["collectionId"]
    monkeypatch.setenv("EXTRIO_SESSION", admin.cookies.get("extrio_session"))

    async def invoke(*args):
        return await user_cli.execute(user_cli.parse(args), transport=httpx.ASGITransport(app=app.app))

    await invoke("analytics", "rebuild", "--collection", cid)
    assert (await invoke("analytics", "status"))["items"]
    assert (await invoke("data", "sql", "--collection", cid, "--sql", "select 1 as n", "--json"))["rows"] == [{"n": 1}]
    for action in ("reject", "approve"):
        p = await invoke(
            "proposals",
            "create",
            "--target-type",
            "collector",
            "--target-id",
            source["id"],
            "--action",
            "toggle_schedule",
            "--expected-revision",
            str(source.get("managementRevision", 0)),
            "--payload",
            '{"enabled":true}',
            "--rationale",
            "test",
        )
        assert (await invoke("proposals", "list", "--status", "pending"))["total"] == 1
        assert (await invoke("proposals", "get", p["id"]))["status"] == "pending"
        assert (await invoke("proposals", action, p["id"], "--note", "decision"))["status"] in ("rejected", "executed")


def test_proposal_migration_parity():
    root = Path(__file__).parents[1] / "migrations"
    assert (root / "016_agent_proposals.sqlite.sql").read_text().replace("_json TEXT", "_json JSONB") == (
        root / "016_agent_proposals.pg.sql"
    ).read_text()


def test_collection_deletion_and_delivery_replay(admin, tmp_path):
    from test_delivery import make_delivery_chain

    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    collection = store.create_collection("Empty", "Collect")
    key = propose(admin, agent, collection, "delete_collection", {}, targetType="collection", expectedRevision=collection["revision"])
    assert admin.post(key + "/approve").json()["status"] == "executed"
    assert store.get_collection(collection["id"]) is None
    *_, delivery = make_delivery_chain(tmp_path, store_override=store)
    key = propose(admin, agent, delivery, "replay_delivery", {}, targetType="delivery", expectedRevision=delivery["redeliveryCount"])
    assert admin.post(key + "/approve").json()["receipt"]["afterSummary"]["redeliveryCount"] == 1
    assert store.get_delivery(delivery["id"])["redeliveryCount"] == 1


def test_concurrent_approval_and_changed_payload(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    key = propose(admin, agent, source)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(admin.post, [key + "/approve"] * 2))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert store.get_collector(source["id"])["schedule"]["revision"] == 2
    key = propose(admin, agent, source, payload={"enabled": False})
    with store.transaction() as conn:
        conn.execute(
            "UPDATE agent_proposals SET payload_json=? WHERE id=?", (store.dialect.json_param({"enabled": True}), key.split("/")[-1])
        )
    result = admin.post(key + "/approve")
    assert result.status_code == 409 and result.json()["code"] == "PAYLOAD_DIGEST_MISMATCH"
    assert store.get_collector(source["id"])["schedule"]["revision"] == 2


def test_proposal_idempotency_and_read_scope(admin):
    _, first = create(admin, scopes=["proposals:create"])
    _, second = create(admin, scopes=["proposals:create"])
    source = app.store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    headers = {**first, "Idempotency-Key": "proposal-test-create"}
    barrier = threading.Barrier(4, timeout=10)

    def submit(_):
        barrier.wait()
        return propose(admin, headers, source)

    with ThreadPoolExecutor(max_workers=4) as executor:
        key, *others = executor.map(submit, range(4))
    assert others == [key] * 3
    assert propose(admin, headers, source) == key
    assert admin.get(P, headers=first).json()["total"] == 1
    assert admin.get(P, headers=second).json()["total"] == 0
    assert admin.get(key, headers=second).status_code == 404
    assert admin.post(key + "/reject", headers=first, json={"note": "reject"}).status_code == 403


def test_connection_policy_and_concurrent_query_limit(admin, monkeypatch):
    store = app.store
    cid = store.create_collection("Queries", "Collect")["id"]
    analytics.rebuild(store, cid)
    ready = threading.Barrier(3, timeout=5)
    release = threading.Event()
    execute = analytics.execute

    def hold(db, spec, sql):
        for name in (
            "enable_external_access",
            "allow_community_extensions",
            "allow_unsigned_extensions",
            "allow_persistent_secrets",
            "python_enable_replacements",
        ):
            assert db.execute("SELECT current_setting(?)", [name]).fetchall()[0] == (False,)
        assert db.execute("SELECT current_setting('threads')").fetchall()[0] == (1,)
        with pytest.raises(duckdb.PermissionException):
            db.execute("SELECT * FROM read_csv('/etc/passwd')")
        ready.wait()
        assert release.wait(5)
        return execute(db, spec, sql)

    def query():
        return admin.post(API + "/analytics/query", json={"collectionId": cid, "sql": "select 1 as n"})

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as executor:
        patch.setattr(analytics, "execute", hold)
        running = [executor.submit(query) for _ in range(2)]
        try:
            ready.wait()
            result = query()
            assert result.status_code == 429 and result.json()["retryable"]
        finally:
            release.set()
        assert all(task.result().status_code == 200 for task in running)
    assert query().status_code == 200


def test_scoped_rebuild_skips_bad_collection(client, caplog):
    from test_api_output import output_item, seed_items

    store = app.store
    other, _ = seed_entity_query(store)
    damaged = other["collectionId"]
    source = store.create_collector(
        "Healthy", "Collect", "https://extra.test", "extra.test", collection_id="collection_extra", collection_name="Extra"
    )
    healthy = source["collectionId"]
    seed_items(store, source["id"], "run_extra", [output_item("extra", source["id"], "run_extra", "2026-09-09 10:00", "key_000")])
    analytics.rebuild(store)
    folder = analytics.directory(store, damaged)
    manifest = folder / "manifest.json"
    original = manifest.read_bytes()
    part = folder / json.loads(original)["partitions"]["run_old"]["file"]
    for damage in ("manifest", "wrong_file", "missing", "parquet"):
        if damage == "manifest":
            manifest.write_bytes(b"{")
        elif damage == "wrong_file":
            bad = json.loads(original)
            bad["partitions"]["run_old"]["file"] = "../elsewhere.parquet"
            manifest.write_text(json.dumps(bad))
        elif damage == "missing":
            part.unlink()
        else:
            part.write_bytes(b"invalid data")
        result = client.post(API + "/analytics/rebuild", json={"collectionId": healthy})
        assert result.status_code == 200 and not result.json()["items"][0]["needsRebuild"]
        assert (folder / "needs-rebuild").is_file()
        unavailable = client.post(API + "/analytics/query", json={"collectionId": damaged, "sql": "SELECT * FROM observations"})
        assert unavailable.status_code == 409 and unavailable.json()["code"] == "ANALYTICS_NOT_READY"
        assert next(x for x in analytics.status(store)["items"] if x["collectionId"] == damaged)["needsRebuild"]
        with duckdb.connect(str(folder.parent / "analytics.duckdb"), read_only=True) as db:
            assert db.execute("SELECT _item_id FROM observations").fetchall() == [("extra",)]
        analytics.rebuild(store, damaged)
        assert not (folder / "needs-rebuild").exists() and part.exists()
    assert "Skipping damaged analytics collection" in caplog.text


def test_coalesced_analytics_queue(client, monkeypatch):
    from extrio.worker import AnalyticsPublisher

    store = app.store
    first, _ = seed_entity_query(store)
    worker = make_worker(store, None)
    started, release = threading.Event(), threading.Event()
    calls = []

    def rebuild(target, cid, *, incremental):
        assert target is store and incremental
        calls.append(cid)
        started.set()
        release.wait(5)

    monkeypatch.setattr(analytics, "rebuild", rebuild)
    with ThreadPoolExecutor(max_workers=1) as executor:
        worker._publisher = AnalyticsPublisher(store, executor)
        worker.publish_analytics("run_old")
        try:
            assert started.wait(5)
            with ThreadPoolExecutor(max_workers=4) as producers:
                list(producers.map(worker.publish_analytics, ["run_new", "run_old"] * 10))
            worker._publisher.enqueue("other")
            worker._publisher.enqueue("other")
            assert worker._publisher.pending == {first["collectionId"], "other"}
        finally:
            release.set()
    assert calls == [first["collectionId"], first["collectionId"], "other"]
    assert not worker._publisher.pending


def test_reject_invalid_signed_decisions_and_large_proposals(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    source.update(
        status="ready_review", candidate=build_candidate(source, app.contracts, LIST_HTML, [("https://example.com/detail/a", DETAIL_HTML)])
    )
    store.save_collector(source)
    body = {
        "action": "publish_rule",
        "targetType": "collector",
        "targetId": source["id"],
        "expectedRevision": source.get("managementRevision", 0),
        "rationale": "review",
    }

    def submit(decisions, impact=None):
        return admin.post(P, headers=agent, json={**body, "payload": {"reviewDecisions": decisions}, "impactSummary": impact or {}})

    extra = {**REVIEW_DECISIONS, "unexpected": "approved"}
    for invalid in (extra, {**REVIEW_DECISIONS, "title": "unknown"}, {**REVIEW_DECISIONS, "title": []}):
        assert submit(invalid).status_code == 422
    for invalid in (submit({"太" * 22000: "approved"}), submit(REVIEW_DECISIONS, {"scope": "大" * 22000})):
        assert invalid.status_code == 422 and invalid.json()["code"] == "PROPOSAL_TOO_LARGE"
    assert admin.get(P).json()["total"] == 0
    result = admin.post(
        API + "/collectors/" + source["id"] + "/publish",
        json={"reviewDecisions": extra},
        headers={"Idempotency-Key": "prevent-extra-decision"},
    )
    assert result.status_code == 409 and result.json()["code"] == "REVIEW_DECISION_INVALID"
    assert store.list_rule_versions_for_collector(source["id"]) == []


def test_expired_read_has_no_write_transaction(admin, monkeypatch):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    key = propose(admin, agent, source)
    with store.transaction() as conn:
        conn.execute("UPDATE agent_proposals SET expires_at='2001-01-01T00:00:00Z'")
    propose(admin, agent, source)
    with store.transaction() as writer:
        with monkeypatch.context() as patch:
            patch.setattr(store, "transaction", lambda: pytest.fail("GET opened a write transaction"))
            assert admin.get(key).json()["status"] == "expired"
            for status in ("expired", "pending"):
                result = admin.get(P, params={"status": status}).json()
                assert result["total"] == len(result["items"]) == 1 and result["items"][0]["status"] == status
            assert sorted(p["status"] for p in admin.get(P).json()["items"]) == ["expired", "pending"]
        assert writer.execute("SELECT count(*) AS n FROM agent_proposals WHERE status='pending'").fetchone()["n"] == 2


def test_proposal_request_response_contracts(admin):
    from jsonschema import Draft202012Validator

    def schema(name):
        return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": app.contracts.openapi["components"]})

    target = app.store.create_collector("Example", "Collect", "https://example.com/", "example.com")
    body = {
        "targetId": target["id"],
        "action": "toggle_schedule",
        "targetType": "collector",
        "rationale": "Confirm schedule",
        "expectedRevision": 0,
        "payload": {"enabled": True},
        "payloadDigest": None,
        "expiresInSeconds": 60,
    }
    validator = schema("ProposalInput")
    validator.validate(body)
    for delta in ({"extra": True}, {"targetId": ""}, {"targetId": "a" * 201}, {"expectedRevision": 2147483648}):
        assert not validator.is_valid({**body, **delta})
        assert admin.post(P, json={**body, **delta}).status_code == 422
    result = admin.post(P, json=body)
    assert result.status_code == 201
    value = result.json()
    schema("Proposal").validate(value)
    assert "expiresInSeconds" not in value
    assert not schema("Proposal").is_valid({**value, "expiresInSeconds": 1})
    for name, action in (("ApprovalInput", "approve"), ("RejectionInput", "reject")):
        invalid = {"note": "Review", "extra": False}
        assert not schema(name).is_valid(invalid)
        assert admin.post(P + "/" + value["id"] + "/" + action, json=invalid).status_code == 422


def test_full_notice_body_roundtrips_through_parquet_duckdb_and_query(admin):
    from test_api_output import output_item, seed_items

    source = app.store.create_collector("Notices", "Collect", "https://one.example.com/list", "one.example.com")
    cid = source["collectionId"]
    content = "真实段落\n" * 100 + "最后一段"
    row = output_item("notice", source["id"], "run_body", "2026-09-01 10:00", "key", extracted={"content": content})
    seed_items(app.store, source["id"], "run_body", [{**row, "content": content}])
    analytics.rebuild(app.store, cid)
    folder = analytics.directory(app.store, cid)
    file = folder / json.loads((folder / "manifest.json").read_text())["partitions"]["run_body"]["file"]
    sql = "select json_extract_string(extracted_json, '$.content') as body from latest_accepted_entities"
    with duckdb.connect(str(folder.parent / "analytics.duckdb"), read_only=True) as db:
        assert db.execute(sql).fetchall() == [(content,)]
        assert db.execute(sql.replace("latest_accepted_entities", "read_parquet(?)"), [str(file)]).fetchall() == [(content,)]
    query = f"select length(body) as chars from ({sql})"
    result = admin.post(API + "/analytics/query", json={"collectionId": cid, "sql": query})
    assert result.json()["rows"] == [{"chars": len(content)}]


@pytest.mark.parametrize("action,payload", [
    ("toggle_schedule", {"enabled": False}),
    ("delete_collector", {}),
    ("update_collector_intent", {"intent": "Changed"}),
])
async def test_pending_approvals_survive_scheduled_run(admin, action, payload):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = ready_review_collector(store)
    cid = source["id"]
    publish = propose(admin, agent, source, "publish_rule", {"reviewDecisions": REVIEW_DECISIONS})
    source.update(previewItems=[], qualityBacklogCount=3, updatedAt="refreshed")
    store.save_collector(source)
    assert admin.post(publish + "/approve").status_code == 200
    source = store.save_schedule(cid, {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True})
    pending = propose(admin, agent, source, action, payload)
    store.claim_due_schedules(datetime.now(UTC) + timedelta(days=1))
    RunDispatcher(store, app.contracts, app.settings.tenant_id).dispatch_schedules()

    class Runtime:
        async def run(self, source, run, progress):
            return result_for(source, run)

    await make_worker(store, Runtime()).process(store.claim_job(60))
    current = store.get_collector(cid)
    assert current["schedule"]["lastTriggeredAt"] and store.get_run(current["latestRunId"])["status"] == "succeeded"
    assert admin.post(pending + "/approve").json()["status"] == "executed"
    if action == "delete_collector":
        assert store.get_collector(cid) is None
    elif action == "toggle_schedule":
        assert not store.get_collector(cid)["schedule"]["enabled"]
    else:
        assert store.get_collector(cid)["intent"] == "Changed"


@pytest.mark.parametrize("action,payload", [
    ("publish_rule", {"reviewDecisions": REVIEW_DECISIONS}),
    ("update_collector_intent", {"intent": "New objective"}),
    ("toggle_schedule", {"enabled": True}),
])
def test_approvals_detect_semantic_changes_without_management_revision(admin, action, payload):
    _, agent = create(admin, scopes=["proposals:create"])
    source = ready_review_collector(app.store)
    proposal = propose(admin, agent, source, action, payload)
    if action == "publish_rule":
        source["candidate"]["gatherSpec"]["collect"]["list"]["itemsSelector"] = ".different"
        app.store.save_collector(source)
    elif action == "toggle_schedule":
        app.store.save_schedule(source["id"], {**DEFAULT_COLLECTOR_SCHEDULE, "cronExpression": "1 9 * * *"})
    else:
        source["intent"] = "Other objective"
        app.store.save_collector(source)
    result = admin.post(proposal + "/approve")
    assert result.status_code == 409 and result.json()["code"] == "REVISION_CONFLICT"
    assert admin.get(proposal).json()["status"] == "pending"


def race(admin, method, url, status, body=None):
    headers = {"Idempotency-Key": "concurrent-write-command"}
    barrier = threading.Barrier(4, timeout=10)

    def submit(_):
        barrier.wait()
        return admin.request(method, url, headers=headers, json=body)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(submit, range(4)))
    assert [r.status_code for r in results] == [status] * 4
    assert sum(r.headers.get("Idempotency-Replayed") == "true" for r in results) == 3
    if status == 204:
        assert all(not r.content for r in results)
        return
    assert all(r.json() == results[0].json() for r in results)
    return results[0].json()


def test_concurrent_sink_commands_have_one_effect_and_one_receipt(admin):
    source = app.store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    path = f"/api/v1/collectors/{source['id']}/sinks"
    headers = {"Idempotency-Key": "concurrent-write-command"}

    created = race(admin, "POST", path, 201, {"url": "https://example.com/test"})
    assert len(app.store.list_sinks_for_collector(source["id"])) == 1
    conflict = admin.post(path, headers=headers, json={"url": "https://example.com/other"})
    assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    target = path + "/" + created["id"]
    assert race(admin, "PUT", target, 200, {"enabled": False})["version"] == 2
    assert app.store.get_sink(created["id"])["version"] == 2
    delivery = race(admin, "POST", target + "/test", 202)
    assert len(app.store.list_deliveries_for_collector(source["id"])) == 1
    race(admin, "POST", f"/api/v1/deliveries/{delivery['id']}/redeliver", 200)
    assert app.store.get_delivery(delivery["id"])["redeliveryCount"] == 1
    race(admin, "DELETE", target, 204)
    assert app.store.get_sink(created["id"]) is None


def test_sink_and_receipt_rollback_together_off_event_loop(admin, monkeypatch):
    source = app.store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    path = f"/api/v1/collectors/{source['id']}/sinks"
    headers = {"Idempotency-Key": "sink-rollback-test"}
    body = {"url": "https://example.com/test"}
    loop_thread = admin.portal.call(threading.get_ident)
    session = app.store.get_auth_session
    record = Store.record

    def check_session(token):
        assert threading.get_ident() != loop_thread
        return session(token)

    def fail_before_commit(*args):
        assert threading.get_ident() != loop_thread
        record(*args)
        raise RuntimeError("receipt rollback")

    with monkeypatch.context() as patch:
        patch.setattr(app.store, "get_auth_session", check_session)
        patch.setattr(Store, "record", fail_before_commit)
        with pytest.raises(RuntimeError, match="receipt rollback"):
            admin.post(path, headers=headers, json=body)
    assert not app.store.list_sinks_for_collector(source["id"])
    result = admin.post(path, headers=headers, json=body)
    assert result.status_code == 201 and "Idempotency-Replayed" not in result.headers
    assert app.store.get_sink(result.json()["id"])


@pytest.mark.parametrize("action", ["toggle_schedule", "delete_collector"])
@pytest.mark.parametrize("missing_schedule", [False, True])
def test_unversioned_pending_proposals_keep_the_original_precondition(admin, action, missing_schedule):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    if missing_schedule:
        source = store.save_schedule(source["id"], {**DEFAULT_COLLECTOR_SCHEDULE, "cronExpression": "5 9 * * *"})
        source.pop("schedule")
        store.save_collector(source)
    original = payload_hash(store.get_collector(source["id"]))
    path = propose(admin, agent, source, action, {} if action == "delete_collector" else {"enabled": True})
    with store.transaction() as conn:
        conn.execute("UPDATE agent_proposals SET target_digest=? WHERE target_id=?", (original, source["id"]))

    # Even a field outside the semantic digest invalidates the legacy full-state hash.
    store.save_collector({**source, "updatedAt": "changed"})
    assert_stale(admin, path)
    store.save_collector(source)
    result = admin.post(path + "/approve")
    assert result.status_code == 200, result.text
    event = store.list_audit_events()[0]
    assert event["id"] == result.json()["receipt"]["auditEventId"]
    assert event["beforeDigest"] == original
    current = store.get_collector(source["id"])
    if action == "delete_collector":
        assert current is None
    else:
        assert current["schedule"]["enabled"]
        if missing_schedule:
            assert current["schedule"]["cronExpression"] == "5 9 * * *"


def assert_stale(admin, path):
    result = admin.post(path + "/approve")
    assert result.status_code == 409 and result.json()["code"] == "REVISION_CONFLICT", result.text
    assert admin.get(path).json()["status"] == "pending"


def test_draft_approvals_cannot_invalidate_published_rule_or_schedule(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    change = propose(admin, agent, source, "update_collector_intent", {"intent": "Changed"})
    delete = propose(admin, agent, source, "delete_collector", {})
    toggle = propose(admin, agent, source)
    source.update(
        status="ready_review", candidate=build_candidate(source, app.contracts, LIST_HTML, [("https://example.com/detail/a", DETAIL_HTML)])
    )
    store.save_collector(source)
    publish = propose(admin, agent, source, "publish_rule", {"reviewDecisions": REVIEW_DECISIONS})
    assert admin.post(publish + "/approve").status_code == 200
    assert_stale(admin, toggle)
    live = store.save_schedule(source["id"], {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True})
    assert_stale(admin, change)
    assert_stale(admin, delete)
    assert store.get_collector(source["id"]) == live


def test_each_execution_input_invalidates_pending_approvals(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = ready_review_collector(store)
    edit = propose(admin, agent, source, "update_collector_intent", {"intent": "Changed"})
    delete = propose(admin, agent, source, "delete_collector", {})
    toggle = propose(admin, agent, source)
    for key, value, stale in [
        ("activeRuleVersion", "replacement", [edit, delete, toggle]),
        ("status", "exploring", [edit, delete, toggle]),
        ("collectionVersion", "replacement", [edit, delete]),
        ("pendingCollectionVersion", "new", [edit, delete]),
        ("candidate", None, [edit]),
    ]:
        store.save_collector({**source, key: value})
        for path in stale:
            assert_stale(admin, path)
    store.save_collector(source)
    policy = source["collectionPolicy"]
    store.create_collection_policy(source["id"], {**DEFAULT_COLLECTION_POLICY, "maxPages": policy["maxPages"] + 1})
    assert_stale(admin, toggle)
    store.save_schedule(source["id"], {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True})
    assert_stale(admin, edit)
    assert_stale(admin, delete)


def test_delete_binds_history_and_sink_identity_even_with_unchanged_counts(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    store = app.store
    source = store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    cid = source["id"]
    draft = propose(admin, agent, source, "delete_collector", {})
    store.save_schedule(cid, DEFAULT_COLLECTOR_SCHEDULE)  # New history, still disabled.
    assert_stale(admin, draft)
    path = f"{API}/collectors/{cid}/sinks"

    def add_sink(suffix):
        result = admin.post(path, headers={"Idempotency-Key": "create-sink-for-" + suffix}, json={"url": "https://example.com/" + suffix})
        assert result.status_code == 201
        return result.json()["id"]

    original = add_sink("one")
    delete = propose(admin, agent, source, "delete_collector", {})
    store.delete_sink(original)
    add_sink("two")
    assert_stale(admin, delete)


def test_toggle_tolerates_legacy_source_without_schedule(admin):
    _, agent = create(admin, scopes=["proposals:create"])
    source = app.store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    source = app.store.save_schedule(source["id"], {**DEFAULT_COLLECTOR_SCHEDULE, "cronExpression": "5 9 * * *"})
    source.pop("schedule")
    app.store.save_collector(source)
    path = propose(admin, agent, source)
    assert admin.post(path + "/approve").json()["status"] == "executed"
    assert app.store.get_collector(source["id"])["schedule"]["cronExpression"] == "5 9 * * *"


def model_body(index):
    providers = [
        {"id": name, "name": name, "provider": "openai", "baseUrl": "https://example.com/v1", "enabled": True}
        for name in ("provider_legacy", "provider_other")
    ]
    providers[index]["apiKey"] = "fixture-" + str(index)
    return {"providers": providers, "models": [], "defaultModelId": None}


def test_concurrent_commands_replay_the_same_committed_result(admin):
    user = race(admin, "POST", API + "/users", 201, {"username": "member", "password": "member-test", "role": "engineer"})
    updated = race(admin, "PATCH", API + "/users/" + user["id"], 200, {"displayName": "Updated", "password": "updated-test"})
    assert updated["displayName"] == "Updated"
    race(admin, "PUT", API + "/settings/platform", 200, {"allowAnonymousHttp": False})
    saved = race(admin, "PUT", API + "/settings/models", 200, model_body(0))
    assert saved["providers"][0]["credentialConfigured"]
    legacy = {"provider": "openai", "baseUrl": "https://example.com/v1", "model": "fixture", "secretRef": "env:EXTRIO_FIXTURE"}
    race(admin, "PUT", API + "/settings/model", 200, legacy)
    assert "provider_legacy" not in app.provider_credentials(app.store)
    batch = {"collectionName": "Batch", "intent": "Collect", "sources": [{"entryUrl": f"https://example.com/{i}"} for i in range(3)]}
    result = race(admin, "POST", API + "/collectors/batch", 200, batch)
    assert result["createdCount"] == 3
    assert {row["collectionId"] for row in app.store.list_collectors()} == {result["collectionId"]}
    body = {"name": "Single", "intent": "Collect", "sourceUrl": "https://example.com/single"}
    source = race(admin, "POST", API + "/collectors", 201, body)
    operation = admin.post(API + "/collectors/" + source["id"] + "/explorations", headers={"Idempotency-Key": "start-for-cancel-test"})
    assert operation.status_code == 202
    cancelled = race(admin, "POST", API + "/operations/" + operation.json()["id"] + "/cancel", 200)
    assert cancelled["status"] == "cancelled"


def test_concurrent_model_updates_preserve_each_others_keys(admin):
    barrier = threading.Barrier(2, timeout=10)

    def submit(index):
        barrier.wait()
        return admin.put(API + "/settings/models", headers={"Idempotency-Key": f"model-concurrent-{index}"}, json=model_body(index))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, range(2)))
    assert all(r.status_code == 200 for r in responses)
    assert sorted(sum(p["credentialConfigured"] for p in r.json()["providers"]) for r in responses) == [1, 2]
    credentials = app.provider_credentials(app.store)
    for index, key in enumerate(("provider_legacy", "provider_other")):
        assert app.credential_cipher.decrypt(credentials[key]) == f"fixture-{index}"


def test_failed_receipt_rolls_back_batch_user_password_and_configuration(admin, monkeypatch):
    store = app.store
    user = store.create_user(username="member", role="engineer", display_name="Member", password_hash="fixture")
    initial = store.get_auth_credentials("member")

    def fail_record(*args):
        raise RuntimeError("receipt failed")

    monkeypatch.setattr(Store, "record", fail_record)
    headers = {"Idempotency-Key": "receipt-rollback-test"}
    with pytest.raises(RuntimeError, match="receipt failed"):
        admin.patch(API + "/users/" + user["id"], headers=headers, json={"role": "reviewer", "password": "changed-test"})
    assert store.get_auth_credentials("member") == initial
    assert store.get_user(user["id"]) == user
    with pytest.raises(RuntimeError, match="receipt failed"):
        admin.put(API + "/settings/models", headers=headers, json=model_body(0))
    assert not store.get_platform_setting("model-configurations")
    assert not store.get_platform_setting("model-provider-credentials")
    with pytest.raises(RuntimeError, match="receipt failed"):
        admin.post(API + "/collectors/batch", headers=headers, json={
            "collectionName": "Batch", "intent": "Collect", "sources": [{"entryUrl": f"https://example.com/{i}"} for i in range(2)],
        })
    assert not store.list_collectors() and not store.list_collections()


def test_transaction_store_shares_initialized_state(tmp_path):
    store = Store(tmp_path / "bound.sqlite", database_url="")
    marker = store.extension_state = object()
    with store.transaction() as conn:
        bound = store.with_connection(conn)
        assert bound.extension_state is marker
        with bound.connect() as read, bound.transaction() as write:
            assert read is write is conn
    assert store._connection is None
