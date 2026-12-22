import hashlib
import hmac
import io
import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import duckdb
import httpx
import psycopg
import pyarrow.parquet as pq
import pytest
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_api_output import output_item, seed_items
from test_collection_versions import client as client
from test_item_query import seed_entity_query

from extrio import analytics, app, archive, snapshots, storage_sinks, user_cli
from extrio.auth import hash_password
from extrio.delivery import WebhookDispatcher
from extrio.worker import Worker


def test_snapshot_formats(admin, tmp_path, monkeypatch):
    source, _ = seed_entity_query(app.store)
    cid = source["collectionId"]
    _, headers = create(admin, scopes=["data:export"])
    route = "/api/v1/items/export"
    for fmt in ("duckdb", "parquet", "jsonl", "csv"):
        result = admin.get(route, params={"format": fmt, "collectionId": cid}, headers=headers)
        assert result.status_code == 200 and fmt in result.headers["content-disposition"]
        if fmt == "duckdb":
            file = tmp_path / "standalone.duckdb"
            file.write_bytes(result.content)
            with duckdb.connect(str(file), read_only=True) as db:
                assert db.execute("SELECT collectionId,rowCount,pendingQualityCount FROM _extrio_manifest").fetchone() == (cid, 207, 1)
                assert db.execute("SELECT COUNT(*) FROM latest_accepted_entities").fetchone() == (206,)
                assert db.execute("SELECT COUNT(*) FROM latest_entities").fetchone() == (206,)
                assert db.execute("SELECT DISTINCT _collection_id FROM observations").fetchall() == [(cid,)]
                assert db.sql("SELECT * FROM observations").columns == analytics.COLUMNS
        if fmt == "parquet":
            assert pq.read_table(io.BytesIO(result.content)).num_rows == 207
    result = admin.get(route, params={"format": "parquet", "view": "latest_entities", "decision": "accepted", "fields": "title"})
    assert pq.read_table(io.BytesIO(result.content)).num_rows == 205
    monkeypatch.setattr(app, "EXPORT_ITEMS_CAP", 1)
    assert admin.get(route, params={"format": "duckdb"}).json()["code"] == "EXPORT_TOO_LARGE"


async def test_cli_output(tmp_path):
    output = tmp_path / "items.parquet"
    args = user_cli.parse(["data", "export", "--format", "parquet", "--output", str(output), "--collection", "cid", "--fields", "x"])

    def request(req):
        assert req.url.path == "/api/v1/items/export" and req.url.params["collectionId"] == "cid" and req.url.params["fields"] == "x"
        return httpx.Response(200, content=b"PAR1")

    await user_cli.execute(args, transport=httpx.MockTransport(request))
    assert output.read_bytes() == b"PAR1"
    with pytest.raises(user_cli.ClientError):
        await user_cli.execute(args, transport=httpx.MockTransport(lambda req: httpx.Response(400, json={"code": "EXPORT_TOO_LARGE"})))
    assert output.read_bytes() == b"PAR1"


def setup():
    source, _ = seed_entity_query(app.store)
    return source, f"/api/v1/collectors/{source['id']}/sinks"


def post(admin, path, **body):
    return admin.post(path, headers={"Idempotency-Key": uuid.uuid4().hex}, json=body)


def dispatch(source, rid="run_old", *, expected="delivered", repeat=False):
    store = app.store
    worker = Worker.__new__(Worker)
    worker.store = store
    dispatcher = WebhookDispatcher(store, app.credential_cipher)
    assert worker.enqueue_run_deliveries(source["id"], [], run_id=rid) == 1
    (event,) = store.claim_due_deliveries(1)
    assert dispatcher.process(event) == expected
    if repeat:
        if expected == "delivered":
            store.redeliver_delivery(event["id"])
        (retry,) = store.claim_due_deliveries(1, now=datetime.now(UTC) + timedelta(minutes=2))
        assert retry["id"] == event["id"]
        assert dispatcher.process(retry) == "delivered"


