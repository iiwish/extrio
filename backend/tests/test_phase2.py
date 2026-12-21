import json
from pathlib import Path

import duckdb
import httpx
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_collection_versions import client as client
from test_item_query import seed_entity_query
from test_job_recovery import DETAIL_HTML, LIST_HTML, make_worker, prepared_run, result_for
from test_mcp_server import REVIEW_DECISIONS

from extrio import analytics, app, user_cli
from extrio.auth import hash_password
from extrio.harvest import build_candidate

API = "/api/v1"
P = API + "/proposals"


def test_parquet_catalog_and_sandbox(admin, monkeypatch):
    source, _ = seed_entity_query(app.store)
    cid = source["collectionId"]
    _, agent = create(admin, scopes=["analytics:query"])
    rebuild = API + "/analytics/rebuild"
    assert admin.post(rebuild, headers=agent).status_code == 403
    assert admin.post(rebuild).status_code == 200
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
        "call foo()",
        "copy observations to 'x'",
        "delete from observations",
        "create table example(id int)",
        "attach 'data'",
        "load httpfs",
        "install httpfs",
        "with x as (select 1) delete from observations",
        "select * from read_csv('/etc/passwd')",
        "select * from read_parquet('https://example.invalid/file')",
    ]:
        assert query(sql).status_code == 422, sql
    assert query("select current_setting('enable_external_access') as external_access").json()["rows"] == [{"external_access": False}]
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
    from concurrent.futures import ThreadPoolExecutor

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
        conn.execute("UPDATE agent_proposals SET payload_json=? WHERE id=?",
                     (store.dialect.json_param({"enabled": True}), key.split("/")[-1]))
    result = admin.post(key + "/approve")
    assert result.status_code == 409 and result.json()["code"] == "PAYLOAD_DIGEST_MISMATCH"
    assert store.get_collector(source["id"])["schedule"]["revision"] == 2


def test_proposal_idempotency_and_read_scope(admin):
    _, first = create(admin, scopes=["proposals:create"])
    _, second = create(admin, scopes=["proposals:create"])
    source = app.store.create_collector("Source", "Collect", "https://example.com/list", "example.com")
    headers = {**first, "Idempotency-Key": "proposal-test-create"}
    key = propose(admin, headers, source)
    assert propose(admin, headers, source) == key
    assert admin.get(P, headers=first).json()["total"] == 1
    assert admin.get(P, headers=second).json()["total"] == 0
    assert admin.get(key, headers=second).status_code == 404
    assert admin.post(key + "/reject", headers=first, json={"note": "reject"}).status_code == 403
