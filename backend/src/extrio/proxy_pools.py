"""Proxy inventory, address pinning and transport health. Never serialize inventory rows directly."""

import ipaddress
import json
import re
import socket
import ssl
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import Field, SecretStr, ValidationError

from extrio import alert_queue
from extrio.network_controls import Concurrency, NetworkError, Rate, StrictModel, address_blocked
from extrio.store import utc_now


class Pool(StrictModel):
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    mode: Literal["tunnel", "static_pool"]
    enabled: bool = True
    defaultRpsPerEgress: Rate = 2.0
    maxConcurrencyPerEgress: Concurrency = 2
    stickyTtlSeconds: int = Field(300, ge=0, le=86400)


class Auth(StrictModel):
    username: SecretStr = Field(min_length=1, max_length=255)
    password: SecretStr = Field(min_length=1, max_length=255)


class Endpoint(StrictModel):
    scheme: Literal["http", "https", "socks5"]
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    regionTag: str | None = Field(None, max_length=64)
    enabled: bool = True
    auth: Auth | None = None


def parse(model, data):
    try:
        return model.model_validate(data)
    except ValidationError:
        raise NetworkError() from None


def address(host, port, allowlist):
    # Resolve again on use and connect to this exact IP, even with a DNS name.
    if not re.fullmatch(r"[a-zA-Z0-9.:-]+", host):
        raise NetworkError("PROXY_ADDRESS_BLOCKED")
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(row[4][0]) for row in records]
    except (OSError, ValueError, OverflowError):
        raise NetworkError("PROXY_ADDRESS_BLOCKED") from None
    allowed = {name.strip().lower() for name in allowlist.split(",")}
    for ip in addresses:
        if address_blocked(ip) and host.lower() not in allowed and str(ip) not in allowed:
            raise NetworkError("PROXY_ADDRESS_BLOCKED")
    if not addresses:
        raise NetworkError("PROXY_ADDRESS_BLOCKED")
    return str(addresses[0])


def endpoint_view(row):
    return dict(
        id=row["id"],
        poolId=row["pool_id"],
        scheme=row["scheme"],
        host=row["host"],
        port=row["port"],
        regionTag=row["region_tag"],
        hasAuth=bool(row["auth_encrypted"]),
        state=row["state"],
        cooldownUntil=row["cooldown_until"],
        consecutiveTransportErrors=row["consecutive_transport_errors"],
        lastCheckedAt=row["last_checked_at"],
        lastErrorCode=row["last_error_code"],
        createdAt=row["created_at"],
        updatedAt=row["updated_at"],
    )


def pool_view(row, endpoints):
    return dict(
        id=row["id"],
        name=row["name"],
        mode=row["mode"],
        enabled=bool(row["enabled"]),
        defaultRpsPerEgress=row["default_rps_per_egress"],
        maxConcurrencyPerEgress=row["max_concurrency_per_egress"],
        stickyTtlSeconds=row["sticky_ttl_seconds"],
        createdAt=row["created_at"],
        updatedAt=row["updated_at"],
        endpoints=endpoints,
    )


def inventory(conn):
    endpoints = {}
    for row in conn.execute("SELECT * FROM proxy_endpoints ORDER BY id").fetchall():
        endpoints.setdefault(row["pool_id"], []).append(endpoint_view(row))
    return [pool_view(row, endpoints.get(row["id"], [])) for row in conn.execute("SELECT * FROM proxy_pools ORDER BY id").fetchall()]


def lookup(conn, table, key, store=None):
    lock = " FOR UPDATE" if store and store.dialect.name == "postgresql" else ""
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?" + lock, (key,)).fetchone()
    if not row:
        raise NetworkError("PROXY_NOT_FOUND", 404)
    return dict(row)


def guard_references(store, conn, *, pool_id=None, endpoint_id=None):
    endpoint = store.dialect.json_extract_text("egress_policy_json", "endpointId")
    pool = store.dialect.json_extract_text("egress_policy_json", "poolId")
    where = f"({pool}=? OR {endpoint} IN (SELECT id FROM proxy_endpoints WHERE pool_id=?))" if pool_id else f"{endpoint}=?"
    if conn.execute(
        f"SELECT 1 FROM collectors WHERE id NOT IN (SELECT id FROM deleted_collectors) AND {where} LIMIT 1",
        (pool_id, pool_id) if pool_id else (endpoint_id,),
    ).fetchone():
        raise NetworkError("PROXY_IN_USE", 409)


def change_pool(store, conn, data, pool_id=None):
    existing = {}
    if pool_id is not None:
        row = lookup(conn, "proxy_pools", pool_id, store)
        existing = {k: v for k, v in pool_view(row, []).items() if k in Pool.model_fields}
        if "mode" in data and data["mode"] != row["mode"]:
            guard_references(store, conn, pool_id=pool_id)
    pool = parse(Pool, existing | data)
    now = utc_now()
    values = (
        pool.name,
        pool.mode,
        store.dialect.bool_param(pool.enabled),
        pool.defaultRpsPerEgress,
        pool.maxConcurrencyPerEgress,
        pool.stickyTtlSeconds,
        now,
    )
    if pool_id is None:
        pool_id = "pool_" + uuid.uuid4().hex
        conn.execute(
            """INSERT INTO proxy_pools(name,mode,enabled,default_rps_per_egress,max_concurrency_per_egress,
                      sticky_ttl_seconds,updated_at,created_at,id) VALUES(?,?,?,?,?,?,?,?,?)""",
            (*values, now, pool_id),
        )
    else:
        conn.execute(
            """UPDATE proxy_pools SET name=?, mode=?, enabled=?, default_rps_per_egress=?, max_concurrency_per_egress=?,
                      sticky_ttl_seconds=?, updated_at=? WHERE id=?""",
            (*values, pool_id),
        )
    nodes = conn.execute("SELECT * FROM proxy_endpoints WHERE pool_id=? ORDER BY id", (pool_id,)).fetchall()
    return pool_view(lookup(conn, "proxy_pools", pool_id), [endpoint_view(row) for row in nodes])


