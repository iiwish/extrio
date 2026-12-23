import asyncio
import json
import logging
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_access_profiles import ROOT as PROFILES
from test_access_profiles import SHAPE, make_source
from test_access_profiles import cipher as cipher
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_collection_versions import client as client
from test_collector_lifecycle import validate_schema
from test_network_controls import add, create_pool
from test_source_network import public_dns as public_dns
from test_users import PASSWORDS, login_client, make_user
from test_users import user_store as user_store

from extrio import access_profiles, alert_queue, app, operational_reads, ops_alerts, proxy_pools
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.delivery import sign_body
from extrio.source_network import SourceNetwork
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE, utc_now
from extrio.worker import Worker

ROOT = "/api/v1/ops-alerts"
EVENTS = ["auth_expired", "consecutive_failures", "proxy_pool_tripped", "schedule_overdue"]
CHANNEL = dict(name="Test", url="https://example.org/private-hook?key=secret-query", events=EVENTS, secret="ops-canary")


def test_alert_lifecycle(admin, cipher, public_dns, tmp_path):
    result = admin.post(ROOT, json=CHANNEL)
    assert result.status_code == 201, result.text
    view = result.json()
    validate_schema("OpsAlertChannel", view)
    assert view["hasSecret"] and view["enabled"] and view["cooldownMinutes"] == 30
    assert view["urlOrigin"] == "https://example.org"
    assert admin.get(ROOT).json() == {"items": [view]}
    url = ROOT + "/" + view["id"]
    with app.store.connect() as conn:
        encrypted = ops_alerts.load(conn, view["id"])["secret_encrypted"]
    assert CHANNEL["secret"] not in encrypted and cipher.decrypt(encrypted) == CHANNEL["secret"]
    cipher.rotate()
    validate_stored_credentials(app.store, cipher)
    assert cipher.decrypt(encrypted) == CHANNEL["secret"]
    with pytest.raises(ValueError, match="keyring"):
        validate_stored_credentials(app.store, CredentialCipher(tmp_path / "wrong-key"))
    for body in ({}, {"events": []}, {"events": ["test"]}, {"events": EVENTS[:1] * 2}, {"secret": " "},
                 {"cooldownMinutes": 0}, {"enabled": 1}, {"unexpected": 1}):
        assert admin.patch(url, json=body).status_code == 422
    changed = admin.patch(url, json={"name": "Second", "enabled": False, "cooldownMinutes": 5}).json()
    assert not changed["enabled"] and changed["hasSecret"] and changed["cooldownMinutes"] == 5
    assert not admin.patch(url, json={"secret": None}).json()["hasSecret"]
    assert admin.patch(url, json={"secret": "replacement"}).json()["hasSecret"]
    for secret in (CHANNEL["secret"], encrypted, "secret-query", "private-hook", "replacement"):
        assert secret not in str([view, changed, admin.get(ROOT).json(), app.store.list_audit_events()])
    assert admin.delete(url).status_code == 204
    assert admin.get(ROOT).json() == {"items": []}
    assert admin.delete(url).status_code == admin.post(url + "/test").status_code == 404


def test_invalid_channel_creation_skips_dns(admin, monkeypatch):
    def unexpected_dns(*args, **kwargs):
        pytest.fail("invalid channel must not trigger DNS")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_dns)
    assert admin.post(ROOT, json=CHANNEL | {"events": []}).status_code == 422


def test_public_only_and_dns_recheck(admin, cipher, public_dns, monkeypatch):
    for url in ("http://127.0.0.1", "https://10.0.0.1/", "http://169.254.169.254", "https://[::1]",
                "http://[ff02::1]", "https://[100::1]", "https://u:p@example.org", "ftp://example.org", "https://[::ffff:127.0.0.1]"):
        assert admin.post(ROOT, json=CHANNEL | {"url": url}).status_code == 422
    channel = admin.post(ROOT, json=CHANNEL).json()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", (ip, 443)) for ip in ("1.1.1.1", "127.0.0.1")])
    result = admin.post(f"{ROOT}/{channel['id']}/test").json()
    assert result == {"ok": False, "error": "TARGET_REJECTED", "statusCode": None}
    assert admin.get(ROOT).json()["items"][0]["lastError"] == result["error"]


