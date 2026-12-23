import asyncio
import base64
import json
import logging
import socket
import ssl
import threading
from time import monotonic
from uuid import uuid4

import httpx
import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from test_access_profiles import SHAPE, make_source
from test_access_profiles import cipher as cipher
from test_agent_tokens import admin as admin
from test_api import ready_review_collector
from test_collection_versions import client as client
from test_collection_versions import command
from test_collector_lifecycle import validate_schema
from test_collector_reassignment import published
from test_source_network import public_dns as public_dns
from test_source_network import tls_connect_error
from test_users import PASSWORDS, login_client, make_user
from test_users import user_store as user_store

from extrio import app, proxy_pools
from extrio import network_controls as controls
from extrio.config import get_settings
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.egress import Egress
from extrio.runtime_health import WorkerHeartbeat
from extrio.source_network import SourceNetwork, SourceNetworkError
from extrio.worker_slots import WorkerSlots, browser_stage

POOLS = "/api/v1/proxy-pools"
NODES = "/api/v1/proxy-endpoints"
SETTINGS = "/api/v1/settings/network"
AUTH = {"username": "proxy-user-canary", "password": "password-canary-123"}
TARGET = "https://93.184.216.34/list"


def create_pool(client, mode="static_pool", **options):
    response = client.post(POOLS, json=dict(name="Pool", mode=mode, **options))
    assert response.status_code == 201, response.text
    validate_schema("ProxyPool", response.json())
    return response.json()["id"]


def add(client, pool, **options):
    data = {"scheme": "http", "host": "1.1.1.1", "port": 8080, "regionTag": "JP", **options}
    response = client.post(f"{POOLS}/{pool}/endpoints", json=data)
    assert response.status_code == 201, response.text
    validate_schema("ProxyEndpoint", response.json())
    return response.json()["id"]


def route(pool, *, override=None, limits=None):
    policy = {"mode": "pool", "poolId": pool}
    with app.store.connect() as conn:
        rows = controls.resolve_route(app.store, conn, policy, False)
    limits = limits or controls.settings_for(app.store)
    return Egress(app.store, app.credential_cipher, {"egressPolicy": policy, "rateLimitOverride": override}, rows, lambda: limits)


def config(source, client, **changes):
    data = {k: source[k] for k in ("sourceUrl", "intent", "name")}
    data["managementRevision"] = source.get("managementRevision", 0)
    return command(client, "PATCH", "/api/v1/collectors/" + source["id"], data | changes, str(uuid4()))


