import hashlib
import hmac
import io
import json
import os
import threading
import uuid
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

from extrio import analytics, app, archive, user_cli
from extrio.auth import hash_password
from extrio.delivery import WebhookDispatcher
from extrio.worker import Worker


def test_snapshot_formats(admin, tmp_path, monkeypatch):
    source, _ = seed_entity_query(app.store)
    cid = source["collectionId"]
    _, headers = create(admin)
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
        with duckdb.connect(str(root / "safe/data" / (sink.json()["id"] + ".duckdb")), read_only=True) as db:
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
    secret = base + "?sslmode=disable"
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
