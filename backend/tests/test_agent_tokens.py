import json
from pathlib import Path

import httpx
import pytest
from test_collection_versions import client as client
from test_item_query import seed_entity_query

from extrio import app, user_cli
from extrio.auth import session_token_hash

ROOT = "/api/v1/agent-tokens"


@pytest.fixture
def admin(client, monkeypatch):
    monkeypatch.setattr(app.settings, "auth_enabled", True)
    assert client.post("/api/v1/auth/setup", json={"username": "admin", "password": "fixture-admin"}).status_code == 200
    return client


def create(admin, role="engineer", scopes=("data:read",)):
    result = admin.post(ROOT, json={"name": "Test", "role": role, "scopes": scopes})
    assert result.status_code == 201 and result.headers["cache-control"] == "no-store"
    row = result.json()
    return row, {"Authorization": "Bearer " + row["token"]}


def test_scope_role_and_lifecycle(admin):
    row, bearer = create(admin)
    assert row["token"].startswith(row["tokenPrefix"]) and row["tokenPrefix"].startswith("ext_")
    with app.store.connect() as conn:
        stored = conn.execute("SELECT * FROM agent_tokens").fetchone()
        assert stored["token_hash"] == session_token_hash(row["token"])
        assert row["token"] not in str(dict(stored))
    assert admin.get("/api/v1/items", headers=bearer).status_code == 200
    listed = admin.get(ROOT).json()["items"][0]
    assert listed["lastUsedAt"] and "token" not in listed and "tokenHash" not in listed
    assert admin.get("/api/v1/collectors", headers=bearer).status_code == 403
    assert admin.post("/api/v1/collections", headers=bearer).status_code == 403
    assert admin.get(ROOT).json()["items"][0]["lastUsedAt"] == listed["lastUsedAt"]
    _, viewer = create(admin, "viewer", ["collections:write"])
    assert admin.post("/api/v1/collections", headers=viewer).status_code == 403
    _, privileged = create(admin, "administrator", ["read:all", "collections:write"])
    for path in (ROOT, ROOT + "/" + row["id"] + "/revoke", "/api/v1/collectors/c/publish", "/api/v1/users"):
        assert admin.post(path, headers=privileged, json={}).status_code == 403
    assert admin.get(ROOT, headers=privileged).status_code == 403
    assert admin.delete("/api/v1/collections/x", headers=privileged).status_code == 403
    assert admin.post(ROOT + "/" + row["id"] + "/revoke").json()["status"] == "revoked"
    assert admin.get("/api/v1/items", headers=bearer).status_code == 401
    assert admin.get("/api/v1/items", headers={"Authorization": "Bearer ext_invalid"}).status_code == 401
    with app.store.transaction() as conn:
        conn.execute("UPDATE agent_tokens SET expires_at='2001-01-01T00:00:00Z'")
    assert admin.get("/api/v1/items", headers=privileged).status_code == 401
    for patch in ({"role": "unknown"}, {"scopes": ["*"]}, {"scopes": []}, {"expiresAt": "2001-01-01T00:00:00Z"}):
        assert admin.post(ROOT, json={"name": "bad", "role": "engineer", "scopes": ["read:all"], **patch}).status_code == 422
    assert row["token"] not in str(app.store.list_audit_events())
    assert app.store.verify_audit_chain(app.settings.tenant_id)


def test_create_bounded_source_in_existing_collection(admin):
    collection = app.store.create_collection("标讯", "采集公告")
    _, bearer = create(admin, scopes=["collectors:write"])
    headers = {**bearer, "Idempotency-Key": "bounded-source-create"}
    body = {"name": "公告", "intent": "ignored", "sourceUrl": "https://example.org/notices",
            "collectionId": collection["id"], "limits": {"initialWindowDays": 14, "maxPages": 1, "maxItems": 5}}

    def submit(**changes):
        return admin.post("/api/v1/collectors", headers=headers, json={**body, **changes})

    for limits in (None, {"maxPages": True}, {"maxItems": 301}, {"maxPages": 0}, {"checkpointMode": "observed"}):
        assert submit(limits=limits).status_code == 422
    assert submit(collectionId=" ").status_code == 422
    assert not app.store.list_collectors()
    response = submit()
    assert response.status_code == 201
    source = response.json()
    assert source["collectionId"] == collection["id"] and source["intent"] == collection["intent"]
    assert source["collectionPolicy"].items() >= body["limits"].items()
    assert not source["schedule"]["enabled"]
    assert submit().json()["id"] == source["id"]
    assert len(app.store.list_collections()) == len(app.store.list_collectors()) == 1