def test_inventory_crud_and_keyring(client, cipher, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    pool = create_pool(client)
    assert client.patch(f"{POOLS}/{pool}", json={"name": "New"}).json()["name"] == "New"
    key = add(client, pool, auth=AUTH)
    url = f"{NODES}/{key}"
    response = client.get(POOLS)
    validate_schema("ProxyPoolList", response.json())
    assert response.json()["items"][0]["endpoints"][0]["hasAuth"]
    with app.store.connect() as conn:
        row = proxy_pools.lookup(conn, "proxy_endpoints", key)
    assert json.loads(cipher.decrypt(row["auth_encrypted"])) == AUTH
    for value in AUTH.values():
        assert value not in response.text + str(row) + str(app.store.list_audit_events()) + caplog.text
    cipher.rotate()
    validate_stored_credentials(app.store, cipher)
    with pytest.raises(ValueError, match="keyring"):
        validate_stored_credentials(app.store, CredentialCipher(tmp_path / "lost.key"))
    assert client.patch(url, json={"host": "8.8.8.8"}).status_code == 422
    assert client.patch(url, json={"enabled": False}).json()["state"] == "disabled"
    assert client.patch(url, json={"enabled": True, "auth": None}).json()["hasAuth"] is False
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    assert client.delete(f"{POOLS}/{pool}").status_code == 204
    assert client.get(POOLS).json() == {"items": []}


async def test_ssrf_on_both_sides_and_dns_recheck(client, monkeypatch):
    pool = create_pool(client)
    key = add(client, pool)
    for host in ("127.0.0.1", "10.0.0.7", "169.254.169.254", "::1", "localhost", "10.1.1.1@public"):
        data = {"scheme": "http", "host": host, "port": 8000}
        assert client.post(f"{POOLS}/{pool}/endpoints", json=data).status_code == 422
        assert client.patch(f"{NODES}/{key}", json=data).status_code == 422
    egress = route(pool)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", ("10.1.1.1", 443))])
    async with SourceNetwork(
        {"127.0.0.1", "10.0.0.1", "example.org", "93.184.216.34"},
        egress=egress,
        allow_localhost=True,
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected traffic")),
    ) as net:
        for url, reason in [
            ("https://127.0.0.1/", "network_address_blocked"),
            ("https://example.org", "network_address_blocked"),
            ("https://10.0.0.1/", "network_address_blocked"),
            ("https://example.net", "host_not_allowed"),
            ("ftp://example.org", "invalid_url"),
            (TARGET, "source_connection_failed"),
        ]:
            with pytest.raises(SourceNetworkError, match=reason):
                await net.fetch(url)


@pytest.mark.parametrize(
    "address", ["64:ff9b::169.254.169.254", "64:ff9b::127.0.0.1", "64:ff9b::10.0.0.1", "::ffff:0:127.0.0.1", "fec0::1"]
)
async def test_reserved_ipv6_rejected_for_proxy_and_target(monkeypatch, address):
    records = [(socket.AF_INET6, 1, 6, "", (ip, 443, 0, 0)) for ip in ("2606:4700:4700::1111", address)]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: records)
    with pytest.raises(controls.NetworkError, match="PROXY_ADDRESS_BLOCKED"):
        proxy_pools.address("proxy.test", 443, "")
    async with SourceNetwork({"source.test", address}) as net:
        for url in ("https://source.test/", f"https://[{address}]/"):
            with pytest.raises(SourceNetworkError, match="network_address_blocked"):
                await net.target(url)


@pytest.mark.parametrize("mode", ["pool", "tunnel"])
def test_candidate_binding_and_ai_dispatch_require_static_endpoint(admin, cipher, mode):
    source = ready_review_collector(app.store)
    path = "/api/v1/collectors/" + source["id"]
    shape = SHAPE | dict(allowedOrigins=["https://example.com"], allowedPathPrefixes=["/list"], modelExposure="redacted_samples")
    profile = admin.post("/api/v1/access-profiles", json=shape | {"secret": "x-key"}).json()
    ref = dict(profileId=profile["id"], version=profile["version"], shapeDigest=profile["shapeDigest"])
    pool = create_pool(admin, "static_pool" if mode == "pool" else "tunnel")
    endpoint = add(admin, pool)
    policy = {"mode": "pool", "poolId": pool} if mode == "pool" else {"mode": "endpoint", "endpointId": endpoint}
    assert config(source, admin, egressPolicy=policy).status_code == 200
    candidate = source["candidate"]
    body = {k: candidate[k] for k in ("listSelector", "detailLinkSelector", "pagination")}
    body["fields"] = [{"key": field["key"], "selector": field["selector"]} for field in candidate["fields"]]
    body["accessProfileRef"] = ref
    refused = command(admin, "PATCH", path + "/candidate-rule", body)
    assert refused.status_code == 422 and refused.json()["code"] == "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT"
    stored = app.store.get_collector(source["id"])
    assert not stored.get("accessProfileRef") and stored["candidate"] == candidate

    # An old candidate may carry a binding even when the collector has none.
    stored["candidate"]["gatherSpec"]["sourceContext"]["accessProfileRef"] = ref
    app.store.save_collector(stored)
    for action in ("explorations", "repairs"):
        refused = command(admin, "POST", f"{path}/{action}")
        assert refused.status_code == 422 and refused.json()["code"] == "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT"
    assert not app.store.list_operations()


