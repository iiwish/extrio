import json
import os
import ssl
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from urllib.parse import unquote, urlsplit

import psycopg
import pymysql
import pytest
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_api_output import output_item, seed_items
from test_collection_versions import client as client
from test_full_backup import setup_instance
from test_phase3 import dispatch, post

from extrio import app, delivery_targets, storage_sinks
from extrio.analytics import COLUMNS
from extrio.auth import hash_password
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.delivery import WebhookDispatcher
from extrio.maintenance import rotate_credentials

ROOT = "/api/v1/delivery-targets"
SECRET = "fixture-private-数据库"
MYSQL = dict(name="Warehouse", kind="mysql", host="db.test", username="writer", databaseName="reports", password=SECRET)
KEYS = ("_collection_id", "_collector_id", "_entity_key")


@pytest.fixture(autouse=True)
def destinations(monkeypatch, tmp_path):
    monkeypatch.setenv("EXTRIO_MYSQL_SINK_HOSTS", "DB.TEST:3306,db2.test:3306, db.test:3310")
    monkeypatch.setenv("EXTRIO_POSTGRES_SINK_HOSTS", "db.test:5432,db.test:3306")
    monkeypatch.setattr(app, "credential_cipher", CredentialCipher(tmp_path / "target.key"))


@pytest.fixture
def mysql(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(storage_sinks.pymysql, "connect", connect)
    db = connect.return_value.__enter__.return_value
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [("PRIMARY", key, None) for key in KEYS]
    return connect, db, cursor


def register(admin, **fields):
    response = admin.post(ROOT, json=MYSQL | fields)
    assert response.status_code == 201, response.text
    assert SECRET not in response.text and "password" not in response.json()
    return response.json()


def source_and_path():
    source = app.store.create_collector("Notices", "Collect", "https://one.example.com/list", "one.example.com")
    return source, f"/api/v1/collectors/{source['id']}/sinks"


def test_encryption_crud_and_password_binding(admin, tmp_path, caplog):
    target = register(admin)
    url = ROOT + "/" + target["id"]
    assert target["hasPassword"] and target["port"] == 3306 and target["schemaName"] == ""
    assert target["lastTestOk"] is target["lastTestedAt"] is target["lastTestError"] is None
    assert admin.get(ROOT).json() == {"items": [target]}
    token = delivery_targets.load(app.store, target["id"])["password_encrypted"]
    cipher = app.credential_cipher
    assert SECRET not in token and cipher.decrypt(token) == SECRET
    cipher.rotate()
    validate_stored_credentials(app.store, cipher)
    wrong = CredentialCipher(tmp_path / "wrong.key")
    wrong.encrypt("unrelated")
    with pytest.raises(ValueError, match="keyring"):
        validate_stored_credentials(app.store, wrong)
    for change in ({"host": "db2.test"}, {"port": 3310}, {"databaseName": "other"}, {"username": "other"}, {"kind": "postgres"}):
        rejected = admin.patch(url, json=change)
        assert rejected.status_code == 422 and rejected.json()["pointer"] == "/password"
    assert admin.patch(url, json={"name": "Edited"}).json()["hasPassword"]
    assert delivery_targets.load(app.store, target["id"])["password_encrypted"] == token
    assert admin.patch(url, json={"host": "db2.test", "password": None}).json()["hasPassword"] is False
    assert delivery_targets.load(app.store, target["id"])["password_encrypted"] is None
    assert not admin.post(url + "/test").json()["ok"]
    updated = admin.patch(url, json={"host": "db.test", "kind": "postgres", "port": 5432, "password": SECRET})
    assert updated.json()["schemaName"] == "public" and updated.json()["hasPassword"]
    assert updated.json()["lastTestedAt"] is None
    assert not admin.patch(url, json={"username": "new", "password": ""}).json()["hasPassword"]
    assert admin.delete(url).status_code == 204
    assert admin.get(ROOT).json() == {"items": []}
    assert admin.patch(url, json={"name": "none"}).status_code == 404
    assert admin.delete(url).status_code == admin.post(url + "/test").status_code == 404
    events = app.store.list_audit_events()
    assert {event["action"] for event in events} >= {f"delivery_target.{s}" for s in ("created", "updated", "tested", "deleted")}
    assert app.store.verify_audit_chain(app.settings.tenant_id)
    public = caplog.text + str(events) + str(target) + updated.text
    assert SECRET not in public and token not in public


@pytest.mark.parametrize("kind", ["mysql", "postgres"])
def test_ssl_mode_change_requires_explicit_password(admin, kind):
    target = register(admin, kind=kind)
    url = ROOT + "/" + target["id"]
    token = delivery_targets.load(app.store, target["id"])["password_encrypted"]
    assert admin.patch(url, json={"sslMode": "require"}).status_code == 200
    for mode in ("disable", "prefer"):
        rejected = admin.patch(url, json={"sslMode": mode})
        assert rejected.status_code == 422 and rejected.json()["pointer"] == "/password"
    row = delivery_targets.load(app.store, target["id"])
    assert row["ssl_mode"] == "require" and row["password_encrypted"] == token
    cleared = admin.patch(url, json={"sslMode": "disable", "password": None})
    assert cleared.status_code == 200 and not cleared.json()["hasPassword"]
    assert delivery_targets.load(app.store, target["id"])["password_encrypted"] is None
    assert admin.patch(url, json={"sslMode": "require"}).status_code == 422
    restored = admin.patch(url, json={"sslMode": "require", "password": "replacement"})
    assert restored.status_code == 200 and restored.json()["hasPassword"]
    assert app.credential_cipher.decrypt(delivery_targets.load(app.store, target["id"])["password_encrypted"]) == "replacement"


def test_roles_step_up_and_engineer_binding(admin):
    target = register(admin)
    _, path = source_and_path()
    url = ROOT + "/" + target["id"]
    _, bearer = create(admin, role="administrator", scopes=["read:all"])
    changes = [("POST", ROOT), ("PATCH", url), ("DELETE", url), ("POST", url + "/test")]
    for method, route in [("GET", ROOT), *changes]:
        assert admin.request(method, route, headers=bearer).status_code == 403
    with app.store.transaction() as db:
        db.execute("UPDATE auth_sessions SET reauthenticated_at=?", ((datetime.now(UTC) - timedelta(minutes=16)).isoformat(),))
    assert admin.get(ROOT).status_code == 200
    for method, route in changes:
        response = admin.request(method, route, json=MYSQL)
        assert response.status_code == 403 and response.json()["code"] == "STEP_UP_REQUIRED"
    assert admin.post("/api/v1/auth/reauthenticate", json={"password": "fixture-admin"}).status_code == 204
    assert admin.patch(url, json={"name": "allowed"}).status_code == 200
    for role in ("viewer", "reviewer", "engineer"):
        app.store.create_user(username=role, role=role, display_name=role, password_hash=hash_password("fixture-password"))
        assert admin.post("/api/v1/auth/login", json={"username": role, "password": "fixture-password"}).status_code == 200
        assert admin.get(ROOT).status_code == (200 if role == "engineer" else 403)
        for method, route in changes:
            assert admin.request(method, route, json=MYSQL).status_code == 403
        result = post(admin, path, type="mysql_sink", deliveryTargetId=target["id"], tableName="Notices")
        assert result.status_code == (201 if role == "engineer" else 403)
    assert post(admin, path, type="mysql_sink", url="Notices", secret="mysql://writer:x@db.test/reports").status_code == 403


def test_target_and_sink_validation_reference_count(admin, mysql):
    for patch in (
        {"kind": "other"},
        {"host": "127.0.0.1"},
        {"port": 3307},
        {"port": True},
        {"host": "db.test:3306"},
        {"host": "db.test/other"},
        {"host": "169.254.169.254"},
        {"sslMode": "false"},
        {"schemaName": "public"},
        {"username": "mysql://user:password@host"},
        {"databaseName": "x?host=other"},
        {"password": 123},
    ):
        assert admin.post(ROOT, json=MYSQL | patch).status_code == 422
    _, path = source_and_path()
    target = register(admin)
    url = ROOT + "/" + target["id"]
    body = dict(type="mysql_sink", deliveryTargetId=target["id"], tableName="Notices_1")
    for name in ("a.b", "a`", "x;DROP TABLE a", "x\n", "a" * 64, "9abc", " 标讯 ", None):
        assert post(admin, path, **(body | {"tableName": name})).status_code == 422
    for change in (
        {"schemaName": "public"},
        {"type": "postgres_sink"},
        {"secret": "other"},
        {"url": "other"},
        {"deliveryTargetId": "missing"},
        {"deliveryTargetId": None},
        {"type": "webhook"},
    ):
        assert post(admin, path, **(body | change)).status_code == 422
    sinks = [post(admin, path, **body, enabled=enabled).json() for enabled in (True, False)]
    for sink in sinks:
        assert sink["credentialConfigured"] and body.items() <= sink.items()
        assert "secret" not in app.store.get_sink(sink["id"], cipher=app.credential_cipher)
    assert SECRET not in admin.get(path).text
    conflict = admin.delete(url)
    assert conflict.status_code == 409 and conflict.json()["details"]["referenceCount"] == 2
    one = path + "/" + sinks[0]["id"]
    updated = admin.put(one, json={"tableName": "_Other"}, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert updated.json()["version"] == 2 and updated.json()["tableName"] == "_Other"
    assert admin.patch(url, json={"enabled": False}).status_code == 200
    assert post(admin, path, **body).status_code == 422
    assert not admin.post(url + "/test").json()["ok"]
    for sink in sinks:
        assert admin.delete(path + "/" + sink["id"], headers={"Idempotency-Key": uuid.uuid4().hex}).status_code == 204
    assert admin.delete(url).status_code == 204
    mysql[0].assert_not_called()


@pytest.mark.parametrize("mode", ["require", "prefer", "disable"])
def test_mysql_driver_tls_modes(mysql, mode):
    config = storage_sinks.mysql_config(f"mysql://writer:fixture@db.test/reports?sslmode={mode}")
    storage_sinks.mysql(None, config, None)
    # Check the context PyMySQL actually uses, without opening a network socket.
    conn = pymysql.Connection(**mysql[0].call_args.kwargs, defer_connect=True)
    assert conn.ssl is (mode != "disable")
    assert conn._ssl_required is (mode == "require")
    if mode == "require":
        assert conn.ctx.check_hostname is True
        assert conn.ctx.verify_mode == ssl.CERT_REQUIRED


def test_mysql_probe_redaction_allowlist_and_race(admin, mysql, monkeypatch, caplog):
    connect, _, cursor = mysql
    target = register(admin)
    url = ROOT + "/" + target["id"]
    result = admin.post(url + "/test").json()
    assert result["ok"] and result["latencyMs"] >= 0 and result["error"] is None
    cursor.execute.assert_called_once_with("SELECT 1")
    options = connect.call_args.kwargs
    assert options["connect_timeout"] == options["read_timeout"] == options["write_timeout"] == 5
    assert options["password"] == SECRET.encode() and options["ssl"].check_hostname and not options["local_infile"]
    record = admin.get(ROOT).json()["items"][0]
    assert record["lastTestOk"] and record["lastTestedAt"] == result["testedAt"]
    connect.side_effect = RuntimeError(f"mysql://writer:{SECRET}@db.test/reports")
    failed = admin.post(url + "/test")
    assert failed.status_code == 200 and not failed.json()["ok"]
    stored = admin.get(ROOT).json()["items"][0]
    assert stored["lastTestError"] == failed.json()["error"] and not stored["lastTestOk"]
    public = failed.text + str(stored) + caplog.text + str(app.store.list_audit_events())
    assert SECRET not in public and "mysql://" not in public
    monkeypatch.setenv("EXTRIO_MYSQL_SINK_HOSTS", "db.test:3333")
    assert not admin.post(url + "/test").json()["ok"]
    assert connect.call_count == 2

    def replace(*args):
        with app.store.transaction() as db:
            db.execute("UPDATE delivery_targets SET updated_at='changed',last_test_ok=NULL")

    monkeypatch.setattr(storage_sinks, "database_export", replace)
    assert admin.post(url + "/test").status_code == 409
    assert admin.get(ROOT).json()["items"][0]["lastTestOk"] is None


def test_mysql_bound_run_upserts_and_runtime_guards(admin, mysql, monkeypatch, caplog):
    connect, db, cursor = mysql
    target = register(admin)
    url = ROOT + "/" + target["id"]
    source, path = source_and_path()
    sink = post(admin, path, type="mysql_sink", deliveryTargetId=target["id"], tableName="Tender_Records").json()
    title = "采购 '); DROP TABLE rejected; --"
    accepted = output_item("item_1", source["id"], "run_old", "2026-09-01 10:00", "key", extracted={"title": title})
    rejected = output_item("item_2", source["id"], "run_old", "2026-09-02 10:00", "key", decision="rejected")
    seed_items(app.store, source["id"], "run_old", [accepted, rejected])
    assert admin.patch(url, json={"password": "rotated", "sslMode": "disable"}).status_code == 200
    dispatch(source, repeat=True)
    assert db.commit.call_count == 2 and connect.call_args.kwargs["password"] == b"rotated" and connect.call_args.kwargs["ssl_disabled"]
    assert "CREATE TABLE IF NOT EXISTS `Tender_Records`" in cursor.execute.call_args_list[0].args[0]
    sql, rows = cursor.executemany.call_args.args
    assert cursor.executemany.call_args_list[0] == cursor.executemany.call_args_list[1]
    assert "INSERT INTO `Tender_Records`" in sql and "ON DUPLICATE KEY UPDATE" in sql and "VALUES(_observed_at)" in sql
    assert sql.count("%s") == len(COLUMNS) and title not in sql and len(rows) == 1
    data = dict(zip(COLUMNS, rows[0], strict=True))
    assert data["_decision"] == "accepted" and data["_item_id"] == "item_1" and data["_entity_key"] == "key"
    assert data["_collector_id"] == source["id"] and data["_collection_id"] == source["collectionId"]
    assert json.loads(data["extracted_json"]) == {"title": title}
    cursor.fetchall.return_value = [("PRIMARY", "_item_id", None)]
    with pytest.raises(ValueError, match="keys"):
        storage_sinks.deliver(app.store, sink, "run:run_old", cipher=app.credential_cipher)
    assert db.commit.call_count == 2
    connect.reset_mock()
    monkeypatch.setenv("EXTRIO_MYSQL_SINK_HOSTS", "")
    with pytest.raises(ValueError):
        storage_sinks.deliver(app.store, sink, "test_", test=True, cipher=app.credential_cipher)
    monkeypatch.setenv("EXTRIO_MYSQL_SINK_HOSTS", "db.test:3306")
    for patch in ({"enabled": False}, {"kind": "postgres", "password": SECRET, "enabled": True}):
        assert admin.patch(url, json=patch).status_code == 200
        with pytest.raises(ValueError):
            storage_sinks.deliver(app.store, sink, "test_", test=True, cipher=app.credential_cipher)
    connect.assert_not_called()
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("disabled", "delivery target disabled"),
        ("blocked", "delivery target host or port not allowed"),
        ("cleared", "delivery target password missing"),
        ("keys", "incompatible database table keys"),
    ],
)
def test_permanent_target_failure_dead_letters_once(admin, mysql, monkeypatch, caplog, failure, expected):
    connect, db, cursor = mysql
    target = register(admin)
    source, path = source_and_path()
    sink = post(admin, path, type="mysql_sink", deliveryTargetId=target["id"], tableName="Notices").json()
    if failure == "keys":
        item = output_item("item_1", source["id"], "run_old", "2026-09-01 10:00", "key")
        seed_items(app.store, source["id"], "run_old", [item])
        app.store.enqueue_delivery(collector_id=source["id"], sink_id=sink["id"], item_event_id="run:run_old")
        cursor.fetchall.return_value = [("PRIMARY", "_item_id", None)]
    else:
        assert post(admin, path + "/" + sink["id"] + "/test").status_code == 202
        if failure == "blocked":
            monkeypatch.setenv("EXTRIO_MYSQL_SINK_HOSTS", "")
        else:
            patch = {"enabled": False} if failure == "disabled" else {"password": None}
            assert admin.patch(ROOT + "/" + target["id"], json=patch).status_code == 200

    (event,) = app.store.claim_due_deliveries(1)
    assert WebhookDispatcher(app.store, app.credential_cipher).process(event) == "dead_lettered"
    view = app.store.get_delivery(event["id"])
    assert view["status"] == "dead_lettered" and view["nextAttemptAt"] is None and view["lastError"] == expected
    (attempt,) = app.store.list_delivery_attempts(event["id"])
    assert attempt["attemptNo"] == 1 and attempt["error"] == expected
    assert app.store.claim_due_deliveries(1, now=datetime.now(UTC) + timedelta(days=1)) == []
    assert "Delivery dispatch crashed" not in caplog.text and SECRET not in caplog.text
    assert connect.call_count == (1 if failure == "keys" else 0)
    db.commit.assert_not_called()


