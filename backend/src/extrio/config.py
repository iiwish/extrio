import os
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

if TYPE_CHECKING:
    from extrio.adapters.registry import SiteAdapterRegistry


def adapter_plugin_names(value: str) -> tuple[str, ...]:
    if value == "":
        return ()
    names = dict.fromkeys(part.strip() for part in value.split(","))
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:[.-][A-Za-z0-9_]+)*", name):
            raise ValueError(f"EXTRIO_ADAPTER_PLUGINS contains an empty or invalid plugin name: {name!r}")
    return tuple(names)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EXTRIO_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    database_path: Path = Path("data/extrio.db")
    database_url: str | None = None
    database_from_pg_env: bool = False
    database_auto_migrate: bool = False
    # PostgreSQL connection pool per process (API, Worker). Ignored on SQLite.
    database_pool_min_size: int = Field(1, ge=0, le=100)
    database_pool_max_size: int = Field(28, ge=1, le=100)
    database_pool_timeout_seconds: float = Field(30.0, gt=0, le=600)
    artifact_path: Path = Path("data/artifacts")
    signing_private_key_path: Path = Path("data/keys/dev-rule-signing-key.pem")
    credential_encryption_key_path: Path = Path("data/keys/dev-credential-encryption.key")
    signing_key_id: str = "signingkey_local_dev_001"
    tenant_id: str = "tenant_demo"
    contracts_path: Path | None = None
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"
    allow_http_localhost: bool = False
    # Deprecated as a runtime override in v0.6: EXTRIO_ALLOW_HTTP_PUBLIC only
    # supplies the fallback default for the 'allowAnonymousHttp' platform
    # setting (migration 002); the database value managed from the Settings UI
    # wins whenever that row is present.
    allow_http_public: bool = False
    seed_demo: bool = False
    worker_poll_seconds: float = 0.25
    worker_lease_seconds: int = Field(120, ge=1)
    worker_concurrency: int | None = Field(None, ge=1, le=32)
    http_slots: int = Field(8, ge=1, le=32)
    browser_slots: int = Field(2, ge=1, le=8)
    ai_slots: int = Field(2, ge=1, le=16)
    default_host_max_concurrency: int = Field(4, ge=1, le=32)
    default_host_max_rps: float = Field(4, gt=0, le=32)
    adapter_plugins: str = ""
    _adapter_registry: "SiteAdapterRegistry | None" = PrivateAttr(default=None)
    proxy_host_allowlist: str = ""
    postgres_sink_hosts: str = ""
    mysql_sink_hosts: str = ""
    delivery_batch_limit: int = Field(8, ge=1, le=100)
    schedule_poll_seconds: float = 30.0
    auth_enabled: bool = True
    auth_cookie_name: str = "extrio_session"
    auth_cookie_secure: bool = True
    auth_session_hours: int = 12
    auth_login_limit: str = "5/minute"
    metrics_enabled: bool = False
    trusted_proxy_count: int = Field(0, ge=0)
    ocr_endpoint: str = Field("", repr=False)
    ocr_api_key: SecretStr | None = Field(None, repr=False)
    ocr_timeout_seconds: float = Field(30, gt=0, le=60)
    model_provider: str = "openai"
    model_base_url: str = "https://api.openai.com/v1"
    model_name: str = ""
    model_secret_ref: str = "env:EXTRIO_MODEL_API_KEY"

    @field_validator("adapter_plugins")
    @classmethod
    def validate_adapter_plugins(cls, value: str) -> str:
        return ",".join(adapter_plugin_names(value))

    def site_adapters(self) -> "SiteAdapterRegistry":
        from extrio.adapters.registry import load_adapter_registry

        # Scope the registry to this settings snapshot, including model_copy overrides.
        if self._adapter_registry is None or self._adapter_registry.allowlist != self.adapter_plugins:
            self._adapter_registry = load_adapter_registry(self.adapter_plugins)
        return self._adapter_registry

    @model_validator(mode="after")
    def configure_postgres(self) -> "Settings":
        if self.worker_concurrency is not None and "http_slots" not in self.model_fields_set:
            self.http_slots = self.worker_concurrency
        if self.database_pool_min_size > self.database_pool_max_size:
            raise ValueError("EXTRIO_DATABASE_POOL_MIN_SIZE must not exceed EXTRIO_DATABASE_POOL_MAX_SIZE")
        if not self.database_from_pg_env:
            return self
        if self.database_url:
            raise ValueError("Use either EXTRIO_DATABASE_URL or EXTRIO_DATABASE_FROM_PG_ENV")
        fields = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD")
        if any(not os.environ.get(field) for field in fields):
            raise ValueError("PostgreSQL configuration requires all five PG environment fields")
        port = os.environ["PGPORT"]
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError("PGPORT must be a valid TCP port")
        host = os.environ["PGHOST"]
        if any(character in host for character in "/@?#"):
            raise ValueError("PGHOST must be a hostname or IP address")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        user, password, database = (quote(os.environ[field], safe="") for field in ("PGUSER", "PGPASSWORD", "PGDATABASE"))
        self.database_url = f"postgresql://{user}:{password}@{host}:{port}/{database}"
        return self

    def validate_worker_pool(self, network=None) -> None:
        # Job execution and renewal can overlap. Reserve capacity for the
        # heartbeat, claiming, outbox and analytics even at peak concurrency.
        total = (network.httpSlots + network.browserSlots + network.aiSlots if network
                 else self.http_slots + self.browser_slots + self.ai_slots)
        minimum = 2 * total + 4
        if self.database_pool_max_size < minimum:
            raise ValueError(
                f"EXTRIO_DATABASE_POOL_MAX_SIZE must be at least {minimum} for "
                f"{total} worker slots"
            )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def resolve_paths(self, project_dir: Path) -> "Settings":
        updates: dict[str, Path] = {}
        for field in ("database_path", "artifact_path", "signing_private_key_path", "credential_encryption_key_path"):
            value = getattr(self, field)
            updates[field] = value if value.is_absolute() else (project_dir / value).resolve()
        if self.contracts_path is not None:
            updates["contracts_path"] = (
                self.contracts_path
                if self.contracts_path.is_absolute()
                else (project_dir / self.contracts_path).resolve()
            )
        else:
            bundled_contracts = Path(__file__).resolve().parent / "contracts_data"
            repo_contracts = project_dir.parent / "docs" / "contracts"
            updates["contracts_path"] = bundled_contracts if bundled_contracts.is_dir() else repo_contracts
        return self.model_copy(update=updates)


_startup_settings: Settings | None = None


def configure_process(settings: Settings) -> None:
    """Install a CLI-owned profile before importing any API or worker services."""
    global _startup_settings
    if _startup_settings is not None or get_settings.cache_info().currsize:
        raise RuntimeError("Extrio settings already loaded. Start quickstart in a fresh process.")
    _startup_settings = settings


@lru_cache
def get_settings() -> Settings:
    project_dir = Path(__file__).resolve().parents[2]
    return (_startup_settings or Settings()).resolve_paths(project_dir)