def test_ai_dispatch_rejects_unavailable_proxy_without_queueing(client):
    source = ready_review_collector(app.store)
    pool = create_pool(client)
    endpoint = add(client, pool)
    assert config(source, client, egressPolicy={"mode": "endpoint", "endpointId": endpoint}).status_code == 200
    assert client.patch(f"{NODES}/{endpoint}", json={"enabled": False}).status_code == 200
    for action in ("explorations", "repairs"):
        refused = command(client, "POST", f"/api/v1/collectors/{source['id']}/{action}")
        assert refused.status_code == 409 and refused.json()["code"] == "PROXY_UNAVAILABLE"
    assert not app.store.list_operations()
    assert not app.store.get_collector(source["id"])["activeOperationId"]


def test_profile_route_guard_at_save_and_dispatch(admin, cipher):
    source = make_source(
        admin, "https://example.org/private", admin.post("/api/v1/access-profiles", json=SHAPE | {"secret": "x-key"}).json()
    )
    pool = create_pool(admin)
    static = add(admin, pool)
    tunnel = create_pool(admin, "tunnel")
    dynamic = add(admin, tunnel)
    for policy in ({"mode": "pool", "poolId": pool}, {"mode": "pool", "poolId": tunnel}, {"mode": "endpoint", "endpointId": dynamic}):
        assert config(source, admin, egressPolicy=policy).json()["code"] == "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT"
    policy = {"mode": "endpoint", "endpointId": static}
    assert config(source, admin, egressPolicy=policy).json()["egressPolicy"] == policy
    assert admin.patch(f"{POOLS}/{pool}", json={"mode": "tunnel"}).status_code == 409
    assert admin.delete(f"{NODES}/{static}").status_code == 409
    assert admin.delete(f"{POOLS}/{pool}").status_code == 409
    # Simulate a stale binding restored out of band after publication.
    value = published(admin)
    stored = app.store.get_collector(value["id"])
    stored["accessProfileRef"] = source["accessProfileRef"]
    app.store.save_collector(stored)
    with app.store.transaction() as conn:
        conn.execute(
            "UPDATE collectors SET egress_policy_json=? WHERE id=?",
            (app.store.dialect.json_param({"mode": "pool", "poolId": pool}), value["id"]),
        )
    refused = command(admin, "POST", f"/api/v1/collectors/{value['id']}/runs")
    assert refused.status_code == 409 and refused.json()["code"] == "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT"


def test_operational_route_preserves_signed_rule_and_records_summary(client):
    source = published(client)
    pool = create_pool(client)
    key = add(client, pool, auth=AUTH)
    override = {"maxConcurrency": 12, "requestsPerSecond": 8.0}
    for invalid in ({}, {"maxConcurrency": 33}, {"requestsPerSecond": 0}, {"maxConcurrency": True}):
        assert config(source, client, rateLimitOverride=invalid).status_code == 422
    policy = {"mode": "pool", "poolId": pool}
    saved = config(source, client, egressPolicy=policy, rateLimitOverride=override)
    assert saved.status_code == 200, saved.text
    assert saved.json()["candidate"] == source["candidate"]
    path = "/api/v1/collectors/" + source["id"]
    view = client.get(path).json()
    registry = Registry().with_resource("./gather-spec.schema.json", Resource.from_contents(app.contracts.gather_schema))
    Draft202012Validator(
        {"$ref": "#/components/schemas/CollectorDetail", "components": app.contracts.openapi["components"]}, registry=registry
    ).validate(view)
    assert view["egressPolicy"] == policy and view["rateLimitOverride"] == override
    assert "egressPolicy" not in app.store.get_collector(source["id"])
    response = command(client, "POST", path + "/runs")
    assert response.status_code == 202, response.text
    run_id = response.json()["resourceId"]
    with app.store.connect() as conn:
        row = conn.execute("SELECT egress_summary_json FROM runs WHERE id=?", (run_id,)).fetchone()
    expected = {"mode": "pool", "poolId": pool, "endpointId": key, "regionTag": "JP"}
    assert app.store.dialect.decode_json(row["egress_summary_json"]) == app.store.get_run(run_id)["egressSummary"] == expected
    assert app.store.claim_job(60, ("ai", "browser")) is None
    job = app.store.claim_job(60, ("http",))
    assert job["payload"]["slot"] == "http" and all(value not in str(job) for value in AUTH.values())