def test_inline_mysql_credential_and_dispatch_errors(admin, mysql, caplog):
    connect, _, _ = mysql
    source, path = source_and_path()
    dsn = "mysql://writer:fixture-private@db.test/reports?sslmode=require"
    for invalid in (dsn + "&host=other", dsn.replace("db.test", "blocked.test"), dsn.replace("db.test", "db.test:3307")):
        assert post(admin, path, type="mysql_sink", url="records", secret=invalid).status_code == 422
    sink = post(admin, path, type="mysql_sink", url="records", secret=dsn).json()
    connect.side_effect = RuntimeError(dsn)
    with pytest.raises(storage_sinks.DatabaseUnavailable) as failure:
        storage_sinks.mysql("records", storage_sinks.mysql_config(dsn), None)
    assert "fixture-private" not in str(failure.value)
    assert post(admin, path + "/" + sink["id"] + "/test").status_code == 202
    (event,) = app.store.claim_due_deliveries(1)
    dispatcher = WebhookDispatcher(app.store, app.credential_cipher)
    before = datetime.now(UTC)
    assert dispatcher.process(event) == "retry_scheduled"
    view = app.store.get_delivery(event["id"])
    assert view["status"] == "failed" and view["lastError"] == "database connection or query failed"
    assert datetime.fromisoformat(view["nextAttemptAt"]) >= before + timedelta(seconds=60)
    assert "Delivery dispatch crashed" not in caplog.text
    response = admin.get(f"/api/v1/collectors/{source['id']}/deliveries")
    assert "fixture-private" not in caplog.text + response.text + str(sink) + admin.get(path).text
    connect.side_effect = None
    (retry,) = app.store.claim_due_deliveries(1, now=datetime.now(UTC) + timedelta(minutes=2))
    assert retry["id"] == event["id"] and dispatcher.process(retry) == "delivered"