@pytest.mark.parametrize("kind", ["parquet_directory_sink", "duckdb_snapshot_sink"])
def test_local_permissions_and_atomic_redelivery(admin, monkeypatch, tmp_path, kind):
    source, path = setup()
    root = tmp_path / "exports"
    root.mkdir()
    monkeypatch.setenv("EXTRIO_EXPORT_ROOT", str(root))
    (root / "escape").symlink_to(tmp_path)
    for url in ("escape/sub", "../file", "nested/../file", "/tmp"):
        assert post(admin, path, type=kind, url=url).status_code == 422
    _, headers = create(admin, role="administrator", scopes=["read:all"])
    assert admin.post(path, json={"type": kind, "url": "safe"}, headers=headers).status_code == 403
    sink = post(admin, path, type=kind, url="safe/data")
    assert sink.status_code == 201
    dispatch(source, repeat=True)
    if kind == "parquet_directory_sink":
        assert pq.read_table(root / "safe/data/run_old.parquet").num_rows == 205
    else:
        with duckdb.connect(str(root / "safe/data" / (sink.json()["id"] + "-" + source["collectionId"] + ".duckdb")), read_only=True) as db:
            assert db.execute("select count(*) from observations").fetchone() == (206,)
    app.store.create_user(username="engineer", display_name="E", role="engineer", password_hash=hash_password("fixture-password"))
    assert admin.post("/api/v1/auth/login", json={"username": "engineer", "password": "fixture-password"}).status_code == 200
    assert post(admin, path, type=kind, url="other").status_code == 403
    assert (
        admin.put(path + "/" + sink.json()["id"], headers={"Idempotency-Key": uuid.uuid4().hex}, json={"url": "other"}).status_code == 403
    )


@pytest.mark.skipif(not os.getenv("EXTRIO_TEST_DATABASE_URL"), reason="needs isolated PostgreSQL")
def test_postgres_sink_upserts(admin, monkeypatch, caplog):
    source, path = setup()
    base = os.environ["EXTRIO_TEST_DATABASE_URL"]
    remote = urlsplit(base)
    monkeypatch.setenv("EXTRIO_POSTGRES_SINK_HOSTS", f"{remote.hostname}:{remote.port or 5432}")
    schema = "sink_" + uuid.uuid4().hex[:12]
    # Disposable trust-only test servers still require an explicit credential in the sink URI.
    uri = base if remote.password else base.replace("@", ":fixture@", 1)
    secret = uri + "?sslmode=disable"
    for url in ["bad;x.prefix", "wh.untrusted.orders", "wh.1"]:
        assert post(admin, path, type="postgres_sink", url=url, secret=secret).status_code == 422
    for forbidden in ("postgresql://user:fixture@blocked.invalid:5432/warehouse", secret + "&service=other"):
        denied = post(admin, path, type="postgres_sink", url=schema + ".wh_", secret=forbidden)
        assert denied.status_code == 422 and forbidden not in denied.text
    result = post(admin, path, type="postgres_sink", url=schema + ".wh_", secret=secret)
    assert result.status_code == 201
    assert secret not in result.text + admin.get(path).text
    with app.store.connect() as conn:
        stored = conn.execute("SELECT secret_encrypted FROM sinks WHERE id=?", (result.json()["id"],)).fetchone()
        assert secret not in stored["secret_encrypted"] and app.credential_cipher.decrypt(stored["secret_encrypted"]) == secret
    update = admin.put(path + "/" + result.json()["id"], headers={"Idempotency-Key": uuid.uuid4().hex}, json={"enabled": True})
    assert update.json()["credentialConfigured"] and secret not in update.text
    with psycopg.connect(base, autocommit=True) as db:
        try:
            dispatch(source, repeat=True)
            dispatch(source, "run_new")
            assert db.execute(f"SELECT COUNT(*) FROM {schema}.wh_observations").fetchone() == (206,)
            assert db.execute(f"SELECT COUNT(*) FROM {schema}.wh_latest_accepted_entities").fetchone() == (205,)
            assert secret not in caplog.text
        finally:
            db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def test_signed_s3_retry(admin, monkeypatch):
    source, path = setup()
    records = []

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self):
            records.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(503 if len(records) == 1 else 200)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        endpoint = f"127.0.0.1:{server.server_port}"
        monkeypatch.setenv("EXTRIO_S3_SINK_HOSTS", endpoint)
        monkeypatch.setenv("EXTRIO_S3_SINK_REGION", "auto")
        try:
            resp = post(admin, path, type="s3_parquet_sink", url=f"http://{endpoint}/bucket/prefix", secret="KEY:fixture")
            assert resp.status_code == 201 and "fixture" not in resp.text
            dispatch(source, expected="retry_scheduled", repeat=True)
        finally:
            server.shutdown()
            thread.join()
    assert len(records) == 2 and records[0][2] == records[1][2]
    for key, headers, body in records:
        assert key == "/bucket/prefix/run_old.parquet"
        digest = hashlib.sha256(body).hexdigest()
        assert headers["x-amz-content-sha256"] == digest
        date = headers["x-amz-date"]
        scope = date[:8] + "/auto/s3/aws4_request"
        names = "host;x-amz-content-sha256;x-amz-date"
        canonical = f"PUT\n{key}\n\nhost:{endpoint}\nx-amz-content-sha256:{digest}\nx-amz-date:{date}\n\n{names}\n{digest}"
        signing = b"AWS4fixture"
        for element in scope.split("/"):
            signing = hmac.new(signing, element.encode(), hashlib.sha256).digest()
        message = f"AWS4-HMAC-SHA256\n{date}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
        signature = hmac.new(signing, message.encode(), hashlib.sha256).hexdigest()
        assert headers["Authorization"] == f"AWS4-HMAC-SHA256 Credential=KEY/{scope}, SignedHeaders={names}, Signature={signature}"


