import base64
import html
import io
import ipaddress
import json
import logging
import secrets
import ssl
import threading
import zipfile
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock
from urllib.parse import quote

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from jsonschema import ValidationError
from test_agent_tokens import admin as admin
from test_agent_tokens import create
from test_collection_versions import client as client

from extrio import access_profiles as profiles
from extrio import app
from extrio.collector_lifecycle import source_execution_digest
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.explorer import SourceExplorer
from extrio.harvest import build_candidate
from extrio.integrity import LocalEd25519Signer
from extrio.model_gateway import ActiveModel, ModelRuleCompiler
from extrio.runtime import CrawleeRuntime
from extrio.source_network import SourceNetwork, SourceNetworkError
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE
from extrio.worker import Worker

ROOT = "/api/v1/access-profiles"
SHAPE = dict(
    name="Source",
    authType="bearer",
    allowedOrigins=["https://example.org"],
    allowedPathPrefixes=["/private"],
    injectionSpec={"location": "header", "name": "Authorization"},
)
DETAIL = (
    '<h1 class="notice-title">Notice A</h1><div class="meta"><span data-field="buyer">Buyer</span>'
    '<time datetime="2026-08-30"></time></div><div class="notice-budget"><span class="amount">100</span></div>'
)


@pytest.fixture
def cipher(tmp_path, monkeypatch):
    keyring = CredentialCipher(tmp_path / "credentials.key")
    monkeypatch.setattr(app, "credential_cipher", keyring)
    monkeypatch.setattr(app, "rule_signer", LocalEd25519Signer(tmp_path / "signing.pem", app.settings.signing_key_id))
    return keyring


def test_profile_lifecycle(admin, cipher):
    assert admin.post("/api/v1/auth/reauthenticate", json={"password": "a" * 257}).status_code == 422
    _, agent = create(admin, "administrator", ["read:all"])
    for patch in (
        dict(allowedOrigins=["http://example.org"]),
        dict(allowedOrigins=["https://example.org.:443"]),
        dict(authProbe={"ssoOrigins": ["https://example.org."]}),
        dict(allowedPathPrefixes=["/private/\x7f"]),
        dict(allowedOrigins=["https://example.org/path"]),
        dict(allowedPathPrefixes=["/private/../"]),
        dict(injectionSpec={"name": "key", "location": "query"}),
        *[
            dict(authType="api_key_header", injectionSpec={"location": "header", "name": name})
            for name in ("Host", "content-length", "Transfer-Encoding", "Connection", "a\nx", "Forwarded", "KEEP_ALIVE", "set-cookie")
        ],
    ):
        assert admin.post(ROOT, json=SHAPE | patch).status_code == 422
    data = admin.post(ROOT, json=SHAPE).json()
    assert data["secretState"] == "missing" and data["generation"] == 0
    url = ROOT + "/" + data["id"]
    for method, path in (
        ("GET", ROOT),
        ("GET", url),
        ("POST", ROOT),
        ("PUT", url),
        ("POST", url + "/rotate-secret"),
        ("POST", url + "/disable"),
    ):
        assert admin.request(method, path, headers=agent, json=SHAPE).status_code == 403
    assert admin.post(url + "/rotate-secret", json={"secret": "first-key"}).json()["generation"] == 1
    shape = SHAPE | dict(authType="cookie_session", injectionSpec={"location": "cookie", "name": "sid"}, modelExposure="redacted_samples")
    updated = admin.put(ROOT, json=shape | {"id": data["id"]}).json()
    assert updated["version"] == 2 and updated["secretState"] == "missing"
    cookies = [
        {"domain": domain, "name": "sid", "value": value}
        for domain, value in (("example.org", "inside-value"), ("example.org.evil", "outside-value"), (".org", "outside-value"))
    ]
    result = admin.post(url + "/rotate-secret", json={"secret": {"cookies": cookies}}).json()
    assert result["generation"] == 2 and result["credentialConfigured"]
    ref = dict(profileId=data["id"], version=2, shapeDigest=updated["shapeDigest"])
    provider = profiles.provider(app.store, cipher, ref, "https://example.org/private", ai=True)
    assert provider.headers("https://example.org/private/path") == {"Cookie": "sid=inside-value"}
    assert profiles.origin("http://example.org") == ("http", "example.org", 80)
    for suffix in (
        "/public", "/private-other", "/private/%2e%2e/public", ":444/private", "/private/%252e%252e",
        "/private%2Fother", "/private/a%2fb", "/private/%7f", "/private/\x7f",
    ):
        assert not provider.headers("https://example.org" + suffix)
    assert admin.post(url + "/rotate-secret", json={"secret": "sid=another-value; other=outside-value"}).json()["generation"] == 3
    with app.store.transaction() as conn:
        profiles.expire(app.store, conn, profiles.AuthExpired(data["id"], 2), "missing")
        row = conn.execute("SELECT * FROM access_profile_secrets").fetchone()
        assert "outside-value" not in cipher.decrypt(row["secret_encrypted"])
        assert row["fingerprint"] == cipher.fingerprint(json.dumps(cipher.profile_secret(row), sort_keys=True))
        for field in ("profile_id", "version", "generation"):
            with pytest.raises(ValueError):
                cipher.profile_secret(dict(row) | {field: 0})
    with pytest.raises(Exception, match="immutable"), app.store.transaction() as conn:
        conn.execute("UPDATE access_profile_versions SET name='changed'")
    validate_stored_credentials(app.store, cipher)
    assert admin.get(url).json()["secretState"] == "configured"
    with app.store.transaction() as conn:
        conn.execute("UPDATE access_profile_secrets SET generation=4")
    with pytest.raises(ValueError, match="binding"):
        validate_stored_credentials(app.store, cipher)
    assert admin.post(url + "/disable").json()["secretState"] == "disabled"
    assert any(e["action"] == "access_profile.disable" and e["targetId"] == data["id"] for e in app.store.list_audit_events())
    assert admin.post(url + "/rotate-secret", json={"secret": "wrong"}).status_code == 409
    with app.store.transaction() as conn:
        conn.execute("UPDATE auth_sessions SET reauthenticated_at=NULL")
        assert not conn.execute("SELECT 1 FROM access_profile_secrets WHERE profile_id=?", (data["id"],)).fetchone()
    assert admin.post(ROOT, json=SHAPE).json()["code"] == "STEP_UP_REQUIRED"