@pytest.mark.skipif(not os.getenv("EXTRIO_TEST_DATABASE_URL"), reason="requires disposable PostgreSQL")
def test_postgres_bound_named_table_and_probe(admin, monkeypatch):
    base = os.environ["EXTRIO_TEST_DATABASE_URL"]
    remote = urlsplit(base)
    port = remote.port or 5432
    monkeypatch.setenv("EXTRIO_POSTGRES_SINK_HOSTS", f"{remote.hostname}:{port}")
    schema = "j1_" + uuid.uuid4().hex[:12]
    target = register(
        admin,
        kind="postgres",
        host=remote.hostname,
        port=port,
        username=unquote(remote.username),
        databaseName=remote.path[1:],
        password=unquote(remote.password or "fixture"),
        sslMode="disable",
        schemaName=schema,
    )
    assert admin.post(ROOT + "/" + target["id"] + "/test").json()["ok"]
    source, path = source_and_path()
    assert post(admin, path, type="postgres_sink", deliveryTargetId=target["id"], tableName="Notices").status_code == 201
    for day in (1, 2, 3):
        rid = f"run_{day}"
        item = output_item(
            f"item_{day}", source["id"], rid, f"2026-09-0{day} 10:00", "key", decision="rejected" if day == 3 else "accepted"
        )
        seed_items(app.store, source["id"], rid, [item])
    with psycopg.connect(base, autocommit=True) as conn:
        try:
            dispatch(source, "run_2", repeat=True)
            dispatch(source, "run_1")
            dispatch(source, "run_3")
            rows = conn.execute(f'SELECT _item_id,_run_id,_decision FROM "{schema}"."Notices"').fetchall()
            assert rows == [("item_2", "run_2", "accepted")]
        finally:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def test_offline_rotation_reencrypts_delivery_target(tmp_path, monkeypatch):
    settings, store, _ = setup_instance(tmp_path / "instance", monkeypatch)
    cipher = CredentialCipher(settings.credential_encryption_key_path)
    actor = {"tenantId": settings.tenant_id, "actorId": "administrator", "requestId": "fixture"}
    with store.command() as db:
        target = delivery_targets.save(db, cipher, actor, MYSQL)
    old = delivery_targets.load(store, target["id"])["password_encrypted"]
    assert rotate_credentials(settings, store, offline=True)["reencryptedCredentials"] == 2
    token = delivery_targets.load(store, target["id"])["password_encrypted"]
    assert token != old and cipher.decrypt(token) == cipher.decrypt(old) == SECRET