def test_archive_offline(admin, monkeypatch, tmp_path, capsys):
    source, _ = setup()
    cold = tmp_path / "cold"
    store = app.store
    seed_items(store, source["id"], "ancient", [output_item("ancient_item", source["id"], "ancient", "2020-01-01 00:00", "key_000")])
    monkeypatch.setattr(archive, "Store", lambda path: store)
    monkeypatch.setattr(archive, "get_settings", lambda: app.settings.model_copy(update={"artifact_path": tmp_path / "isolated"}))
    args = ["--output", str(cold), "--before", "2030-01-01T00:00:00Z"]
    archive.main(args)
    assert json.loads(capsys.readouterr().out)["rowCount"] == 1 and not cold.exists()
    with monkeypatch.context() as context:
        context.setattr(archive, "checksum", lambda path: uuid.uuid4().hex)
        with pytest.raises(RuntimeError, match="verification"):
            archive.main([*args, "--apply"])
    archive.main([*args, "--apply"])
    result = json.loads(capsys.readouterr().out)
    folder = cold / result["archiveId"]
    assert json.loads((folder / "archive-manifest.json").read_text()) == result
    assert archive.checksum(folder / "items.parquet") == result["sha256"]
    assert pq.read_table(folder / "items.parquet")["item_id"].to_pylist() == ["ancient_item"]
    with store.connect() as conn:
        assert [r["item_id"] for r in conn.execute("SELECT * FROM item_archives")] == ["ancient_item"]
    assert store.get_item("old_000", "latest_accepted_entities") and store.get_item("latest", "latest_entities")
    archive.main([*args, "--dry-run"])
    assert json.loads(capsys.readouterr().out)["rowCount"] == 0