@pytest.mark.parametrize("role", ["engineer", "reviewer", "viewer"])
def test_network_permissions(user_store, role):
    make_user(user_store, role, role)
    actor = login_client(role, PASSWORDS[role])
    source = user_store.create_collector("source", "intent", "https://example.com/list", "example.com")
    engineer = role == "engineer"
    for path in (POOLS, SETTINGS):
        assert actor.get(path).status_code == (200 if engineer else 403)
    assert actor.post(POOLS, json={}).status_code == actor.put(SETTINGS, json={}).status_code == 403
    assert actor.post(f"{NODES}/unknown/test").status_code == 403
    assert config(source, actor, egressPolicy={"mode": "direct"}).status_code == (200 if engineer else 403)
    assert ("egressPolicy" in actor.get("/api/v1/collectors/" + source["id"]).json()) == engineer


async def test_slots_drain_browser_sharing_and_diagnostics(client):
    data = client.get(SETTINGS).json()
    assert data == dict(httpSlots=8, browserSlots=2, aiSlots=2, defaultHostMaxConcurrency=4, defaultHostMaxRps=4)
    assert client.put(SETTINGS, json=data | {"browserSlots": 9}).status_code == 422
    assert client.put(SETTINGS, json=data | {"httpSlots": 1, "browserSlots": 1}).status_code == 200
    lanes = WorkerSlots(controls.settings_for(app.store))
    http = {"kind": "run", "payload": {}}
    browser = {"kind": "run", "payload": {"slot": "browser"}}
    ai = {"kind": "explore", "payload": {}}
    assert lanes.try_claim(http) and not lanes.try_claim(http)
    assert lanes.try_claim(browser) and lanes.try_claim(ai)
    assert lanes.available() == ("ai",)
    async with lanes.reserved(ai):
        entered = asyncio.Event()

        async def explore():
            async with browser_stage():
                entered.set()

        waiting = asyncio.create_task(explore())
        await asyncio.sleep(0)
        assert not entered.is_set()
        async with lanes.reserved(browser), browser_stage():
            WorkerHeartbeat(app.store, app.app.state.deployment_digest).pulse(lanes.snapshot())
            result = client.get("/api/v1/runtime").json()
            validate_schema("RuntimeDiagnostics", result)
            assert result["slots"] == lanes.snapshot()
            assert result["proxyHealth"] == {"degraded": 0, "tripped": 0}
        await asyncio.wait_for(waiting, 1)
    assert entered.is_set()
    assert client.put(SETTINGS, json=data).status_code == 200
    lanes.resize(controls.settings_for(app.store))
    assert lanes.snapshot()["http"] == {"used": 1, "limit": 8}
    async with lanes.reserved(http):
        pass
    assert all(v["used"] == 0 for v in lanes.snapshot().values())