def test_test_delivery_loopback_wire_signing_and_log_suppression(admin, cipher, monkeypatch, caplog):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append((self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(302 if len(requests) == 1 else 204, "sensitive-reason")
            self.send_header("X-Echo", "sensitive-header")
            self.send_header("Location", "/redirect?token=redirect-secret")
            self.end_headers()

    caplog.set_level(logging.DEBUG)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            original = SourceNetwork.target

            async def local(self, url):
                self.allow_localhost = True
                return await original(self, url)

            monkeypatch.setattr(SourceNetwork, "target", local)
            channel = admin.post(ROOT, json=CHANNEL | {"url": f"http://127.0.0.1:{server.server_port}/private-hook?key=canary"}).json()
            url = f"{ROOT}/{channel['id']}"
            result = admin.post(url + "/test").json()
            validate_schema("OpsAlertTestResult", result)
            assert result == {"ok": False, "statusCode": 302, "error": "HTTP_302"} and len(requests) == 1
            headers, body = requests[0]
            assert headers["X-Extrio-Signature"] == sign_body(body, CHANNEL["secret"])
            assert set(json.loads(body)) == {"resourceId", "occurredAt", "eventType"} and json.loads(body)["eventType"] == "test"
            admin.patch(url, json={"secret": None})
            assert admin.post(url + "/test").json() == {"ok": True, "statusCode": 204, "error": None}
            assert not requests[-1][0].get("X-Extrio-Signature")
            row = admin.get(ROOT).json()["items"][0]
            assert row["lastSentAt"] and not row["lastError"]
            signature = headers["X-Extrio-Signature"]
            for secret in ("sensitive-reason", "sensitive-header", "redirect-secret", "private-hook", "canary", signature):
                assert secret not in str([caplog.text, row, result, body, app.store.list_audit_events()])
        finally:
            server.shutdown()


@pytest.mark.parametrize("role", ["engineer", "reviewer", "viewer"])
def test_ops_roles(user_store, role):
    make_user(user_store, role, role)
    actor = login_client(role, PASSWORDS[role])
    assert actor.get(ROOT).status_code == (200 if role == "engineer" else 403)
    for method, path in (("POST", ROOT), ("PATCH", ROOT + "/x"), ("DELETE", ROOT + "/x"), ("POST", ROOT + "/x/test"),
                         ("POST", PROFILES + "/x/verify")):
        assert actor.request(method, path, json={}).status_code == 403


def test_requeue_never_sent_slot_preserves_pending_time(admin, cipher, public_dns):
    store = app.store
    channel = admin.post(ROOT, json=CHANNEL).json()["id"]
    with store.transaction() as conn:
        # A prior worker discarded this incident while the channel was inactive.
        conn.execute("INSERT INTO ops_alert_dedup(channel_id,event_type,dedup_key) VALUES (?,'auth_expired','old')", (channel,))
        alert_queue.enqueue(store, conn, "auth_expired", "old")
        first = conn.execute("SELECT pending_at FROM ops_alert_dedup").fetchone()["pending_at"]
        assert first
        alert_queue.enqueue(store, conn, "auth_expired", "old")
    row, = alert_queue.claim(store)
    assert row["pending_at"] == first and row["dedup_key"] == "old"
    assert not alert_queue.claim(store)


@pytest.mark.parametrize("patch", [{"enabled": False}, {"events": ["schedule_overdue"]}])
def test_claim_discards_inactive_first_attempt_and_keeps_cooldown(admin, cipher, public_dns, patch):
    store = app.store
    channel = admin.post(ROOT, json=CHANNEL).json()["id"]
    url = f"{ROOT}/{channel}"
    assert admin.patch(url, json=patch).status_code == 200
    stamp = utc_now()
    with store.transaction() as conn:
        # Reproduce a writer that read subscriptions before PATCH and committed afterwards.
        for key, last in (("first", None), ("sent", stamp)):
            conn.execute("""INSERT INTO ops_alert_dedup(channel_id,event_type,dedup_key,pending_at,last_sent_at)
                            VALUES (?,'auth_expired',?,?,?)""", (channel, key, stamp, last))
    assert not alert_queue.claim(store)
    with store.connect() as conn:
        row, = conn.execute("SELECT * FROM ops_alert_dedup").fetchall()
        assert row["dedup_key"] == "sent" and row["pending_at"] is None and row["last_sent_at"] == stamp
    assert admin.patch(url, json={"enabled": True, "events": EVENTS}).status_code == 200
    with store.transaction() as conn:
        for key in ("first", "sent"):
            alert_queue.enqueue(store, conn, "auth_expired", key)
    assert [row["dedup_key"] for row in alert_queue.claim(store)] == ["first"]


def test_unscheduled_expiry_alerts_once_per_transition_or_new_pause(admin, cipher, public_dns, monkeypatch):
    store = app.store
    assert admin.post(ROOT, json=CHANNEL).status_code == 201
    profile = admin.post(PROFILES, json=SHAPE | {"secret": "source-canary"}).json()
    source = make_source(admin, "https://example.org/private", profile)
    assert not store.ensure_schedule(source["id"])["schedule"]["enabled"]
    alerts = []
    enqueue = alert_queue.enqueue

    def track(store, conn, event, key):
        alerts.append((event, key))
        enqueue(store, conn, event, key)

    monkeypatch.setattr(alert_queue, "enqueue", track)

    def expire(generation):
        with store.transaction() as conn:
            access_profiles.expire(store, conn, access_profiles.AuthExpired(profile["id"], generation), source["id"])

    rotated = admin.post(f"{PROFILES}/{profile['id']}/rotate-secret", json={"secret": "next-canary"}).json()
    expire(profile["generation"])
    assert not alerts and admin.get(f"{PROFILES}/{profile['id']}").json()["secretState"] == "configured"
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(expire, [rotated["generation"]] * 2))
    expected = ("auth_expired", profile["id"])
    assert alerts == [expected]
    row, = alert_queue.claim(store)
    assert (row["event_type"], row["dedup_key"]) == expected
    assert admin.get(f"{PROFILES}/{profile['id']}").json()["secretState"] == "expired"
    with store.transaction() as conn:
        conn.execute("UPDATE ops_alert_dedup SET last_sent_at='2001-01-01T00:00:00Z'")
    expire(rotated["generation"])
    assert not alert_queue.claim(store) and alerts == [expected]
    store.save_schedule(source["id"], DEFAULT_COLLECTOR_SCHEDULE | {"enabled": True})
    expire(rotated["generation"])
    assert store.ensure_schedule(source["id"])["schedule"]["pauseReason"] == "auth_expired"
    assert [row["dedup_key"] for row in alert_queue.claim(store)] == [profile["id"]]


def test_concurrent_last_endpoints_trip_one_pool_alert(admin, cipher, public_dns):
    store = app.store
    assert admin.post(ROOT, json=CHANNEL).status_code == 201
    pool = create_pool(admin)
    keys = [add(admin, pool, port=port) for port in (8080, 8081)]
    with store.connect() as conn:
        nodes = [proxy_pools.lookup(conn, "proxy_endpoints", key) for key in keys]

    def fail(node):
        return proxy_pools.record_health(store, node, "PROXY_CONNECT_FAILED")["state"]

    for node in nodes:
        for _ in range(2):
            assert fail(node) == "degraded"
    assert not alert_queue.claim(store)
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(fail, nodes)) == ["tripped", "tripped"]
    row, = alert_queue.claim(store)
    assert (row["event_type"], row["dedup_key"]) == ("proxy_pool_tripped", pool)