@pytest.mark.parametrize("name", ["Authorization", "PROXY-AUTHORIZATION", "cOoKie", "X-Api-Key", "x-AUTH-Token"])
def test_sensitive_static_headers(name):
    spec = app.contracts.gather_template()
    spec["collect"]["detail"]["request"]["headers"][name] = "must-not-be-stored"
    with pytest.raises(ValidationError):
        app.contracts.validate_gather_spec(spec)


@pytest.mark.parametrize(
    "status,location",
    [
        (401, None),
        (403, None),
        (301, "/login"),
        (302, "/signin"),
        (303, "/sso/start"),
        (307, "https://idp.example.org/authorize"),
        (308, "/account/auth"),
    ],
)
async def test_probes(status, location):
    shape = profiles.Shape(**SHAPE, authProbe={"loginPaths": ["/account/auth"]})
    provider = profiles.CredentialProvider(shape, "id", 1, "fixture")

    def reply(request):
        if request.url.path == "/robots.txt":
            assert "authorization" not in request.headers
            return httpx.Response(403)
        return httpx.Response(status, headers={"location": location} if location else {})

    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, credentials=provider, transport=httpx.MockTransport(reply)) as network:
        with pytest.raises(SourceNetworkError, match="robots_disallowed"):
            await network.check_robots("https://127.0.0.1/private")
        with pytest.raises(SourceNetworkError, match="https_required"):
            await network.fetch("http://127.0.0.1/private")
        with pytest.raises(profiles.AuthExpired):
            await network.fetch("https://127.0.0.1/private")


def echoes(value):
    escaped = json.dumps(value)[1:-1]
    return [
        value, quote(value), quote(value, safe=""), html.escape(value), html.escape(value, quote=False),
        escaped, escaped.replace("/", r"\/"), base64.b64encode(value.encode()).decode(), base64.urlsafe_b64encode(value.encode()).decode(),
    ]