async def test_joint_gates_and_per_run_concurrency(client):
    pool = create_pool(client, defaultRpsPerEgress=8, maxConcurrencyPerEgress=1)
    add(client, pool)
    add(client, pool, port=8081)
    limits = controls.settings_for(app.store).model_copy(update={"defaultHostMaxRps": 16.0, "defaultHostMaxConcurrency": 2})
    a, b = [route(pool, override={"maxConcurrency": 12}, limits=limits) for _ in range(2)]
    b.current = b.nodes[1]
    active = peak = 0
    starts = []

    async def respond(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        starts.append((monotonic(), request.url.path))
        await asyncio.sleep(0.09)
        active -= 1
        return httpx.Response(200)

    def network(egress):
        return SourceNetwork({"93.184.216.34"}, transport=httpx.MockTransport(respond), egress=egress)

    async with network(a) as first, network(b) as second:
        assert first.max_concurrency == 12
        await asyncio.gather(*(net.fetch(TARGET + suffix) for _ in range(3) for net, suffix in ((first, "a"), (second, "b"))))
    assert peak == 2
    for path, gap in ((None, 0.05), ("/lista", 0.11), ("/listb", 0.11)):
        times = [t for t, p in starts if not path or path == p]
        assert len(times) == (3 if path else 6)
        assert all(y - x >= gap for x, y in zip(times, times[1:], strict=False))


async def test_short_429_cools_only_one_proxy_but_slows_both_gates(client):
    pool = create_pool(client, defaultRpsPerEgress=8)
    add(client, pool)
    add(client, pool, port=8081)
    a, b = route(pool), route(pool)
    b.current = next(node for node in b.nodes if node["id"] != a.current["id"])
    host = "93.184.216.34"

    def network(egress, status):
        transport = httpx.MockTransport(lambda _: httpx.Response(status, headers={"Retry-After": "15"} if status == 429 else {}))
        return SourceNetwork({host}, egress=egress, transport=transport)

    async with network(a, 429) as first, network(b, 200) as second:
        with pytest.raises(SourceNetworkError, match="source_rate_limited"):
            await first.fetch(TARGET)
        outer = first.host_gates[host]
        inner = first.egress_gates[host, a.current["id"]]
        assert outer.adaptive_interval and inner.adaptive_interval
        assert (await second.fetch(TARGET)).status == 200
        assert second.host_gates[host] is outer and not outer.cooldown
        assert inner.cooldown and not second.egress_gates[host, b.current["id"]].cooldown
        with pytest.raises(SourceNetworkError, match="source_rate_limited"):
            await first.fetch(TARGET)
        assert first.requests_used == second.requests_used == 1


@pytest.mark.parametrize("status", [403, 429, 500, 200])
async def test_site_denials_and_failures_never_trip_or_rotate(client, status):
    pool = create_pool(client)
    add(client, pool)
    add(client, pool, port=8081)
    egress = route(pool)

    def respond(_):
        return httpx.Response(status, headers={"Retry-After": "20"}, text="<title>Captcha</title>" if status == 200 else "site error")

    async with SourceNetwork({"93.184.216.34"}, egress=egress, transport=httpx.MockTransport(respond)) as net:
        if status in (429, 200):
            with pytest.raises(SourceNetworkError, match="source_rate_limited"):
                await net.fetch(TARGET)
        else:
            assert (await net.fetch(TARGET)).status == status
        assert net.requests_used == 1
        if status != 500:
            assert next(iter(net.egress_gates.values())).cooldown and not net.host_gates["93.184.216.34"].cooldown
    assert all(n["state"] == "healthy" and n["consecutiveTransportErrors"] == 0 for n in client.get(POOLS).json()["items"][0]["endpoints"])


async def test_transport_trip_fallback_and_probe(client, monkeypatch, caplog):
    pool = create_pool(client, defaultRpsPerEgress=32)
    add(client, pool, auth=AUTH)
    add(client, pool, port=8081, auth=AUTH)
    attempts = 0

    def respond(_):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ProxyError(AUTH["password"])
        if attempts == 3:
            raise httpx.ConnectTimeout(AUTH["password"])
        return httpx.Response(407 if attempts == 5 else 200)

    for _ in range(3):
        egress = route(pool)
        first, second = egress.nodes
        async with SourceNetwork({"93.184.216.34"}, egress=egress, transport=httpx.MockTransport(respond)) as net:
            assert (await net.fetch(TARGET)).status == 200
            assert net.requests_used == 2
            assert egress.summary()["endpointId"] == second["id"]
    assert AUTH["password"] not in caplog.text
    assert first["state"] == "tripped" and first["id"] not in proxy_pools.due_probes(app.store)
    assert client.get("/api/v1/runtime").json()["proxyHealth"]["tripped"] == 1
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: socket.socket())
    result = client.post(f"{NODES}/{first['id']}/test").json()
    assert result["state"] == "healthy" and result["consecutiveTransportErrors"] == 0 and result["cooldownUntil"] is None