def test_all_events_and_transactional_cooldown(admin, cipher, public_dns):
    store = app.store
    identity = admin.post(ROOT, json=CHANNEL).json()["id"]
    admin.post(ROOT, json=CHANNEL | {"enabled": False})
    admin.post(ROOT, json=CHANNEL | {"events": ["auth_expired"]})
    _, token = create(admin, "administrator", ["read:all"])
    assert admin.get(ROOT, headers=token).status_code == admin.post(ROOT, headers=token, json=CHANNEL).status_code == 403
    profile = admin.post(PROFILES, json=SHAPE | {"secret": "source-canary"}).json()
    source = make_source(admin, "https://example.org/private", profile)
    enabled = DEFAULT_COLLECTOR_SCHEDULE | {"enabled": True}
    store.save_schedule(source["id"], enabled)
    with store.transaction() as conn:
        access_profiles.expire(store, conn, access_profiles.AuthExpired(profile["id"], profile["generation"]), source["id"])
    failed, overdue, early = [store.create_collector(name, "intent", "https://example.org/" + name, "example.org")["id"]
                              for name in ("failed", "overdue", "early")]
    for key in (failed, overdue, early):
        store.save_schedule(key, enabled)
    worker = Worker()
    worker.store = store
    for index in range(3):
        store.save_run({"id": f"failed_{index}", "collectorId": failed, "status": "failed", "summary": "source-canary"})
        assert worker.maybe_pause_schedule_after_failures(failed) == (index == 2)
    pool = create_pool(admin)
    keys = [add(admin, pool, port=port) for port in (8080, 8081)]
    add(admin, pool, port=8082, enabled=False)
    for key in keys:
        with store.connect() as conn:
            node = proxy_pools.lookup(conn, "proxy_endpoints", key)
            assert not conn.execute("SELECT * FROM ops_alert_dedup WHERE event_type='proxy_pool_tripped'").fetchall()
        for _ in range(3):
            proxy_pools.record_health(store, node, "PROXY_CONNECT_FAILED")
    with store.transaction() as conn:
        for key, minutes in ((overdue, 11), (early, 9)):
            stamp = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
            conn.execute("UPDATE collector_schedules SET next_run_at=? WHERE collector_id=?", (stamp, key))
    alert_queue.scan_overdue(store)
    alert_queue.scan_overdue(store)
    with ThreadPoolExecutor(max_workers=2) as executor:
        sent = sum(executor.map(lambda _: alert_queue.claim(store, 10), range(2)), [])
    assert len(sent) == 5
    expected = dict(zip(EVENTS, (profile["id"], failed, pool, overdue), strict=True))
    assert {r["event_type"]: r["dedup_key"] for r in sent if r["channel_id"] == identity} == expected
    assert not alert_queue.claim(store)
    with store.transaction() as conn:
        for event, key in expected.items():
            alert_queue.enqueue(store, conn, event, key)
    assert not alert_queue.claim(store)
    with store.transaction() as conn:
        conn.execute("UPDATE ops_alert_dedup SET last_sent_at='2001-01-01T00:00:00Z'")
    alert_queue.scan_overdue(store)
    assert [row["dedup_key"] for row in alert_queue.claim(store)] == [overdue]
    assert admin.delete(ROOT + "/" + identity).status_code == 204
    with store.connect() as conn:
        assert not conn.execute("SELECT * FROM ops_alert_dedup WHERE channel_id=?", (identity,)).fetchall()