@pytest.mark.parametrize("code,status", [("COLLECTION_NOT_FOUND", 404), ("COLLECTION_ARCHIVED", 409)])
def test_create_source_points_to_unavailable_collection(admin, code, status):
    collection_id = "missing"
    if code == "COLLECTION_ARCHIVED":
        collection = app.store.create_collection("标讯", "采集公告")
        collection_id = collection["id"]
        app.store.change_collection(collection_id, collection["revision"], {"status": "archived"})
    _, bearer = create(admin, scopes=["collectors:write"])
    response = admin.post(
        "/api/v1/collectors", headers={**bearer, "Idempotency-Key": "unavailable-collection"},
        json={"name": "公告", "intent": "采集公告", "sourceUrl": "https://example.org/notices", "collectionId": collection_id},
    )
    assert response.status_code == status
    assert response.json()["code"] == code
    assert response.json()["pointer"] == "/collectionId"
    assert not app.store.list_collectors()


def test_semantic_views_and_projection(admin):
    source, _ = seed_entity_query(app.store)
    _, headers = create(admin, scopes=["data:read", "data:export"])
    params = {"collectorId": source["id"], "entityKey": "key_000", "fields": ["title,buyer", "missing"]}
    for view, ids in [("observations", ["latest", "old_000"]), ("entities", ["latest"]), ("latest_entities", ["latest"]),
                      ("latest_accepted_entities", ["old_000"])]:
        page = admin.get("/api/v1/items", params={**params, "view": view}, headers=headers).json()
        assert [item["id"] for item in page["items"]] == ids
        assert page["viewSemantics"] == ("latest_entities" if view == "entities" else view)
        assert page["pendingQualityCount"] == 1
        assert "lineage" not in page["items"][0] and "content" not in page["items"][0]
        export = admin.get("/api/v1/items/export", params={**params, "view": view, "format": "jsonl"}, headers=headers)
        assert [json.loads(line) for line in export.text.splitlines()] == page["items"]
    accepted = app.store.latest_accepted_items(source["id"], {"key_000"})
    assert accepted[0]["id"] == "old_000"
    assert admin.get("/api/v1/items/old_000?view=latest_entities", headers=headers).status_code == 404
    detail = admin.get("/api/v1/items/old_000?includeLineage=true&includeRaw=true&fields=title", headers=headers).json()
    assert "lineage" in detail and "content" in detail
    assert set(detail["extractedData"]) <= {"title"}


def test_migration_parity():
    root = Path(__file__).parents[1] / "migrations"
    sqlite = (root / "015_agent_tokens.sqlite.sql").read_text()
    assert "idx_agent_tokens_created_by_user_id ON agent_tokens(created_by_user_id)" in sqlite
    assert "idx_agent_tokens_created_at ON agent_tokens(created_at DESC)" in sqlite
    assert sqlite.replace("scopes_json TEXT", "scopes_json JSONB") == (root / "015_agent_tokens.pg.sql").read_text()