def change_endpoint(services, conn, data, *, pool_id=None, endpoint_id=None):
    store = services.store
    existing = {}
    encrypted = None
    if endpoint_id is not None:
        row = lookup(conn, "proxy_endpoints", endpoint_id, store)
        existing = {k: v for k, v in endpoint_view(row).items() if k in Endpoint.model_fields}
        existing["enabled"] = row["state"] != "disabled"
        encrypted = row["auth_encrypted"]
    else:
        lookup(conn, "proxy_pools", pool_id, store)
    node = parse(Endpoint, existing | data)
    address(node.host, node.port, services.settings.proxy_host_allowlist)
    moved = any(existing.get(k) != getattr(node, k) for k in ("host", "port", "scheme"))
    if moved and encrypted and "auth" not in data:
        raise NetworkError("PROXY_AUTH_REQUIRED")
    if "auth" in data:
        encrypted = None
        if node.auth:
            secret = {k: v.get_secret_value() for k, v in node.auth}
            if ":" in secret["username"] or not all(re.fullmatch("[ -~]+", value) for value in secret.values()):
                raise NetworkError()
            encrypted = services.credential_cipher.encrypt(json.dumps(secret))
    now = utc_now()
    reset = moved or "auth" in data or existing.get("enabled") != node.enabled
    state = "healthy" if node.enabled else "disabled"
    values = (node.scheme, node.host, node.port, node.regionTag, encrypted, now)
    if endpoint_id is None:
        endpoint_id = "endpoint_" + uuid.uuid4().hex
        conn.execute(
            """INSERT INTO proxy_endpoints(scheme,host,port,region_tag,auth_encrypted,updated_at,state,created_at,pool_id,id)
                      VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (*values, state, now, pool_id, endpoint_id),
        )
    else:
        conn.execute(
            """UPDATE proxy_endpoints SET scheme=?,host=?,port=?,region_tag=?,auth_encrypted=?,updated_at=? WHERE id=?""",
            (*values, endpoint_id),
        )
        if reset:
            conn.execute(
                """UPDATE proxy_endpoints SET state=?,consecutive_transport_errors=0,cooldown_until=NULL,
                         last_checked_at=NULL,last_error_code=NULL WHERE id=?""",
                (state, endpoint_id),
            )
    return endpoint_view(lookup(conn, "proxy_endpoints", endpoint_id))


def record_health(store, node, error=None, *, probe=False):
    with store.transaction() as conn:
        # Serialize failures in pool-before-endpoint order, matching cascading pool deletion.
        pool = lookup(conn, "proxy_pools", node["pool_id"], store) if error else None
        current = lookup(conn, "proxy_endpoints", node["id"], store)
        if current["state"] == "disabled" or current["updated_at"] != node["updated_at"] or (current["state"] == "tripped" and not probe):
            return endpoint_view(current)
        count = current["consecutive_transport_errors"] + 1 if error else 0
        state = "tripped" if count >= 3 else "degraded" if error else "healthy"
        newly_tripped = state == "tripped" and current["state"] != "tripped"
        until = (datetime.now(UTC) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z") if count >= 3 else None
        conn.execute(
            """UPDATE proxy_endpoints SET consecutive_transport_errors=?, state=?, cooldown_until=?,
                     last_error_code=?, last_checked_at=? WHERE id=?""",
            (count, state, until, error, utc_now(), node["id"]),
        )
        if newly_tripped and pool and pool["enabled"] and not conn.execute(
            "SELECT 1 FROM proxy_endpoints WHERE pool_id=? AND state NOT IN ('disabled','tripped') LIMIT 1", (pool["id"],)
        ).fetchone():
            alert_queue.enqueue(store, conn, "proxy_pool_tripped", pool["id"])
        return endpoint_view(lookup(conn, "proxy_endpoints", node["id"]))


def probe_endpoint(store, settings, key):
    with store.connect() as conn:
        node = lookup(conn, "proxy_endpoints", key)
        pool = lookup(conn, "proxy_pools", node["pool_id"])
    if not pool["enabled"] or node["state"] == "disabled":
        raise NetworkError("PROXY_UNAVAILABLE", 409)
    # TCP/TLS only. No destination, source credentials or third-party probe service.
    error = None
    try:
        ip = address(node["host"], node["port"], settings.proxy_host_allowlist)
        with socket.create_connection((ip, node["port"]), timeout=3) as sock:
            if node["scheme"] == "https":
                with ssl.create_default_context().wrap_socket(sock, server_hostname=node["host"]):
                    pass
    except (OSError, NetworkError):
        error = "PROXY_CONNECT_FAILED"
    return record_health(store, node, error, probe=True)


def due_probes(store):
    cutoff = (datetime.now(UTC) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    with store.connect() as conn:
        return [
            row["id"]
            for row in conn.execute(
                """SELECT e.id FROM proxy_endpoints e JOIN proxy_pools p ON e.pool_id=p.id
            WHERE p.enabled AND e.state!='disabled' AND (e.cooldown_until IS NULL OR e.cooldown_until<=?)
            AND (e.last_checked_at IS NULL OR e.last_checked_at<=?)""",
                (utc_now(), cutoff),
            ).fetchall()
        ]
