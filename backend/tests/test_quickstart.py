import json
import os
import re
import secrets
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from extrio import user_cli
from extrio.quickstart import LocalConsole, generate_keys, private_file


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.0.1", "127.0.0.2", "localhost.example", "::ffff:127.0.0.1"])
def test_reject_non_loopback_before_writing(host, tmp_path, capsys):
    assert user_cli.main(["quickstart", "--host", host, "--data-dir", str(tmp_path)]) == 2
    message = capsys.readouterr().err
    assert "loopback" in message and "production" in message
    assert not list(tmp_path.iterdir())


def test_spa_only_handles_frontend_routes(tmp_path):
    api = FastAPI()

    @api.get("/readyz")
    def ready():
        return {"ready": True}

    (tmp_path / "index.html").write_text("console")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/test.js").write_text("script")
    with TestClient(LocalConsole(api, tmp_path, {"testserver"})) as client:
        for path in ["/", "/collections/id", "/runs/id", "/settings", "/experience.html"]:
            assert client.get(path).text == "console"
        assert client.get("/assets/test.js").text == "script"
        assert client.get("/readyz").json() == {"ready": True}
        for path in ["/api", "/api/v1/missing", "/demo/missing", "/healthz", "/metrics", "/robots.txt", "/assets/missing.js"]:
            assert client.get(path).status_code == 404
        assert client.post("/collections").status_code == 404
        assert client.get("/readyz", headers={"Host": "example.com"}).status_code == 400
    assert TestClient(api).get("/collections/id").status_code == 404


def test_key_material_rejects_unsafe_files(tmp_path):
    path = tmp_path / "quickstart.env"
    keys = private_file(path, generate_keys)
    assert b"EXTRIO_SIGNING_PRIVATE_KEY_B64=" in keys and b"EXTRIO_CREDENTIAL_ENCRYPTION_KEY=" in keys
    assert keys != generate_keys()
    path.chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        private_file(path, generate_keys)
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="regular file"):
        private_file(link, generate_keys)


def test_data_must_stay_outside_public_dist(monkeypatch, tmp_path):
    monkeypatch.setattr("extrio.quickstart.web_directory", lambda: tmp_path)
    assert user_cli.main(["quickstart", "--data-dir", str(tmp_path / "private")]) == 2
    assert not list(tmp_path.iterdir())


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running(root, port, *options, stop=signal.SIGTERM, **overrides):
    env = {k: v for k, v in os.environ.items() if not k.startswith("EXTRIO_")}
    env.update(EXTRIO_DATABASE_FROM_PG_ENV="true", EXTRIO_AUTH_ENABLED="false", EXTRIO_HOST="0.0.0.0", **overrides)
    command = [str(Path(sys.executable).with_name("extrio")), "quickstart", "--data-dir", str(root), "--port", str(port), *options]
    base = f"http://[::1]:{port}" if "::1" in options else f"http://127.0.0.1:{port}"
    process = subprocess.Popen(command, cwd=root.parent, env=env, stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        with httpx.Client(base_url=base, trust_env=False) as client:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                assert process.poll() is None, "quickstart exited during startup"
                try:
                    if client.get("/readyz", timeout=0.5).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
            else:
                pytest.fail("quickstart did not become ready in 30s")
            yield client, process
    finally:
        process.send_signal(stop)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
    assert process.returncode in (0, -stop)
    with pytest.raises(ProcessLookupError):
        os.killpg(process.pid, 0)
    with sqlite3.connect(root / "extrio.db") as db:
        assert db.execute("SELECT DISTINCT status FROM worker_instances").fetchall() == [("stopped",)]
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0


def login(client, username, password):
    assert client.get("/api/v1/collectors").status_code == 401
    assert client.get("/api/v1/auth/state").json()["setupRequired"] is False
    assert client.post("/api/v1/auth/login", json={"username": username, "password": password}).status_code == 200
    sources = client.get("/api/v1/collectors").raise_for_status().json()["items"]
    assert len(sources) == 1 and sources[0]["status"] == "published"
    assert sources[0]["sourceUrl"] == str(client.base_url).rstrip("/") + "/demo/advisories"
    return sources[0]


def test_bootstrap_reuse_and_clean_shutdown(tmp_path):
    root = tmp_path / "local"
    (tmp_path / ".env").write_text("EXTRIO_DATABASE_URL=invalid\nEXTRIO_AUTH_ENABLED=false\n")
    port = free_port()
    with running(root, port, "--host", "localhost", "--no-web") as (client, process):
        assert client.get("/").status_code == 401
        assert "Local quickstart only" in process.stdout.readline()
        assert "admin" in process.stdout.readline()
        password = re.fullmatch(r"Password: (\S+)\n", process.stdout.readline())[1]
        source = login(client, "admin", password)
        paths = [root / "quickstart.env", root / "keys/signing.pem", root / "keys/credential.key"]
        assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in paths)
        original = [p.read_bytes() for p in paths]
        assert all(password.encode() not in value for value in original)
        assert (root / "data").is_dir()
    with running(root, port, stop=signal.SIGINT, EXTRIO_QUICKSTART_USERNAME="another") as (client, process):
        assert login(client, "admin", password)["id"] == source["id"]
        assert [p.read_bytes() for p in paths] == original
    assert "Password:" not in process.stdout.read()
    with sqlite3.connect(root / "extrio.db") as db:
        assert db.execute("SELECT username,role FROM auth_users").fetchall() == [("admin", "administrator")]
        assert db.execute("SELECT COUNT(*) FROM rule_versions").fetchone() == (1,)
    with running(root, free_port()) as (client, _):
        assert login(client, "admin", password)["id"] == source["id"]