async def test_storage_failure_preserves_run_and_checkpoint(client, monkeypatch, tmp_path):
    from test_job_recovery import make_worker, prepared_run, result_for

    class Runtime:
        async def run(self, source, run, progress):
            return result_for(source, run)

    store, source, op, job = prepared_run(client)
    monkeypatch.setenv("EXTRIO_EXPORT_ROOT", str(tmp_path))
    folder = tmp_path / "safe"
    path = f"/api/v1/collectors/{source['id']}/sinks"
    sink = post(client, path, type="parquet_directory_sink", url="safe").json()
    # A replacement symlink after registration must fail at dispatch too.
    folder.symlink_to(tmp_path.parent)
    await make_worker(store, Runtime()).process(job)
    checkpoint = store.get_checkpoint(source["id"])
    assert checkpoint["lastSuccessfulRunId"] == op["resourceId"]
    dispatcher = WebhookDispatcher(store, app.credential_cipher)
    for attempt in range(5):
        (event,) = store.claim_due_deliveries(1, now=datetime.now(UTC) + timedelta(hours=attempt * 10))
        assert event["sinkId"] == sink["id"]
        assert dispatcher.process(event) == ("dead_lettered" if attempt == 4 else "retry_scheduled")
    assert store.get_operation(op["id"])["status"] == "succeeded"
    assert store.get_checkpoint(source["id"]) == checkpoint
    assert not (tmp_path.parent / (op["resourceId"] + ".parquet")).exists()
    folder.unlink()
    store.redeliver_delivery(event["id"])
    (replay,) = store.claim_due_deliveries(1)
    assert replay["id"] == event["id"] and dispatcher.process(replay) == "delivered"
    assert pq.read_table(folder / (op["resourceId"] + ".parquet")).num_rows == 1


def test_snapshot_limits_and_cleanup(admin, monkeypatch):
    ready = threading.Barrier(3)
    resume = threading.Event()
    paths = []
    streams = []
    original = app.SnapshotDownload.__init__

    def observe(self, stream, *args):
        streams.append(stream)
        original(self, stream, *args)

    def hold(store, path, **kwargs):
        paths.append(path)
        path.write_bytes(b"snapshot")
        ready.wait(timeout=10)
        assert resume.wait(timeout=10)

    monkeypatch.setattr(app.SnapshotDownload, "__init__", observe)
    monkeypatch.setattr(snapshots, "write_snapshot", hold)
    url = "/api/v1/items/export?format="
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(admin.get, url + fmt) for fmt in ("parquet", "duckdb")]
        try:
            ready.wait(timeout=10)
            busy = admin.get(url + "duckdb")
            assert busy.status_code == 429 and busy.json()["code"] == "EXPORT_BUSY" and busy.json()["retryable"]
        finally:
            resume.set()
        assert [req.result().content for req in requests] == [b"snapshot", b"snapshot"]
    assert len(streams) == 2 and all(stream.closed for stream in streams)
    assert all(not path.parent.exists() for path in paths)


async def test_snapshot_disconnect_releases_resources(tmp_path):
    from starlette.requests import ClientDisconnect

    path = tmp_path / "download"
    path.write_bytes(b"chunk")
    for disconnect in ("http.response.start", "http.response.body"):
        slots = threading.BoundedSemaphore(1)
        with ExitStack() as resources:
            assert slots.acquire(blocking=False)
            resources.callback(slots.release)
            stream = resources.enter_context(path.open("rb"))
            response = app.SnapshotDownload(stream, path.name, "application/octet-stream", resources)

        async def send(message, disconnect=disconnect):
            if message["type"] == disconnect:
                raise OSError("disconnected")

        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send)
        assert stream.closed and slots.acquire(blocking=False)