async def test_alert_worker_loop_isolated_from_collection(admin, cipher, public_dns, monkeypatch):
    admin.post(ROOT, json=CHANNEL)
    with app.store.transaction() as conn:
        alert_queue.enqueue(app.store, conn, "auth_expired", "access_1")
    worker = Worker()
    worker.store, worker.cipher = app.store, cipher
    started = asyncio.Event()

    async def send(row, _cipher):
        started.set()
        await worker.stop_event.wait()
        return 202

    monkeypatch.setattr(ops_alerts, "_post", send)
    task = asyncio.create_task(worker._alert_loop())
    try:
        await asyncio.wait_for(started.wait(), 3)
        await asyncio.to_thread(app.store.create_collector, "live", "intent", "https://example.org/live", "example.org")
    finally:
        worker.stop_event.set()
        await asyncio.wait_for(task, 3)
    assert admin.get(ROOT).json()["items"][0]["lastSentAt"]


def test_diagnostics_route_scope_and_frozen_run_owner(admin, cipher):
    from test_agent_tokens import governed

    store = app.store
    source = store.create_collector("Visible", "intent", "https://example.org/list", "example.org")
    store.save_run(dict(id="former", status="failed", collectorId=source["id"]))
    destination = store.create_collection("Target", "new")
    source.update(collectionId=destination["id"], collectionName="Target", hasReassignmentHistory=True)
    store.save_collector(source, management_write=True)
    store.save_run(dict(id="new", status="succeeded", collectorId=source["id"], newItems=3, acceptedCount=5))
    store.save_schedule(source["id"], DEFAULT_COLLECTOR_SCHEDULE | {"enabled": True})
    store.save_schedule(source["id"], DEFAULT_COLLECTOR_SCHEDULE, pause_reason="auth_expired")
    pool = create_pool(admin)
    node = add(admin, pool)
    create_pool(admin)
    with store.transaction() as conn:
        conn.execute("UPDATE collectors SET egress_policy_json=? WHERE id=?",
                     (store.dialect.json_param({"mode": "endpoint", "endpointId": node}), source["id"]))
    _, token = governed(admin, scopes=["read:all"], allowedCollectionIds=[destination["id"]])
    fresh = admin.get("/api/v1/data-freshness", headers=token).json()
    validate_schema("DataFreshness", fresh)
    row, = fresh["items"]
    assert row["newItems24h"] == 3 and row["acceptedCount24h"] == 5 and row["tripped"]
    health = admin.get("/api/v1/operational-diagnostics", headers=token).json()
    validate_schema("OperationalDiagnostics", health)
    assert health["abnormalSourceCount"] == health["trippedSourceCount"] == 1
    assert health["failureClusters"] == []
    assert health["proxyPoolHealth"] == dict(healthy=1, degraded=0, tripped=0, disabled=0, empty=0)
    assert admin.get("/api/v1/operational-diagnostics").json()["proxyPoolHealth"]["empty"] == 1
    # The projections also enforce the intersection independently of HTTP authorization.
    other = store.create_collection("Other", "other")["id"]
    assert not operational_reads.freshness(store, [other], destination["id"], 1, 50)["items"]
    restricted = operational_reads.diagnostics(store, [other], destination["id"], 24)
    assert not restricted["abnormalSourceCount"] and not any(restricted["proxyPoolHealth"].values())