async def test_malformed_socks_handshake_trips_node_and_fails_over(client, monkeypatch):
    monkeypatch.setattr(app.settings, "proxy_host_allowlist", "127.0.0.1")
    monkeypatch.setattr(get_settings(), "proxy_host_allowlist", "127.0.0.1")
    greetings = []

    async def broken_socks(reader, writer):
        try:
            greetings.append(await reader.readexactly(3))
            writer.write(b"malformed")
            await writer.drain()
        finally:
            writer.close()

    async def healthy_http(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
        finally:
            writer.close()

    async with (
        await asyncio.start_server(broken_socks, "127.0.0.1", 0) as bad,
        await asyncio.start_server(healthy_http, "127.0.0.1", 0) as good,
    ):
        pool = create_pool(client, defaultRpsPerEgress=32)
        failed = add(client, pool, host="127.0.0.1", port=bad.sockets[0].getsockname()[1], scheme="socks5")
        fallback = add(client, pool, host="127.0.0.1", port=good.sockets[0].getsockname()[1])
        for count, state in enumerate(("degraded", "degraded", "tripped"), start=1):
            egress = route(pool)
            egress.current = next(node for node in egress.nodes if node["id"] == failed)
            async with SourceNetwork({"93.184.216.34"}, egress=egress, request_timeout=3) as net:
                assert (await net.fetch(TARGET.replace("https:", "http:"))).body == b"ok"
                assert net.requests_used == 2 and egress.current["id"] == fallback
            endpoints = client.get(POOLS).json()["items"][0]["endpoints"]
            row = next(node for node in endpoints if node["id"] == failed)
            assert row["state"] == state and row["consecutiveTransportErrors"] == count
            assert row["lastErrorCode"] == "PROXY_TRANSPORT_FAILED"
        assert greetings == [b"\x05\x01\x00"] * 3
        assert [node["id"] for node in route(pool).nodes] == [fallback]


async def test_wire_proxy_reuse_and_echo_scrubbing(client, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(app.settings, "proxy_host_allowlist", "127.0.0.1")
    monkeypatch.setattr(get_settings(), "proxy_host_allowlist", "127.0.0.1")
    connections, requests = [], []
    basic = base64.b64encode((AUTH["username"] + ":" + AUTH["password"]).encode())

    async def proxy(reader, writer):
        connections.append(True)
        try:
            for _ in range(2):
                req = await reader.readuntil(b"\r\n\r\n")
                requests.append(req)
                echo = AUTH["password"].encode() + b" " + basic
                writer.write(
                    b"HTTP/1.1 200 OK\r\nProxy-Authorization: Basic "
                    + basic
                    + b"\r\nSet-Cookie: echo=test\r\nX-Echo: "
                    + basic
                    + b"\r\nContent-Length: "
                    + str(len(echo)).encode()
                    + b"\r\n\r\n"
                    + echo
                )
                await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
        pool = create_pool(client, defaultRpsPerEgress=32)
        add(client, pool, host="127.0.0.1", port=server.sockets[0].getsockname()[1], auth=AUTH)
        async with SourceNetwork({"93.184.216.34"}, egress=route(pool)) as net:
            for _ in range(2):
                result = await net.fetch(TARGET.replace("https:", "http:"))
                assert result.body == b"[redacted] [redacted]"
                assert result.headers["x-echo"] == "[redacted]" and "proxy-authorization" not in result.headers
            cached = list(net.clients.values())
        assert len(connections) == len(cached) == 1 and cached[0].is_closed and len(requests) == 2
        assert all(b"Proxy-Authorization: Basic " + basic in req and b"Cookie:" not in req for req in requests)
        assert basic.decode() not in caplog.text and AUTH["password"] not in caplog.text


async def test_heartbeat_applies_changes_and_preserves_inflight_jobs(client, monkeypatch):
    from extrio import worker

    instance = worker.Worker.__new__(worker.Worker)
    instance.store = app.store
    instance.settings = app.settings
    instance.stop_event = asyncio.Event()
    instance.heartbeat = WorkerHeartbeat(app.store, app.app.state.deployment_digest)
    instance.slots = WorkerSlots(instance._network_settings())
    job = {"kind": "run", "payload": {}}
    assert instance.slots.try_claim(job) and instance.slots.try_claim(job)
    monkeypatch.setattr(worker, "HEARTBEAT_SECONDS", 0.01)
    loop = asyncio.get_running_loop()
    persisted = asyncio.Event()
    pulse = instance.heartbeat.pulse

    def report(slots):
        pulse(slots)
        if slots["http"]["limit"] == 1:
            loop.call_soon_threadsafe(persisted.set)

    monkeypatch.setattr(instance.heartbeat, "pulse", report)
    task = asyncio.create_task(instance._heartbeat_loop())
    try:
        async with instance.slots.reserved(job), instance.slots.reserved(job):
            data = client.get(SETTINGS).json() | {"httpSlots": 1, "defaultHostMaxRps": 1.5}
            assert client.put(SETTINGS, json=data).status_code == 200
            await asyncio.wait_for(persisted.wait(), 3)
            assert client.get("/api/v1/runtime").json()["slots"]["http"] == {"used": 2, "limit": 1}
            assert instance.slots.settings.defaultHostMaxRps == 1.5
            assert not instance.slots.try_claim(job)
        assert "http" in instance.slots.available()
    finally:
        instance.stop_event.set()
        await task


async def test_exhausted_pool_never_falls_back_to_direct_or_exposes_errors(client, caplog):
    pool = create_pool(client)
    for port in range(8000, 8004):
        add(client, pool, port=port, auth=AUTH)

    def fail(_):
        raise httpx.ProxyError("Proxy-Authorization: " + AUTH["password"])

    async with SourceNetwork({"93.184.216.34"}, egress=route(pool), transport=httpx.MockTransport(fail)) as net:
        with pytest.raises(SourceNetworkError, match="proxy_transport_failed") as exc:
            await net.fetch(TARGET)
        assert net.requests_used == 3
        assert AUTH["password"] not in str(exc.value) + caplog.text
        assert sum(n["consecutiveTransportErrors"] for n in client.get(POOLS).json()["items"][0]["endpoints"]) == 3


async def test_close_during_proxy_resolution_prevents_client_creation(client, monkeypatch):
    pool = create_pool(client)
    add(client, pool)
    egress = route(pool)
    loop = asyncio.get_running_loop()
    resolving = asyncio.Event()
    release = threading.Event()

    def proxy(_node):
        loop.call_soon_threadsafe(resolving.set)
        assert release.wait(5)
        return httpx.Proxy("http://1.1.1.1:8080")

    monkeypatch.setattr(egress, "proxy", proxy)
    net = SourceNetwork({"example.test"}, egress=egress)
    pending = asyncio.create_task(net._client(egress.current, "example.test", False))
    try:
        await asyncio.wait_for(resolving.wait(), 3)
        closing = asyncio.create_task(net.aclose())
        await asyncio.sleep(0)
        assert net.closed and not closing.done()
    finally:
        release.set()
    with pytest.raises(SourceNetworkError, match="source_network_closed"):
        await pending
    await closing
    assert not net.clients


async def test_compatibility_context_is_private_to_each_tunnel_client(client, monkeypatch, public_dns):
    pool = create_pool(client, defaultRpsPerEgress=32)
    add(client, pool)
    add(client, pool, port=8081)
    egress = route(pool)
    contexts = []
    original = httpx.AsyncClient

    def capture(**kwargs):
        contexts.append(kwargs["verify"])
        return original(**kwargs)

    replies = iter([tls_connect_error("BAD_ECPOINT"), 200, httpx.ProxyError("disconnect"), 200, 200])

    def respond(_):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply)

    monkeypatch.setattr(httpx, "AsyncClient", capture)
    async with SourceNetwork({"example.test"}, egress=egress, transport=httpx.MockTransport(respond)) as net:
        for _ in range(3):
            assert (await net.fetch("https://example.test/")).status == 200
        assert len(contexts) == 3 and len(set(contexts)) == 3
        for context in contexts[1:]:
            assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            tls = context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname="93.184.216.34")
            assert tls.server_hostname == "example.test"