CANARY = "CANARY_SECRET_" + secrets.token_hex(18) + "+/=&<>\"'"


def test_scrub_encoded_and_mixed_echoes():
    provider = profiles.CredentialProvider(profiles.Shape(**SHAPE), "id", 1, CANARY)
    for echo in echoes(CANARY):
        assert provider.scrub(f"before {echo} after".encode()) == b"before [redacted] after"
    for echo in (html.escape(CANARY).replace("&quot;", "&#34;"), json.dumps(CANARY)[1:-1].replace("<", r"\u003c")):
        assert provider.scrub(echo.encode()) == b"[redacted]"
    clean = br'{"html":"<p>A &amp; B<\/p>"}'
    assert provider.scrub(clean) == clean


def make_source(admin, url, profile):
    response = admin.post(
        "/api/v1/collectors", headers={"Idempotency-Key": secrets.token_hex(16)},
        json=dict(name="Test", intent="Test", sourceUrl=url, accessProfileRef=dict(profileId=profile["id"], version=profile["version"])),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_profile_bound_definition_and_evidence_guard(admin, cipher):
    data = admin.post(ROOT, json=SHAPE | dict(secret=CANARY)).json()
    source = make_source(admin, "https://example.org/private", data)
    base = "/api/v1/collectors/" + source["id"]
    assert source_execution_digest(source) != source_execution_digest(source | {"accessProfileRef": None})

    def patch(url):
        return admin.patch(
            base, headers={"Idempotency-Key": secrets.token_hex(16)},
            json=dict(name="Test", intent="Updated", sourceUrl=url, managementRevision=source.get("managementRevision", 0)),
        )

    denied = patch("http://example.org/private")
    assert denied.status_code == 422 and denied.json()["code"] == "HTTPS_REQUIRED"
    for url in ("https://another.org/private", "https://example.org/public", "https://example.org/private%2Fother"):
        denied = patch(url)
        assert denied.status_code == 409 and denied.json()["code"] == "ACCESS_PROFILE_UNAVAILABLE"
    assert app.store.get_collector(source["id"])["sourceUrl"] == source["sourceUrl"]
    updated = patch("https://example.org/private/other")
    assert updated.status_code == 200 and updated.json()["accessProfileRef"] == source["accessProfileRef"]
    manifest_leak = admin.get(base + "/evidence-bundle", params={"since": quote(CANARY)})
    assert manifest_leak.status_code == 400 and "access profile credential" in manifest_leak.text
    for echo in echoes(CANARY):
        app.store.save_collector(updated.json() | {"intent": echo})
        response = admin.get(base + "/evidence-bundle")
        assert response.status_code == 400 and response.json()["code"] == "EVIDENCE_BUNDLE_ERROR"
        assert "access profile credential" in response.text and "CANARY_SECRET_" not in response.text


@pytest.fixture
def https_source(tmp_path, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "cert.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = tmp_path / "tls.key"
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem, private)
    trusted = ssl.create_default_context(cafile=str(pem))
    init = SourceNetwork.__init__

    def local_init(self, *args, **kwargs):
        init(self, *args, **kwargs, transport=httpx.AsyncHTTPTransport(verify=trusted))

    monkeypatch.setattr(SourceNetwork, "__init__", local_init)
    hits = []
    state = {"mode": "echo", "headers": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            auth = self.headers.get("Authorization")
            hits.append((self.path, auth, self.headers.get("Cookie")))
            state["headers"].append((self.path, self.headers.get("Accept"), self.headers.get("Accept-Language")))
            body = b""
            if self.path == "/robots.txt":
                self.send_response(404)
            elif self.path == "/private/start":
                self.send_response(302)
                self.send_header("Location", "/private/detail")
            elif self.path == "/private/detail" and state["mode"] != "echo":
                self.send_response(302)
                self.send_header("Location", state["mode"])
            elif self.path == "/private/bounce":
                self.send_response(302)
                self.send_header("Location", origins[0] + "/private/page")
            elif self.path == "/private/page":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                body = f'<script src="{origins[0]}/private/script.js"></script>'.encode()
            elif self.path == "/private/script.js":
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                body = b'document.title = "loaded";'
            elif self.path == "/private/detail" and not auth:
                self.send_response(401)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                value = (auth or "Bearer public").split(" ")[1]
                self.send_header("Set-Cookie", "reflected=" + value)
                self.send_header("X-Echo", value)
                body = (DETAIL + "<div>" + " ".join(echoes(value)) + "</div>").encode()
            self.end_headers()
            self.wfile.write(body)

    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for server in servers:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        origins = [f"https://127.0.0.1:{s.server_port}" for s in servers]
        yield origins, hits, state
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


async def test_canary_end_to_end(admin, cipher, https_source, tmp_path, caplog):
    origins, hits, state = https_source
    caplog.set_level(logging.DEBUG)
    canary = CANARY
    result = admin.post(ROOT, json=SHAPE | dict(allowedOrigins=origins, secret=canary))
    assert result.status_code == 201
    data = result.json()
    url = ROOT + "/" + data["id"]
    collector = make_source(admin, origins[0] + "/private/start", data)
    shared = make_source(admin, origins[0] + "/private/shared", data)
    other = admin.post(ROOT, json=SHAPE | dict(allowedOrigins=origins, secret="unrelated-key")).json()
    unrelated = make_source(admin, origins[0] + "/private/other", other)
    for peer in (shared, unrelated):
        app.store.save_schedule(peer["id"], DEFAULT_COLLECTOR_SCHEDULE | {"enabled": True})
    base = "/api/v1/collectors/" + collector["id"]

    def post(suffix, **kwargs):
        return admin.post(base + "/" + suffix, headers={"Idempotency-Key": secrets.token_hex(16)}, **kwargs)

    assert post("explorations").json()["code"] == "MODEL_EXPOSURE_DENIED"
    candidate = build_candidate(collector, app.contracts, DETAIL, [])
    collector.update(status="ready_review", candidate=candidate)
    app.store.save_collector(collector)
    decisions = {f["key"]: "risk_accepted" if f["warning"] else "approved" for f in candidate["fields"]}
    publication = post("publish", json={"reviewDecisions": decisions})
    assert publication.status_code == 200, publication.text
    assert post("repairs").json()["code"] == "MODEL_EXPOSURE_DENIED"
    app.store.save_schedule(collector["id"], DEFAULT_COLLECTOR_SCHEDULE | {"enabled": True})
    worker = Worker.__new__(Worker)
    worker.store, worker.contracts, worker.cipher = app.store, app.contracts, cipher
    worker.runtime = CrawleeRuntime(tmp_path / "artifacts")

    async def run():
        response = post("runs")
        assert response.status_code == 202, response.text
        job = app.store.claim_job(60)
        assert canary not in str(job)
        await worker._run_claimed(job)
        return app.store.get_run(response.json()["resourceId"])

    first = await run()
    assert first["status"] == "succeeded" and first["redacted"] and first["acceptedCount"] == 1
    assert first["accessProfileRef"] == collector["accessProfileRef"]
    assert hits == [
        ("/robots.txt", None, None),
        ("/private/start", "Bearer " + canary, None),
        ("/private/detail", "Bearer " + canary, None),
    ]
    assert any(b"[redacted]" in f.read_bytes() for f in tmp_path.rglob("*.html"))
    bundle = admin.get(base + "/evidence-bundle")
    assert bundle.status_code == 200, bundle.text[:200]
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        assert b"Notice A" in archive.read("evidence/items.jsonl")
        for name in archive.namelist():
            content = archive.read(name)
            assert all(echo.encode() not in content for echo in echoes(canary)), name
    state["mode"] = origins[1] + "/private/cross"
    second = await run()
    assert second["status"] == "succeeded" and hits[-1] == ("/private/cross", None, None)
    state["mode"] = "/login"
    checkpoint = app.store.get_checkpoint(collector["id"])
    expired = await run()
    assert expired["status"] == "auth_expired" and not expired["items"] and hits[-1][0] == "/private/detail"
    assert app.store.get_checkpoint(collector["id"]) == checkpoint
    assert not app.store.get_collector(collector["id"])["schedule"]["enabled"]
    assert not app.store.get_collector(shared["id"])["schedule"]["enabled"]
    for item in (collector, shared):
        assert app.store.get_collector(item["id"])["schedule"]["pauseReason"] == "auth_expired"
    assert app.store.get_collector(unrelated["id"])["schedule"]["enabled"]
    audit = next(e for e in app.store.list_audit_events() if e["action"] == "access_profile.expired")
    assert set(audit["details"]["pausedCollectorIds"]) == {collector["id"], shared["id"]}
    assert admin.get(url).json()["secretState"] == "expired"
    for action in ("runs", "repairs", "explorations"):
        blocked = post(action)
        assert blocked.status_code == 409 and blocked.json()["code"] == profiles.AuthExpired.code
    assert admin.post(url + "/rotate-secret", json={"secret": "new-token"}).json()["generation"] == 2
    for action in ("repairs", "explorations"):
        blocked = post(action)
        assert blocked.status_code == 409 and blocked.json()["code"] == profiles.AuthExpired.code
    state["mode"] = "echo"
    after = await run()
    assert after["ruleDigest"] == first["ruleDigest"] and after["status"] == "succeeded" and hits[-1][1] == "Bearer new-token"
    resume = admin.post(f"/api/v1/sites/{collector['sourceHost']}/resume-schedules").json()
    assert resume["skippedAuthExpiredCount"] == 2 and resume["resumedCount"] == 0
    for fmt in ("jsonl", "csv"):
        export = admin.get("/api/v1/items/export", params={"collectorId": collector["id"], "format": fmt})
        assert export.status_code == 200 and "Notice A" in export.text
        (tmp_path / ("export." + fmt)).write_bytes(export.content)
    (tmp_path / "worker.log").write_text(caplog.text)
    (tmp_path / "responses.json").write_text(json.dumps([data, admin.get(ROOT).json(), first, second, expired, after]))
    with app.store.connect() as conn:
        if app.store.dialect.name == "sqlite":
            (tmp_path / "dump.sql").write_text("\n".join(conn.raw.iterdump()))
        else:
            for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall():
                table = row["tablename"]
                (tmp_path / (table + ".dump")).write_text(str(conn.execute(f'SELECT * FROM "{table}"').fetchall()))
    for path in tmp_path.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert all(echo.encode() not in content for echo in echoes(canary)), path


async def test_redacted_samples_outbound_prompt(admin, cipher, https_source, tmp_path, monkeypatch):
    origins, hits, _ = https_source
    data = admin.post(ROOT, json=SHAPE | dict(allowedOrigins=origins, secret=CANARY, modelExposure="redacted_samples")).json()
    source = make_source(admin, origins[0] + "/private/detail", data)
    result = admin.post("/api/v1/collectors/" + source["id"] + "/explorations", headers={"Idempotency-Key": secrets.token_hex(16)})
    assert result.status_code == 202, result.text
    worker = Worker.__new__(Worker)
    worker.store, worker.contracts, worker.cipher = app.store, app.contracts, cipher
    compiler = ModelRuleCompiler(app.store, cipher)
    monkeypatch.setattr(compiler, "_model", lambda: ActiveModel("custom", "https://model.invalid", "fixture", "fixture"))
    worker.explorer = SourceExplorer(app.contracts, tmp_path, compiler)
    payloads = []

    async def capture(self, url, *, json, **kwargs):
        assert url == "https://model.invalid/chat/completions"
        payloads.append(json)
        raise httpx.ConnectError("stop after capturing outbound payload")

    monkeypatch.setattr(httpx.AsyncClient, "post", capture)
    await worker._run_claimed(app.store.claim_job(60))
    assert hits[-1][1] == "Bearer " + CANARY
    assert payloads and "Notice A" in payloads[0]["messages"][1]["content"]
    for payload in payloads:
        assert "CANARY_SECRET_" not in str(payload)
        assert all(echo not in json.dumps(payload) for echo in echoes(CANARY))


async def test_provider_revocation_and_header_types(admin, cipher):
    for kind, name, secret, expected in [
        ("basic", "Authorization", {"username": "name", "password": "password"}, "Basic bmFtZTpwYXNzd29yZA=="),
        ("api_key_header", "X-Key", "api-fixture-key", "api-fixture-key"),
    ]:
        data = admin.post(ROOT, json=SHAPE | dict(authType=kind, injectionSpec={"location": "header", "name": name}, secret=secret)).json()
        ref = dict(profileId=data["id"], version=1, shapeDigest=data["shapeDigest"])
        url = "https://example.org/private"
        provider = profiles.provider(app.store, cipher, ref, url)
        assert provider.headers(url) == {name: expected}
        assert provider.scrub(expected.encode()) == b"[redacted]"
        await provider.check_hop()
        assert admin.post(ROOT + "/" + data["id"] + "/disable").status_code == 200
        with pytest.raises(profiles.ProfileError):
            await provider.check_hop()


async def test_browser_credentials_stay_outside_chromium(https_source, monkeypatch):
    from extrio.source_clients import BrowserSnapshotConfig, RestrictedBrowser

    origins, hits, state = https_source
    provider = profiles.CredentialProvider(profiles.Shape(**(SHAPE | {"allowedOrigins": origins})), "id", 1, "test-browser-value")
    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, credentials=provider) as network, RestrictedBrowser(network) as browser:
        network.static_headers = {"Accept": "application/test", "Accept-Language": "test-language"}
        cookies = []
        install = browser.install_routes

        async def observe(page, context, **kwargs):
            close = context.close

            async def check_cookies():
                cookies.append(await context.cookies())
                await close()

            monkeypatch.setattr(context, "close", check_cookies)
            return await install(page, context, **kwargs)

        monkeypatch.setattr(browser, "install_routes", observe)
        snapshot = await browser.arun(origins[0] + "/private/start", BrowserSnapshotConfig(delay_before_return_html=0))
        assert "test-browser-value" not in snapshot.html and "[redacted]" in snapshot.html
        assert hits[-1] == ("/private/detail", "Bearer test-browser-value", None)
        assert cookies == [[]]
        for destination in ("page", "bounce"):
            state["mode"] = origins[1] + "/private/" + destination
            hits.clear()
            state["headers"].clear()
            snapshot = await browser.arun(origins[0] + "/private/start", BrowserSnapshotConfig(delay_before_return_html=0))
            assert "<title>loaded</title>" in snapshot.html
            assert hits[-1] == ("/private/script.js", None, None)
            assert state["headers"][1] == ("/private/detail", "application/test", "test-language")
            assert all(auth is cookie is None for _, auth, cookie in hits[2:])
            assert all(accept != "application/test" and lang is None for _, accept, lang in state["headers"][2:])
            assert cookies[-1] == []
        state["mode"] = "/login"
        with pytest.raises(profiles.AuthExpired):
            await browser.arun(origins[0] + "/private/start", BrowserSnapshotConfig(delay_before_return_html=0))


def test_verify_single_get_and_audit(admin, cipher, monkeypatch, caplog):
    from test_collector_lifecycle import validate_schema

    caplog.set_level(logging.DEBUG)
    data = admin.post(ROOT, json=SHAPE | {"secret": "verify-canary"}).json()
    path = f"{ROOT}/{data['id']}/verify"
    requests = []
    target = "https://example.org/private/check?token=query-canary"
    monkeypatch.setattr("socket.getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("1.1.1.1", 443))])

    async def handle(request):
        requests.append(request)
        assert request.method == "GET" and request.url.host == "1.1.1.1"
        assert request.headers["Host"] == "example.org" and request.headers["Authorization"] == "Bearer verify-canary"
        headers = {"Location": "https://login.example.net/login?token=redirect-secret#top", "X-Private": "verify-canary"}
        return httpx.Response(status, headers=headers, content=b"raw-body-canary")

    monkeypatch.setattr(SourceNetwork, "_client", AsyncMock(return_value=httpx.AsyncClient(transport=httpx.MockTransport(handle))))
    _, agent = create(admin, "administrator", ["read:all"])
    assert admin.post(path, headers=agent, json={"targetUrl": target}).status_code == 403
    assert admin.post(path).status_code == 422
    for bad in ("https://elsewhere.org/private", "https://example.org/private2", "https://example.org/private/%2e%2e/public",
                "https://user@example.org/private", "http://example.org/private", "https://example.org:8443/private", None, []):
        assert admin.post(path, json={"targetUrl": bad}).status_code == 422
    assert not requests
    for count, status in enumerate((200, 401, 403, 302, 500), 1):
        result = admin.post(path, json={"targetUrl": target}).json()
        validate_schema("AccessProfileVerification", result)
        assert len(requests) == count and result["statusCode"] == status
        assert result["ok"] == (status == 200) and result["authSuspectedExpired"] == (status in (401, 403, 302))
        assert result["redirectLocation"] == ("https://login.example.net/login" if status == 302 else None)
        assert result["latencyMs"] >= 0 and result["summary"]
        for secret in ("verify-canary", "raw-body-canary", "query-canary", "redirect-secret"):
            assert secret not in str([result, caplog.text, app.store.list_audit_events()])
    monkeypatch.setattr("socket.getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))])
    denied = admin.post(path, json={"targetUrl": target}).json()
    assert not denied["ok"] and denied["statusCode"] is None and len(requests) == 5
    assert admin.get(ROOT + "/" + data["id"]).json()["secretState"] == "configured"
    assert sum(e["action"] == "access_profile.verify" for e in app.store.list_audit_events()) == 6


def test_verify_never_bypasses_tunnel_or_missing_cookie_scope(admin, cipher, monkeypatch):
    from test_network_controls import add, create_pool

    data = admin.post(ROOT, json=SHAPE | {"secret": "verify-canary"}).json()
    url = "https://example.org/private"
    source = make_source(admin, url, data)
    pool = create_pool(admin, mode="tunnel")
    node = add(admin, pool)
    monkeypatch.setattr(SourceNetwork, "_client", AsyncMock(side_effect=AssertionError("forbidden network call")))
    with app.store.transaction() as conn:
        conn.execute("UPDATE collectors SET egress_policy_json=? WHERE id=?",
                     (app.store.dialect.json_param({"mode": "endpoint", "endpointId": node}), source["id"]))
    result = admin.post(f"{ROOT}/{data['id']}/verify", json={"targetUrl": url})
    assert result.status_code == 422 and result.json()["code"] == "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT"
    cookie = SHAPE | dict(authType="cookie_session", injectionSpec={"location": "cookie", "name": "sid"},
                          secret={"cookies": [{"domain": "example.org", "name": "sid", "value": "cookie-canary", "path": "/else"}]})
    key = admin.post(ROOT, json=cookie).json()["id"]
    assert admin.post(f"{ROOT}/{key}/verify", json={"targetUrl": url}).status_code == 422


def test_verify_static_proxy_and_mixed_bindings(admin, cipher, monkeypatch):
    from test_network_controls import add, create_pool

    profile = admin.post(ROOT, json=SHAPE | {"secret": "source-canary"}).json()
    url = "https://example.org/private"
    source = make_source(admin, url, profile)
    path = f"{ROOT}/{profile['id']}/verify"
    pool = create_pool(admin)
    node = add(admin, pool, auth={"username": "proxy-user", "password": "proxy-canary"})
    with app.store.transaction() as conn:
        conn.execute("UPDATE collectors SET egress_policy_json=? WHERE id=?",
                     (app.store.dialect.json_param({"mode": "endpoint", "endpointId": node}), source["id"]))
    monkeypatch.setattr("socket.getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("1.1.1.1", 443))])
    seen = []

    async def proxy_client(self, selected, host, compatibility):
        assert selected["id"] == node
        self.egress.proxy(selected)
        seen.append(host)
        location = "/login/proxy-canary/source-canary?access_token=token-canary"
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(302, headers={"Location": location})))

    monkeypatch.setattr(SourceNetwork, "_client", proxy_client)
    result = admin.post(path, json={"targetUrl": url}).json()
    assert result["authSuspectedExpired"] and result["redirectLocation"].startswith("https://example.org/login/")
    assert "canary" not in str(result)
    make_source(admin, url + "/two", profile)
    assert admin.post(path, json={"targetUrl": url}).status_code == 422
    assert seen == ["example.org"]