@pytest.mark.skipif(not socket.has_ipv6, reason="IPv6 unavailable")
def test_ipv6_console_keeps_ipv4_listener_demo_only(tmp_path):
    port = free_port()
    with running(tmp_path / "ipv6", port, "--host", "::1", EXTRIO_QUICKSTART_PASSWORD=secrets.token_urlsafe(24)) as (client, _):
        assert client.get("/healthz").status_code == 200
        ipv4 = f"http://127.0.0.1:{port}"
        assert client.get(ipv4 + "/demo/advisories").status_code == 200
        assert client.get(ipv4 + "/api/v1/auth/state").status_code == 404


def test_collect_advisories_and_query_parquet(tmp_path):
    root = tmp_path / "instance"
    password = secrets.token_urlsafe(24)
    with running(root, free_port(), EXTRIO_QUICKSTART_USERNAME="trial", EXTRIO_QUICKSTART_PASSWORD=password) as (client, process):
        assert client.get("/healthz").json()["status"] == "ok"
        assert "advisory-list" in client.get("/demo/advisories").text
        assert client.get("/demo/unknown").status_code == 404
        assert client.post("/api/v1/auth/login", headers={"Origin": "http://example.com"}, json={}).status_code == 403
        source = login(client, "trial", password)
        detail = client.get(f"/api/v1/collectors/{source['id']}").raise_for_status().text
        assert not re.search("招标|采购|标讯|tender", detail, re.IGNORECASE)
        assert client.get("/api/v1/unknown").status_code == 404
        assert client.get("/api/v1/agent-tokens").json()["items"] == []
        collection = source["collectionId"]
        run = client.post(f"/api/v1/collectors/{source['id']}/runs", headers={"Idempotency-Key": secrets.token_hex(16)})
        run_id = run.raise_for_status().json()["resourceId"]
        analytics = root / "data/analytics"
        manifest = analytics / collection / "manifest.json"
        for _ in range(200):
            if manifest.exists() and (analytics / "analytics.duckdb").exists():
                break
            time.sleep(0.1)
        assert json.loads(manifest.read_text())["latestRunId"] == run_id
        assert list(analytics.rglob("*.parquet"))
        result = client.post("/api/v1/analytics/query", json={"collectionId": collection, "sql": "select count(*) as n from observations"})
        assert result.raise_for_status().json()["rows"] == [{"n": 3}]
        run = client.get(f"/api/v1/runs/{run_id}").json()
        assert run["acceptedCount"] == 3 and run["rejectedCount"] == 1
        assert client.get("/api/v1/proposals").status_code == 200
    output = process.stdout.read()
    assert "Extrio ready" in output and "EXTRIO_API_BASE_URL" in output and password not in output