async def test_https_tunnel_pins_ip_checks_dns_identity_and_keeps_proxy_auth_outside_tls(client, monkeypatch, tmp_path):
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "source.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=10))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("source.test")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "source.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = tmp_path / "source.key"
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(pem, private)
    seen = []
    server_tls.set_servername_callback(lambda sock, host, context: seen.append(host))
    original = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *a, **kw: original("93.184.216.34" if host == "source.test" else host, *a, **kw)
    )
    monkeypatch.setattr(app.settings, "proxy_host_allowlist", "127.0.0.1")
    monkeypatch.setattr(get_settings(), "proxy_host_allowlist", "127.0.0.1")
    monkeypatch.setattr(httpx, "create_ssl_context", lambda **kwargs: ssl.create_default_context(cafile=pem))

    async def proxy(reader, writer):
        try:
            seen.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.start_tls(server_tls)
            for _ in range(2):
                seen.append(await reader.readuntil(b"\r\n\r\n"))
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
        pool = create_pool(client)
        add(client, pool, host="127.0.0.1", port=server.sockets[0].getsockname()[1], auth=AUTH)
        async with SourceNetwork({"source.test"}, egress=route(pool), request_timeout=3) as net:
            for _ in range(2):
                assert (await net.fetch("https://source.test/doc")).body == b"ok"
    assert len(seen) == 4 and seen[0].startswith(b"CONNECT 93.184.216.34:443 ")
    assert b"Proxy-Authorization: Basic " in seen[0] and seen[1] == "source.test"
    assert all(b"Host: source.test" in req and b"Proxy-Authorization" not in req for req in seen[2:])