def test_alert_queue_failure_preserves_pause_and_rollback(admin, public_dns, monkeypatch):
    from extrio.store_dialect import DialectConnection

    store = app.store
    admin.post(ROOT, json=CHANNEL)
    source = store.create_collector("One", "intent", "https://example.org/one", "example.org")
    store.save_schedule(source["id"], DEFAULT_COLLECTOR_SCHEDULE | {"enabled": True})
    for i in range(3):
        store.save_run(dict(id=f"bad{i}", collectorId=source["id"], status="failed"))
    with pytest.raises(RuntimeError), store.transaction() as conn:
        alert_queue.enqueue(store, conn, "consecutive_failures", source["id"])
        raise RuntimeError("cancel")
    assert not alert_queue.claim(store)
    execute = DialectConnection.execute

    def fail_enqueue(conn, sql, params=()):
        if sql.startswith("INSERT INTO ops_alert_dedup"):
            return execute(conn, "SELECT * FROM nonexistent_alert_queue")
        return execute(conn, sql, params)

    monkeypatch.setattr(DialectConnection, "execute", fail_enqueue)
    worker = Worker()
    worker.store = store
    assert worker.maybe_pause_schedule_after_failures(source["id"])
    assert store.ensure_schedule(source["id"])["schedule"]["pauseReason"] == "consecutive_failures"
    assert not alert_queue.claim(store)


def test_timeout_and_worker_payload_boundary(admin, cipher, public_dns, monkeypatch):
    import httpx

    channel = admin.post(ROOT, json=CHANNEL).json()
    original = httpx.AsyncClient.__init__
    sent = []

    def handler(request):
        assert request.url.host == "93.184.216.34" and request.headers["Host"] == "example.org"
        assert request.extensions["sni_hostname"] == "example.org"
        sent.append(json.loads(request.content))
        raise httpx.ReadTimeout("diagnostic-canary", request=request)

    def client_init(self, **kwargs):
        assert kwargs["timeout"] == 10 and not kwargs["trust_env"] and not kwargs["follow_redirects"]
        original(self, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", client_init)
    with app.store.transaction() as conn:
        alert_queue.enqueue(app.store, conn, "proxy_pool_tripped", "pool_1")
    row, = alert_queue.claim(app.store)
    result = asyncio.run(ops_alerts.deliver(app.store, cipher, row))
    assert sent == [dict(eventType="proxy_pool_tripped", resourceId="pool_1", occurredAt=row["pending_at"])]
    assert result == dict(ok=False, statusCode=None, error="TIMEOUT")
    assert admin.get(ROOT).json()["items"] == [channel | {"lastError": "TIMEOUT"}]
    with app.store.transaction() as conn:
        alert_queue.enqueue(app.store, conn, "proxy_pool_tripped", "pool_1")
    assert not alert_queue.claim(app.store)
