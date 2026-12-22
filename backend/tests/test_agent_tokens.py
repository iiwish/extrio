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
    _, headers = create(admin)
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

    token = await invoke("tokens", "create", "--name", "cli", "--role", "engineer", "--scopes", "collections:write,data:read")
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
    _, bearer = create(admin)
    for path in ("items", "items/export?format=csv", "items/export?format=jsonl"):
        response = admin.get("/api/v1/" + path + ("&" if "?" in path else "?") + "collectorId=missing", headers=bearer)
        assert response.status_code == 404 and response.json()["code"] == "COLLECTOR_NOT_FOUND"
    for path, params in [("items", {"limit": 1}), ("items/export", {"format": "jsonl", "entityKey": "key_000"}), ("items/latest", {})]:
        def project(keys, path=path, params=params):
            return admin.get("/api/v1/" + path, params={**params, "fields": keys}, headers=bearer)

        for fields in ("", "a,,b", "x" * 65, ["a"] * 101, ",".join(["a"] * 101), " " * 6500 + "a"):
            assert project(fields).status_code == 422
        assert project(["x" * 64] * 100).status_code == 200


def test_scoped_window_reuse_and_post_rank_filters(admin, monkeypatch):
    from test_api_output import output_item, seed_items

    from extrio.store_dialect import DialectConnection

    store = app.store
    source, _ = seed_entity_query(store)
    extra = store.create_collector("Extra", "Collect", "https://extra.test", "extra.test",
                                   collection_id="collection_extra", collection_name="Extra")
    seed_items(store, extra["id"], "run_extra", [output_item("extra", extra["id"], "run_extra", "2026-09-09 10:00", "key_000")])
    execute = DialectConnection.execute
    windows = []

    def trace(conn, sql, params=()):
        if "ROW_NUMBER()" in sql.upper():
            windows.append((sql, params))
        return execute(conn, sql, params)

    monkeypatch.setattr(DialectConnection, "execute", trace)

    if store.dialect.name == "postgresql":
        # Server-side cursors execute through psycopg directly to avoid buffering the result.
        export_cursor = DialectConnection.export_cursor

        def trace_export(conn, sql, params=()):
            if "ROW_NUMBER()" in sql.upper():
                windows.append((sql, params))
            return export_cursor(conn, sql, params)

        monkeypatch.setattr(DialectConnection, "export_cursor", trace_export)

    def check_window(column, first_param):
        assert len(windows) == 1
        sql, values = windows.pop()
        assert sql.upper().count("ROW_NUMBER()") == 1 and values[0] == first_param
        where = sql.split("WINDOW history")[0].split("WHERE")[-1]
        assert column in where and "=?" in where
        if store.dialect.name == "sqlite" and column == "collectorId":
            with store.connect() as conn:
                plan = execute(conn, "EXPLAIN QUERY PLAN " + sql, values).fetchall()
                assert any("SEARCH i USING INDEX idx_items_entity_latest" in row["detail"] for row in plan)

    filters = dict(view="latest_accepted_entities", collector_id=source["id"], decision="accepted", compact=True)
    page = store.list_items_cursor(**filters, page_number=1000, limit=50)
    assert page["total"] == 205 and page["pendingQualityCount"] == 1
    assert page["pagination"]["page"] == 5 and len(page["items"]) == 5 and page["nextCursor"] is None
    check_window("collectorId", source["id"])
    filters.update(entity_key="key_000", run_id="run_old", q="Hospital")
    page = store.list_items_cursor(**filters)
    assert page["pendingQualityCount"] == 0 and [row["id"] for row in page["items"]] == ["old_000"]
    check_window("collectorId", source["id"])
    assert list(store.iter_items_export(**filters)) == page["items"]
    check_window("collectorId", source["id"])
    filters["view"] = "latest_entities"
    page = store.list_items_cursor(**filters)
    assert page["total"] == 0 and not page["items"]
    check_window("collectorId", source["id"])
    summary = store.dataset_summary(source["collectionId"])
    assert (summary["observationCount"], summary["latestAcceptedEntityCount"], summary["pendingQualityCount"]) == (207, 206, 1)
    check_window("owner.collection_id", source["collectionId"])
