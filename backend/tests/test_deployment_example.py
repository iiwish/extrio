from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_team_profile_defaults_to_authenticated_loopback_services():
    services = yaml.safe_load((ROOT / "compose.postgres.yaml").read_text())["services"]
    for service in ("api", "worker"):
        env = services[service]["environment"]
        assert env["EXTRIO_AUTH_ENABLED"] == "${EXTRIO_AUTH_ENABLED:-true}"
        assert env["EXTRIO_AUTH_COOKIE_SECURE"] == "${EXTRIO_AUTH_COOKIE_SECURE:-true}"
        assert env["EXTRIO_DATABASE_AUTO_MIGRATE"] == "false"
        assert env["EXTRIO_SEED_DEMO"] == "false"
    assert not services["worker"].get("ports")
    assert services["api"]["ports"] == ["${EXTRIO_API_BIND:-127.0.0.1}:${EXTRIO_API_PORT:-8000}:8000"]
    assert services["web"]["ports"] == ["${EXTRIO_WEB_BIND:-127.0.0.1}:${EXTRIO_WEB_PORT:-8080}:8080"]


def test_public_proxy_requires_https_and_blocks_bootstrap():
    config = (ROOT / "deploy/nginx.example.conf").read_text()
    assert "listen 443 ssl;" in config
    assert "return 308 https://extrio.example.com$request_uri;" in config
    assert "location ^~ /api/v1/auth/setup {\n        return 403;" in config
    assert "location = /metrics { return 404; }" in config
    assert "location = /readyz { return 404; }" in config
    assert "proxy_pass http://127.0.0.1:8080;" in config
    assert "proxy_set_header X-Forwarded-Proto https;" in config
    assert "proxy_cache off;" in config


def test_quickstart_uses_prebuilt_images_and_only_exposes_local_web():
    config = yaml.safe_load((ROOT / "deploy/docker-compose.quickstart.yml").read_text())
    services = config["services"]
    assert set(services) == {"api", "worker", "web"}
    assert "extrio-data" in config["volumes"]
    for name, service in services.items():
        image = "web" if name == "web" else "backend"
        assert service["image"] == f"ghcr.io/iiwish/extrio-{image}:${{EXTRIO_IMAGE_TAG:-latest}}"
        assert "build" not in service and "network_mode" not in service
        if name == "web":
            assert service["ports"] == ["127.0.0.1:${EXTRIO_PORT:-8080}:8080"]
            continue
        assert not service.get("ports")
        assert service["command"] == f"extrio-{name}"
        assert service["volumes"] == ["extrio-data:/var/lib/extrio"]
        env = service["environment"]
        assert env["EXTRIO_AUTH_ENABLED"] == "true"
        assert env["EXTRIO_CORS_ORIGINS"] == "http://127.0.0.1:${EXTRIO_PORT:-8080}"