def test_snapshot_staging_and_memory_limits(admin, tmp_path, monkeypatch):
    source, _ = setup()
    connect = duckdb.connect
    calls = []

    def observe(path, *, config):
        calls.append(config)
        return connect(path, config=config)

    monkeypatch.setattr(snapshots.duckdb, "connect", observe)
    output = tmp_path / "portable.duckdb"
    snapshots.write_snapshot(app.store, output, collection_id=source["collectionId"])
    assert calls == [{"threads": 1, "memory_limit": "256MB", "temp_directory": str(tmp_path)}]
    assert not list(tmp_path.rglob("*.stage.parquet"))
    with pytest.raises(snapshots.ExportTooLarge):
        snapshots.write_snapshot(app.store, tmp_path / "failed.duckdb", max_rows=1)
    assert not list(tmp_path.rglob("*.stage.parquet"))


def test_filtered_quality_and_latest_run(admin, tmp_path):
    source, _ = setup()
    active = output_item("in_progress", source["id"], "run_active", "2026-09-04 10:00", "key_in_progress")
    active.update(sourceHost="one.example.com")
    app.store.save_run({"id": "run_active", "collectorId": source["id"], "status": "running"})
    app.store.save_items("run_active", [active])
    # Fix the chronology even on a clock where all fixture runs share a millisecond.
    with app.store.transaction() as conn:
        for index, rid in enumerate(("run_old", "run_new", "run_other", "run_active"), 1):
            conn.execute("UPDATE runs SET created_at=? WHERE id=?", (f"2026-01-0{index}T00:00:00Z", rid))
    for index, (filters, latest, pending) in enumerate(
        [
            ({"sourceHost": "one.example.com"}, "run_new", 1),
            ({"sourceHost": "other.example.com"}, "run_other", 0),
            ({"q": "Changed body"}, "run_new", 1),
            ({"q": "100%_"}, "run_old", 0),
            ({"q": "unmatched"}, None, 0),
            ({"runId": "run_old"}, "run_old", 0),
            ({"runId": "run_new"}, "run_new", 1),
            ({"runId": "run_active"}, None, 0),
            ({"sourceHost": "one.example.com", "decision": "accepted", "view": "latest_entities"}, "run_old", 1),
            ({"runId": "run_new", "sourceHost": "other.example.com"}, None, 0),
        ]
    ):
        params = {"collectionId": source["collectionId"], "format": "duckdb", **filters}
        response = admin.get("/api/v1/items/export", params=params)
        assert response.status_code == 200
        path = tmp_path / f"scope-{index}.duckdb"
        path.write_bytes(response.content)
        with duckdb.connect(str(path), read_only=True) as db:
            assert db.execute("SELECT latestRunId,pendingQualityCount FROM _extrio_manifest").fetchall() == [(latest, pending)], filters
        assert admin.get("/api/v1/items", params=filters).json()["pendingQualityCount"] == pending