async def test_worker_applies_route_and_records_actual_failover_in_run(client, tmp_path, monkeypatch):
    from test_job_recovery import make_worker

    from extrio.runtime import CrawleeRuntime

    source = published(client)
    pool = create_pool(client)
    keys = {add(client, pool, auth=AUTH), add(client, pool, port=8001, auth=AUTH)}
    assert (
        config(source, client, egressPolicy={"mode": "pool", "poolId": pool}, rateLimitOverride={"maxConcurrency": 12}).status_code == 200
    )
    response = command(client, "POST", f"/api/v1/collectors/{source['id']}/runs")
    job = app.store.claim_job(60)
    run_id = response.json()["resourceId"]
    first = app.store.get_run(run_id)["egressSummary"]["endpointId"]
    worker = make_worker(app.store, CrawleeRuntime(tmp_path))
    worker.cipher = app.credential_cipher
    original_dns = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *a, **kw: original_dns("93.184.216.34" if host == "example.com" else host, *a, **kw)
    )
    init = SourceNetwork.__init__
    attempts = []

    def respond(request):
        attempts.append(request)
        return httpx.Response(407 if len(attempts) == 1 else 429, text=AUTH["password"])

    def setup(self, *args, **kwargs):
        init(self, *args, **kwargs, transport=httpx.MockTransport(respond))
        assert self.max_concurrency == 12

    monkeypatch.setattr(SourceNetwork, "__init__", setup)
    await worker._run_claimed(job)
    run = app.store.get_run(run_id)
    assert len(attempts) == 2 and run["paginationStopReason"] == "source_rate_limited"
    assert {first, run["egressSummary"]["endpointId"]} == keys
    evidence = list(tmp_path.rglob("*.html"))
    assert evidence and all(AUTH["password"].encode() not in file.read_bytes() for file in evidence)