def test_cli_dry_run_and_json(capsys):
    assert user_cli.main(["--json", "--token", "ext_fake", "runs", "trigger", "collector_1",
                          "--idempotency-key", "cli-dry-run-0001", "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert len(text.splitlines()) == 1 and "ext_fake" not in text
    assert json.loads(text) == {"method": "POST", "path": "/api/v1/collectors/collector_1/runs", "body": None,
                                "headers": {"Idempotency-Key": "cli-dry-run-0001"}}


async def test_cli_live_actions(admin, monkeypatch):
    transport = httpx.ASGITransport(app=app.app)
    monkeypatch.setenv("EXTRIO_SESSION", admin.cookies[app.settings.auth_cookie_name])
    monkeypatch.delenv("EXTRIO_API_TOKEN", raising=False)

    async def invoke(*args):
        return await user_cli.execute(user_cli.parse(args), transport=transport)

    token = await invoke("tokens", "create", "--name", "cli", "--role", "engineer", "--scopes", "collections:write,data:read,data:export")
    assert (await invoke("tokens", "list"))["items"][0]["id"] == token["id"]
    auth = ["--token", token["token"]]
    collection = await invoke(*auth, "collections", "create", "--name", "News", "--intent", "New")
    assert (await invoke(*auth, "collections", "schema", collection["id"]))["collectionId"] == collection["id"]
    assert (await invoke(*auth, "items", "query", "--view", "entities"))["viewSemantics"] == "latest_entities"
    assert await invoke(*auth, "items", "export", "--format", "jsonl") == b""
    event = app.store.list_audit_events()[0]
    assert event["agentTokenId"] == token["id"] and event["actorType"] == "agent"
    assert (await invoke("tokens", "revoke", token["id"]))["status"] == "revoked"


def test_issuance_never_replays_secret_and_only_session_admin_can_issue(admin):
    from extrio.auth import hash_password

    spec = {"name": "robot", "role": "administrator", "scopes": ["read:all"]}
    headers = {"Idempotency-Key": "agent-token-create-test"}
    issued = admin.post(ROOT, headers=headers, json=spec).json()
    replay = admin.post(ROOT, headers=headers, json=spec)
    assert replay.status_code == 409 and issued["token"] not in replay.text
    assert len(admin.get(ROOT).json()["items"]) == 1
    with app.store.connect() as conn:
        receipt = conn.execute("SELECT response FROM idempotency WHERE key=?", (headers["Idempotency-Key"],)).fetchone()
        assert app.store.dialect.decode_json(receipt["response"]) == {"id": issued["id"]}
    app.store.create_user(username="member", role="engineer", display_name="Member", password_hash=hash_password("member-fixture"))
    assert admin.post("/api/v1/auth/login", json={"username": "member", "password": "member-fixture"}).status_code == 200
    assert admin.get(ROOT).status_code == 403
    assert admin.post(ROOT, json=spec).status_code == 403
    assert admin.post(ROOT + "/" + issued["id"] + "/revoke").status_code == 403


async def test_cli_routes_and_credentials(monkeypatch):
    def request(req):
        assert req.headers["Authorization"] == "Bearer ext_test"
        assert req.url.host == "example.test"
        if req.url.path == "/readyz":
            return httpx.Response(503, json={"ready": False})
        if req.url.path == "/api/v1/runs/run_a":
            return httpx.Response(200, json={"operationId": "op_a"})
        return httpx.Response(200, json={"method": req.method, "path": req.url.path})

    monkeypatch.setenv("EXTRIO_API_TOKEN", "ext_test")
    monkeypatch.setenv("EXTRIO_API_BASE_URL", "https://example.test/api/v1")
    for command, method, path in [
        ("collectors list", "GET", "/collectors"), ("collectors get source", "GET", "/collectors/source"),
        ("collectors create --name A --intent B --source-url https://example.org", "POST", "/collectors"),
        ("runs list", "GET", "/runs"), ("runs trigger source", "POST", "/collectors/source/runs"),
        ("runs cancel run_a", "POST", "/operations/op_a/cancel"), ("runs evidence run_a", "GET", "/runs/run_a/evidence"),
        ("ai-runs list", "GET", "/ai-runs"), ("deliveries list --collector-id source", "GET", "/collectors/source/deliveries"),
        ("collections list", "GET", "/collections"), ("collections get c", "GET", "/collections/c"),
        ("items get i --fields title --include-lineage", "GET", "/items/i"),
    ]:
        assert await user_cli.execute(user_cli.parse(command.split()), transport=httpx.MockTransport(request)) == {
            "method": method, "path": "/api/v1" + path}
    status = await user_cli.execute(user_cli.parse(["status"]), transport=httpx.MockTransport(request))
    assert status["health"]["path"] == "/healthz" and not status["ready"]["ready"]


def test_last_used_is_best_effort_under_write_contention(admin, caplog):
    row, bearer = create(admin)
    with app.store.transaction() as conn:
        conn.execute("UPDATE agent_tokens SET name=name WHERE id=?", (row["id"],))
        assert admin.get("/api/v1/items", headers=bearer).status_code == 200
    assert "last_used_at update failed" in caplog.text and row["token"] not in caplog.text
    assert admin.get(ROOT).json()["items"][0]["lastUsedAt"] is None
    assert admin.get("/api/v1/items", headers=bearer).status_code == 200
    assert admin.get(ROOT).json()["items"][0]["lastUsedAt"]


def test_agent_paths_are_denied_by_default_even_with_admin_cookie(admin):
    _, bearer = create(admin)
    for path in ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc", "/metrics", "/api/v1/collectors"):
        response = admin.get(path, headers=bearer)
        assert response.status_code == 403 and response.json()["code"] == "FORBIDDEN"
        assert response.json()["requestId"] == response.headers["X-Request-ID"]
    # Readiness also checks optional worker dependencies absent from this fixture.
    assert admin.get("/readyz", headers=bearer).status_code == admin.get("/readyz").status_code
    for path in ("/healthz", "/api/v1/items"):
        assert admin.get(path, headers=bearer).status_code == 200
    assert admin.get("/api/v1/items", headers=[*bearer.items(), *bearer.items()]).status_code == 401


def test_issuer_status_matches_authentication_on_disable_demotion_and_restore(admin):
    from extrio.auth import hash_password

    row, bearer = create(admin)
    app.store.create_user(username="manager", role="administrator", display_name="Manager", password_hash=hash_password("manager-fixture"))
    assert admin.post("/api/v1/auth/login", json={"username": "manager", "password": "manager-fixture"}).status_code == 200

    def check(status):
        assert admin.get(ROOT).json()["items"][0]["status"] == status
        assert admin.get("/api/v1/items", headers=bearer).status_code == (200 if status == "active" else 401)

    issuer = row["createdByUserId"]
    for disable, restore in [({"enabled": False}, {"enabled": True}), ({"role": "engineer"}, {"role": "administrator"})]:
        app.store.update_user(issuer, **disable)
        check("issuer_inactive")
        app.store.update_user(issuer, **restore)
        check("active")
    app.store.update_user(issuer, enabled=False)
    assert admin.post(ROOT + "/" + row["id"] + "/revoke").json()["status"] == "revoked"
    check("revoked")
    app.store.update_user(issuer, enabled=True)
    check("revoked")


def test_agent_cancel_distinguishes_missing_from_non_run(admin):
    _, bearer = create(admin, scopes=["runs:cancel"])
    collector = app.store.create_collector("Test", "Collect", "https://example.com", "example.com")
    app.store.save_operation({"kind": "explore", "id": "op_test", "status": "queued"}, collector["id"])
    for operation, status, code in [("missing", 404, "OPERATION_NOT_FOUND"), ("op_test", 403, "FORBIDDEN")]:
        response = admin.post(f"/api/v1/operations/{operation}/cancel", headers={**bearer, "Idempotency-Key": "cancel-test-" + operation})
        assert response.status_code == status and response.json()["code"] == code
    assert app.store.get_operation("op_test")["status"] == "queued"


def test_projection_and_export_validation(admin):
    seed_entity_query(app.store)
    _, bearer = create(admin, scopes=["data:read", "data:export"])
    for path in ("items", "items/export?format=csv", "items/export?format=jsonl"):
        response = admin.get("/api/v1/" + path + ("&" if "?" in path else "?") + "collectorId=missing", headers=bearer)
        assert response.status_code == 404 and response.json()["code"] == "COLLECTOR_NOT_FOUND"
    for path, params in [("items", {"limit": 1}), ("items/export", {"format": "jsonl", "entityKey": "key_000"}), ("items/latest", {})]:
        def project(keys, path=path, params=params):
            return admin.get("/api/v1/" + path, params={**params, "fields": keys}, headers=bearer)

        for fields in ("", "a,,b", "x" * 65, ["a"] * 101, ",".join(["a"] * 101), " " * 6500 + "a"):
            assert project(fields).status_code == 422
        assert project(["x" * 64] * 100).status_code == 200


def test_scoped_current_reads_and_post_rank_filters(admin, monkeypatch):
    from test_api_output import output_item, seed_items

    from extrio.store_dialect import DialectConnection

    store = app.store
    source, _ = seed_entity_query(store)
    extra = store.create_collector("Extra", "Collect", "https://extra.test", "extra.test",
                                   collection_id="collection_extra", collection_name="Extra")
    seed_items(store, extra["id"], "run_extra", [output_item("extra", extra["id"], "run_extra", "2026-09-09 10:00", "key_000")])
    execute = DialectConnection.execute
    reads = []

    def record(sql, params):
        assert "ROW_NUMBER()" not in sql.upper()
        if "entity_current" in sql:
            reads.append((sql, params))

    def trace(conn, sql, params=()):
        record(sql, params)
        return execute(conn, sql, params)

    monkeypatch.setattr(DialectConnection, "execute", trace)
    if store.dialect.name == "postgresql":
        export_cursor = DialectConnection.export_cursor

        def trace_export(conn, sql, params=()):
            record(sql, params)
            return export_cursor(conn, sql, params)

        monkeypatch.setattr(DialectConnection, "export_cursor", trace_export)

    def check_current(column, first_param):
        assert len(reads) == 1
        sql, values = reads.pop()
        assert column + "=?" in sql and values[0] == first_param

    filters = dict(view="latest_accepted_entities", collector_id=source["id"], decision="accepted", compact=True)
    page = store.list_items_cursor(**filters, page_number=1000, limit=50)
    assert page["total"] == 205 and page["pendingQualityCount"] == 1
    assert page["pagination"]["page"] == 5 and len(page["items"]) == 5 and page["nextCursor"] is None
    check_current("collector_id", source["id"])
    filters.update(entity_key="key_000", run_id="run_old", q="Hospital")
    page = store.list_items_cursor(**filters)
    assert page["pendingQualityCount"] == 0 and [row["id"] for row in page["items"]] == ["old_000"]
    check_current("collector_id", source["id"])
    assert list(store.iter_items_export(**filters)) == page["items"]
    check_current("collector_id", source["id"])
    filters["view"] = "latest_entities"
    page = store.list_items_cursor(**filters)
    assert page["total"] == 0 and not page["items"]
    check_current("collector_id", source["id"])
    summary = store.dataset_summary(source["collectionId"])
    assert (summary["observationCount"], summary["latestAcceptedEntityCount"], summary["pendingQualityCount"]) == (207, 206, 1)
    check_current("collection_id", source["collectionId"])


def test_authorization_matrix_and_openapi_parity():
    import re

    from extrio import authz
    from extrio.auth import ROLES
    from extrio.store import utc_now

    groups = {
        ("administrator",): (
            "profile.manage network.manage ops_alert.manage delivery_target.manage "
            "user.read user.manage token.read token.manage token.revoke settings.manage analytics.manage sink.operate sink.manage"
        ),
        ("administrator", "engineer", "reviewer"): "profile.read",
        ("administrator", "reviewer"): "collection.publish rule.publish proposal.approve proposal.reject",
        ("administrator", "engineer"): (
            "collection.create collection.edit collection.manage collector.create collector.manage network.read ops_alert.read ai.explore "
            "run.trigger run.cancel run.recover webhook.manage proposal.create delivery_target.read sink.bind"
        ),
        ROLES: (
            "identity.read console.read auth.session auth.reauthenticate collection.read collection.detail collector.read run.read "
            "item.read data.export analytics.query delivery.read proposal.read"
        ),
    }
    roles = {action: group for group, names in groups.items() for action in names.split()}
    assert set(roles) == set(authz.POLICIES)
    sensitive = {"delivery_target.manage", "sink.bind", "profile.manage", "sink.manage", "user.manage", "token.manage"}
    for role in ROLES:
        actor = {"role": role, "reauthenticatedAt": utc_now()}
        assert not authz.authorize(actor, "unregistered").allowed
        for action, permitted in roles.items():
            assert authz.authorize(actor, action).allowed == (role in permitted)
            assert authz.authorize({"role": role}, action).allowed == (role in permitted and action not in sensitive)
            agent = {**actor, "agentTokenId": "agent", "scopes": list(authz.SCOPES)}
            authorized = authz.authorize(agent, action).allowed
            assert authorized == (role in permitted and authz.POLICIES[action].agent_scopes is not None)

    def shape(route):
        return re.sub(r"{[^}]+}", "{}", route)

    expected = {shape(method.upper() + " " + path): set(op["x-agent-scopes-any"])
                for path, operations in app.contracts.openapi["paths"].items()
                for method, op in operations.items() if isinstance(op, dict) and "x-agent-scopes-any" in op}
    actual = {shape(route): set(authz.POLICIES[action].agent_scopes) for route, action in authz.ROUTES.items()
              if authz.POLICIES[action].agent_scopes}
    assert actual == expected
    assert {key for key, rule in authz.POLICIES.items() if rule.agent_scopes is None} >= {
        "rule.publish", "sink.manage", "token.manage", "user.manage", "proposal.approve", "proposal.reject",
    }
    for action, scope in (("data.export", "data:export"), ("analytics.query", "analytics:query"), ("ai.explore", "ai:explore")):
        assert not authz.authorize({"role": "administrator", "agentTokenId": "a", "scopes": authz.SCOPES - {scope}}, action).allowed


def governed(admin, **changes):
    body = {"name": "Integration", "role": "engineer", "scopes": ["data:read"], **changes}
    response = admin.post(ROOT, json=body)
    assert response.status_code == 201, response.status_code
    value = response.json()
    return value, {"Authorization": "Bearer " + value["token"]}


def test_step_up_bound_to_session_and_rate_limited(admin, monkeypatch, tmp_path):
    from datetime import UTC, datetime, timedelta

    token, bearer = governed(admin)
    path = ROOT + "/" + token["id"] + "/rotate"
    source = app.store.create_collector("One", "Collect", "https://example.com", "example.com")
    sinks = f"/api/v1/collectors/{source['id']}/sinks"
    monkeypatch.setenv("EXTRIO_EXPORT_ROOT", str(tmp_path))
    headers = {"Idempotency-Key": "step-up-test-sink-create"}
    body = {"type": "parquet_directory_sink", "url": "safe"}
    sink = admin.post(sinks, json=body, headers=headers).json()
    stale = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    with app.store.transaction() as db:
        db.execute("UPDATE auth_sessions SET reauthenticated_at=?", (stale,))
    for method, url, data in [
        ("POST", ROOT, {"name": "test", "role": "viewer", "scopes": ["data:read"]}),
        ("POST", path, {}), ("POST", "/api/v1/users", {}), ("PATCH", "/api/v1/users/a", {}),
        ("POST", sinks, body), ("PUT", sinks + "/" + sink["id"], {"enabled": True}),
    ]:
        reply = admin.request(method, url, json=data, headers=headers)
        assert reply.status_code == 403 and reply.json()["code"] == "STEP_UP_REQUIRED"
    confirm = "/api/v1/auth/reauthenticate"
    assert admin.post(confirm, json={"password": "fixture-admin"}, headers=bearer).status_code == 403
    assert admin.post(confirm, json={"password": "wrong"}).status_code == 401
    assert admin.post(path).status_code == 403
    assert admin.post(confirm, json={"password": "fixture-admin"}).status_code == 204
    assert admin.post(path).status_code == 201
    monkeypatch.setattr(app.settings, "auth_login_limit", "1/minute")
    assert admin.post(confirm, json={"password": "wrong"}).status_code == 429


def test_rotation_expiry_and_service_ownership(admin):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta

    from extrio.auth import hash_password

    now = datetime.now(UTC)
    for invalid in ({"expiresInDays": None}, {"expiresInDays": 91}, {"expiresInDays": 0}, {"expiresInDays": True},
                    {"expiresAt": (now + timedelta(days=91)).isoformat()}, {"allowedCollectionIds": [""]}):
        assert admin.post(ROOT, json={"name": "Test", "role": "viewer", "scopes": ["data:read"], **invalid}).status_code == 422
    personal, user_headers = governed(admin)
    assert timedelta(days=30) <= datetime.fromisoformat(personal["expiresAt"]) - now < timedelta(days=30, minutes=1)
    with app.store.transaction() as db:
        db.execute("UPDATE agent_tokens SET expires_at=NULL WHERE id=?", (personal["id"],))
    assert admin.get("/api/v1/items", headers=user_headers).status_code == 200
    old, headers = governed(admin, ownerType="service", allowedCollectionIds=["scope"], expiresInDays=90)
    url = ROOT + "/" + old["id"] + "/rotate"
    assert admin.post(url, json={"graceHours": 73}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(admin.post, [url, url]), key=lambda response: response.status_code)
    assert [result.status_code for result in results] == [201, 409]
    assert results[0].headers["Cache-Control"] == "no-store"
    new = results[0].json()
    assert all(old[key] == new[key] for key in ("ownerType", "role", "scopes", "allowedCollectionIds"))
    listed = admin.get(ROOT)
    assert new["token"] not in listed.text + str(app.store.list_audit_events())
    original = next(row for row in listed.json()["items"] if row["id"] == old["id"])
    assert original["replacedByTokenId"] == new["id"]
    assert timedelta(hours=24) <= datetime.fromisoformat(original["graceUntil"]) - now < timedelta(hours=24, minutes=1)
    app.store.create_user(username="manager", role="administrator", display_name="Manager", password_hash=hash_password("manager-fixture"))
    app.store.update_user(old["createdByUserId"], enabled=False)
    assert admin.get("/api/v1/items", headers=user_headers).status_code == 401
    new_headers = {"Authorization": "Bearer " + new["token"]}
    assert admin.get("/api/v1/items", headers=headers).status_code == 200
    with app.store.transaction() as db:
        db.execute("UPDATE agent_tokens SET grace_until=? WHERE id=?", (now.isoformat(), old["id"]))
    assert admin.get("/api/v1/items", headers=headers).status_code == 401
    assert admin.get("/api/v1/items", headers=new_headers).status_code == 200
    assert admin.post("/api/v1/auth/login", json={"username": "manager", "password": "manager-fixture"}).status_code == 200
    assert admin.post(ROOT + "/" + new["id"] + "/revoke").status_code == 200
    assert admin.get("/api/v1/items", headers=new_headers).status_code == 401


def test_resource_boundaries_including_moved_sources(admin, tmp_path):
    import io

    import duckdb
    import pyarrow.parquet as pq
    from test_api_output import output_item, seed_items
    from test_collector_reassignment import move, target

    from extrio import authz

    store = app.store
    base = "/api/v1/"
    source = store.create_collector("Source", "Collect", "https://one.example.com", "one.example.com")
    dest = target(admin)
    sid, original = source["id"], source["collectionId"]
    _, a = governed(admin, scopes=sorted(authz.SCOPES), allowedCollectionIds=[original])
    _, b = governed(admin, scopes=sorted(authz.SCOPES), allowedCollectionIds=[dest["id"]])
    seed_items(store, sid, "historic", [output_item("old", sid, "historic", "2026-09-01 10:00", "key")])
    store.save_collector({**source, "latestRunId": "historic"})
    store.save_operation({"id": "op", "kind": "explore", "status": "succeeded", "pollAfterMs": 1000}, sid)
    store.save_ai_run({"id": "ai", "collectorId": sid, "status": "succeeded"}, sid, "op")
    proposal = {"action": "toggle_schedule", "targetType": "collector", "targetId": sid,
                "payload": {"enabled": True}, "rationale": "test", "expectedRevision": 0}
    assert admin.post(base + "proposals", headers=b, json=proposal).status_code == 403
    key = admin.post(base + "proposals", headers=a, json=proposal).json()["id"]
    assert move(admin, source, dest).status_code == 200
    seed_items(store, sid, "current", [output_item("new", sid, "current", "2026-09-02 10:00", "key")])
    for token, item_id in ((a, "old"), (b, "new")):
        detail = admin.get(base + "items/" + item_id + "?includeLineage=true", headers=token).json()
        assert [row["itemId"] for row in detail["observationHistory"]] == [item_id]
        denied = admin.post(base + "items/old/retry", headers={**token, "Idempotency-Key": "retry-moved-source"})
        assert denied.status_code == 403
    sink = store.create_sink(sid, cipher=app.credential_cipher, url="https://example.com/hook")
    deliveries = [store.enqueue_delivery(collector_id=sid, sink_id=sink["id"], item_event_id=event)["id"]
                  for event in ("old", "run:current")]
    for path in ("runs/historic", "runs/historic/evidence", "items/old", "ai-runs/ai", "operations/op",
                 "proposals/" + key, "deliveries/" + deliveries[0], "collections/" + original):
        assert admin.get(base + path, headers=b).status_code == 403, path
    for path in ("runs/current", "items/new", "collectors/" + sid, "deliveries/" + deliveries[1]):
        assert admin.get(base + path, headers=a).status_code == 403, path
    assert admin.post(base + "collectors/" + sid + "/explorations", headers=a).status_code == 403
    assert admin.post(base + "collections", headers=a, json={}).status_code == 403
    assert admin.post(base + "collectors", headers={**a, "Idempotency-Key": "forbidden-create-1"},
                      json={"name": "X", "intent": "Y", "sourceUrl": "https://other.test", "collectionId": dest["id"]}).status_code == 403
    assert admin.post(base + "analytics/query", headers=b, json={"collectionId": original, "sql": "select 1"}).status_code == 403
    assert admin.get(base + "items/export?format=csv&collectionId=" + original, headers=b).status_code == 403
    for path, ids in (("collections", [dest["id"]]), ("collectors", [sid]), ("runs", ["current"]), ("ai-runs", []),
                      ("proposals", []), ("items", ["new"]), ("collectors/" + sid + "/deliveries", deliveries[1:])):
        for suffix in ("", "?page=1&compact=false&view=latest_entities" if path == "items" else "?page=1"):
            data = admin.get(base + path + suffix, headers=b).json()
            assert [row["id"] for row in data["items"]] == ids, path
            assert data.get("total", len(ids)) == len(ids)
    assert admin.get(base + "collectors/" + sid, headers=b).json()["latestRunId"] is None
    assert admin.get(base + "collections/" + dest["id"], headers=b).json()["sources"][0]["latestRunId"] is None
    assert store.list_deliveries_for_collector(sid, limit=1, allowed_ids=[original])[0]["id"] == deliveries[0]
    assert admin.get(base + "items/old", headers=a).status_code == 200
    assert admin.get(base + "proposals/" + key, headers=a).status_code == 200
    assert admin.get(base + "ai-runs?page=1", headers=a).json()["total"] == 1
    for fmt in ("csv", "jsonl", "parquet", "duckdb"):
        response = admin.get(base + "items/export?format=" + fmt, headers=a)
        assert response.status_code == 200
        if fmt == "jsonl":
            assert [json.loads(line)["id"] for line in response.text.splitlines()] == ["old"]
        elif fmt == "csv":
            assert "2026-09-01 10:00" in response.text and "2026-09-02 10:00" not in response.text
        elif fmt == "parquet":
            assert pq.read_table(io.BytesIO(response.content))["_item_id"].to_pylist() == ["old"]
        else:
            path = tmp_path / "slice.duckdb"
            path.write_bytes(response.content)
            with duckdb.connect(str(path), read_only=True) as db:
                assert db.execute("SELECT _item_id FROM observations").fetchall() == [("old",)]