def test_pg_sink_requires_own_password(monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    monkeypatch.setenv("EXTRIO_POSTGRES_SINK_HOSTS", "approved.test:5432")
    monkeypatch.setenv("PGPASSWORD", "ambient-fixture")
    monkeypatch.setenv("PGPASSFILE", str(tmp_path / "fixture"))
    connect = MagicMock()
    monkeypatch.setattr(storage_sinks.psycopg, "connect", connect)
    for uri in ("postgresql://user@approved.test/db", "postgresql://user:@approved.test/db"):
        with pytest.raises(ValueError):
            storage_sinks.postgres("schema.prefix", uri, None)
    connect.assert_not_called()
    storage_sinks.postgres("schema.prefix", "postgresql://user:explicit@approved.test/db", None)
    assert connect.call_args.kwargs["password"] == "explicit"
    assert connect.call_args.kwargs["passfile"] == ""


def login_engineer(admin):
    app.store.create_user(username="member", role="engineer", display_name="Member", password_hash=hash_password("member-fixture"))
    assert admin.post("/api/v1/auth/login", json={"username": "member", "password": "member-fixture"}).status_code == 200


def test_storage_access_before_replay_and_disable(admin, monkeypatch, tmp_path):
    source, path = setup()
    monkeypatch.setenv("EXTRIO_EXPORT_ROOT", str(tmp_path))
    keys = {"Idempotency-Key": uuid.uuid4().hex}
    body = {"type": "parquet_directory_sink", "url": "good"}
    sink = admin.post(path, headers=keys, json=body).json()
    target = path + "/" + sink["id"]
    synthetic = admin.post(target + "/test", headers=keys).json()
    event = app.store.enqueue_delivery(collector_id=source["id"], sink_id=sink["id"], item_event_id="run:run_old")
    routes = [f"/api/v1/deliveries/{row['id']}/redeliver" for row in (synthetic, event)]
    for route in routes:
        assert admin.post(route, headers=keys).status_code == 200
    _, token = create(admin, role="administrator", scopes=["read:all"])
    monkeypatch.delenv("EXTRIO_EXPORT_ROOT")
    assert admin.put(target, json={"url": "other", "enabled": False}, headers=keys).status_code == 422
    disabled = admin.put(target, json={"enabled": False}, headers=keys)
    assert disabled.status_code == 200 and not disabled.json()["enabled"]
    assert len(app.store.list_deliveries_for_collector(source["id"])) == 2
    assert admin.put(target, json={"enabled": True}, headers={"Idempotency-Key": uuid.uuid4().hex}).status_code == 422
    webhook = post(admin, path, url="https://example.com/hook").json()
    ping = post(admin, path + "/" + webhook["id"] + "/test").json()
    run_event = app.store.enqueue_delivery(collector_id=source["id"], sink_id=webhook["id"], item_event_id="run:run_old")
    login_engineer(admin)
    for headers in (keys, keys | token, {"Idempotency-Key": uuid.uuid4().hex}):
        assert admin.post(path, headers=headers, json=body).status_code == 403
        assert admin.put(target, headers=headers, json={"enabled": False}).status_code == 403
        assert admin.delete(target, headers=headers).status_code == 403
        assert admin.post(target + "/test", headers=headers).status_code == 403
        for route in [*routes, f"/api/v1/deliveries/{run_event['id']}/redeliver"]:
            assert admin.post(route, headers=headers).status_code == 403
    assert app.store.get_delivery(event["id"])["redeliveryCount"] == 1
    assert admin.post(f"/api/v1/deliveries/{ping['id']}/redeliver", headers=keys).status_code == 200
    assert admin.post("/api/v1/auth/login", json={"username": "admin", "password": "fixture-admin"}).status_code == 200
    assert admin.delete(target, headers=keys).status_code == 204
    assert admin.delete(target, headers=keys).headers["Idempotency-Replayed"] == "true"
    assert admin.post("/api/v1/auth/login", json={"username": "member", "password": "member-fixture"}).status_code == 200
    assert admin.delete(target, headers=keys).status_code == 403
    hook_target = path + "/" + webhook["id"]
    assert admin.delete(hook_target, headers=keys).status_code == 204
    assert admin.delete(hook_target, headers=keys).headers["Idempotency-Replayed"] == "true"


def test_reassigned_snapshot_preserves_both_collections(admin, monkeypatch, tmp_path):
    from test_collector_reassignment import move, target

    source, path = setup()
    monkeypatch.setenv("EXTRIO_EXPORT_ROOT", str(tmp_path))
    sink = post(admin, path, type="duckdb_snapshot_sink", url="exports").json()
    dispatch(source)
    destination = target(admin)
    moved = move(admin, source, destination)
    assert moved.status_code == 200, moved.text
    seed_items(app.store, source["id"], "later", [output_item("later_item", source["id"], "later", "2027-01-02 00:00", "x")])
    dispatch(source, "later")
    old = next(row for row in app.store.list_deliveries_for_collector(source["id"]) if row["itemEventId"] == "run:run_old")
    app.store.redeliver_delivery(old["id"])
    assert WebhookDispatcher(app.store, app.credential_cipher).process(app.store.claim_due_deliveries(1)[0]) == "delivered"
    for cid, n in [(source["collectionId"], 206), (destination["id"], 1)]:
        with duckdb.connect(str(tmp_path / "exports" / f"{sink['id']}-{cid}.duckdb"), read_only=True) as db:
            assert db.execute("SELECT collectionId,rowCount FROM _extrio_manifest").fetchall() == [(cid, n)]


def test_storage_failure_classification(admin, monkeypatch, caplog):
    source, path = setup()
    monkeypatch.setenv("EXTRIO_S3_SINK_HOSTS", "objects.test")
    sink = post(admin, path, type="s3_parquet_sink", url="https://objects.test/bucket", secret="KEY:fixture").json()
    dispatcher = WebhookDispatcher(app.store, app.credential_cipher)
    for rid, code, expected in [
        ("missing", None, "dead_lettered"),
        ("run_old", 403, "dead_lettered"),
        ("run_new", 429, "retry_scheduled"),
        ("run_new", 503, "retry_scheduled"),
        ("run_old", None, "dead_lettered"),
    ]:

        def fail(*args, code=code):
            if code is None:
                raise snapshots.ExportTooLarge
            req = httpx.Request("PUT", "https://objects.test/bucket")
            raise httpx.HTTPStatusError("private-error-body", request=req, response=httpx.Response(code, request=req))

        monkeypatch.setattr(storage_sinks, "upload", fail)
        delivery = app.store.enqueue_delivery(collector_id=source["id"], sink_id=sink["id"], item_event_id="run:" + rid)
        if delivery["status"] != "pending":
            app.store.redeliver_delivery(delivery["id"])
        event = app.store.claim_due_deliveries(1)[0]
        assert dispatcher.process(event) == expected
        updated = app.store.get_delivery(event["id"])
        assert updated["lastStatusCode"] == code
        attempt = app.store.list_delivery_attempts(event["id"])[-1]
        assert attempt["statusCode"] == code and "private-error-body" not in str(attempt) + caplog.text
        if code is None:
            assert attempt["error"] == ("InvalidRun" if rid == "missing" else "ExportTooLarge")


@pytest.mark.parametrize("kind", ["parquet_directory_sink", "duckdb_snapshot_sink"])
def test_concurrent_local_deliveries_build_outside_directory_lock(admin, monkeypatch, tmp_path, kind):
    source, path = setup()
    monkeypatch.setenv("EXTRIO_EXPORT_ROOT", str(tmp_path))
    sink = post(admin, path, type=kind, url="shared").json()
    store = app.store
    dispatcher = WebhookDispatcher(store, app.credential_cipher)
    for rid in ("run_old", "run_new"):
        store.enqueue_delivery(collector_id=source["id"], sink_id=sink["id"], item_event_id=f"run:{rid}")
    first, second = store.claim_due_deliveries(2)
    writing, published = threading.Event(), threading.Event()
    write = storage_sinks.write_snapshot
    builds = []

    def slow_write(*args, **kwargs):
        builds.append(args[1])
        write(*args, **kwargs)
        if not writing.is_set():
            writing.set()
            assert published.wait(5), "another delivery could not publish during a slow build"

    monkeypatch.setattr(storage_sinks, "write_snapshot", slow_write)
    with ThreadPoolExecutor(max_workers=2) as executor:
        active = executor.submit(dispatcher.process, first)
        assert writing.wait(5)
        try:
            assert executor.submit(dispatcher.process, second).result(timeout=5) == "delivered"
        finally:
            published.set()
        assert active.result(timeout=5) == "delivered"
    assert len(builds) == (3 if kind == "duckdb_snapshot_sink" else 2)
    if kind == "duckdb_snapshot_sink":
        with duckdb.connect(str(next((tmp_path / "shared").glob("*.duckdb"))), read_only=True) as db:
            assert db.execute("SELECT COUNT(*) FROM observations").fetchone() == (206,)
    else:
        assert sorted(pq.read_table(p).num_rows for p in (tmp_path / "shared").glob("*.parquet")) == [1, 205]