def test_switch_inline_to_target_without_copying_credentials(admin):
    _, path = source_and_path()
    target = register(admin, kind="postgres")
    assert target["port"] == 5432 and target["schemaName"] == "public"
    sink = post(admin, path, type="postgres_sink", url="public.old_", secret="postgresql://user:fixture@db.test/reports").json()
    url = path + "/" + sink["id"]
    binding = {"deliveryTargetId": target["id"], "tableName": "Notices", "schemaName": "Business"}
    for patch in ({"schemaName": "a.b"}, {"secret": "other"}, {"url": "public.other_"}):
        assert admin.put(url, headers={"Idempotency-Key": uuid.uuid4().hex}, json=binding | patch).status_code == 422
    response = admin.put(url, headers={"Idempotency-Key": uuid.uuid4().hex}, json=binding)
    assert response.status_code == 200 and binding.items() <= response.json().items()
    assert response.json()["url"] == "Business.Notices"
    with app.store.connect() as db:
        assert db.execute("SELECT secret_encrypted FROM sinks WHERE id=?", (sink["id"],)).fetchone()["secret_encrypted"] is None
    updated = admin.put(url, headers={"Idempotency-Key": uuid.uuid4().hex}, json={"enabled": False})
    assert not updated.json()["enabled"] and binding.items() <= updated.json().items()
