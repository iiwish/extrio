"""Operational source routing. These values never enter a GatherSpec or compiler input."""

import hashlib
import time
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from extrio import access_profiles
from extrio.config import get_settings


def address_blocked(ip: IPv4Address | IPv6Address) -> bool:
    return not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, "is_site_local", False)


class NetworkError(Exception):
    def __init__(self, code="NETWORK_CONFIG_INVALID", status=422):
        self.code = code
        self.status = status
        super().__init__(code)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True)


Concurrency = Annotated[int, Field(ge=1, le=32)]
Rate = Annotated[float, Field(gt=0, le=32)]


class NetworkSettings(StrictModel):
    httpSlots: Concurrency
    browserSlots: int = Field(ge=1, le=8)
    aiSlots: int = Field(ge=1, le=16)
    defaultHostMaxConcurrency: Concurrency
    defaultHostMaxRps: Rate


def settings_for(store, settings=None, connection=None):
    if connection is None:
        with store.connect() as conn:
            return settings_for(store, settings, conn)
    row = connection.execute("SELECT * FROM platform_network_settings WHERE id=1").fetchone()
    settings = settings or get_settings()
    return NetworkSettings(
        httpSlots=row["http_slots"] if row else settings.http_slots,
        browserSlots=row["browser_slots"] if row else settings.browser_slots,
        aiSlots=row["ai_slots"] if row else settings.ai_slots,
        defaultHostMaxConcurrency=row["default_host_max_concurrency"] if row else settings.default_host_max_concurrency,
        defaultHostMaxRps=row["default_host_max_rps"] if row else settings.default_host_max_rps,
    )


class Direct(StrictModel):
    mode: Literal["direct"]


class PoolRoute(StrictModel):
    mode: Literal["pool"]
    poolId: str = Field(min_length=1, max_length=128)


class EndpointRoute(StrictModel):
    mode: Literal["endpoint"]
    endpointId: str = Field(min_length=1, max_length=128)


POLICY = TypeAdapter(Direct | PoolRoute | EndpointRoute)
ROUTING_KEYS = {"egressPolicy", "rateLimitOverride"}


class Override(StrictModel):
    maxConcurrency: Concurrency | None = None
    requestsPerSecond: Rate | None = None


def routing(store, conn, collector_id):
    row = conn.execute("SELECT egress_policy_json,rate_limit_override_json FROM collectors WHERE id=?", (collector_id,)).fetchone()
    if not row:
        raise NetworkError("COLLECTOR_NOT_FOUND", 404)
    decode = store.dialect.decode_json
    return {
        "egressPolicy": decode(row["egress_policy_json"]),
        "rateLimitOverride": decode(row["rate_limit_override_json"]) if row["rate_limit_override_json"] else None,
    }


def resolve_route(store, conn, policy, authenticated, *, for_write=False):
    try:
        route = POLICY.validate_python(policy)
    except ValidationError:
        raise NetworkError() from None
    if isinstance(route, Direct):
        return []
    by_pool = isinstance(route, PoolRoute)
    if authenticated and by_pool:
        raise NetworkError("ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT")
    query = """SELECT e.*, p.mode, p.enabled, p.default_rps_per_egress, p.max_concurrency_per_egress, p.sticky_ttl_seconds
               FROM proxy_endpoints e JOIN proxy_pools p ON e.pool_id=p.id WHERE """
    query += "p.id=?" if by_pool else "e.id=?"
    if for_write and store.dialect.name == "postgresql":
        query += " FOR SHARE"
    rows = conn.execute(query, (route.poolId if by_pool else route.endpointId,)).fetchall()
    if authenticated and rows and rows[0]["mode"] != "static_pool":
        raise NetworkError("ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT")
    available = [dict(row) for row in rows if row["enabled"] and row["state"] in ("healthy", "degraded")]
    if not available:
        raise NetworkError("PROXY_UNAVAILABLE", 409)
    return available


def validate_override(override):
    if override is not None:
        try:
            parsed = Override.model_validate(override).model_dump(exclude_none=True)
        except ValidationError:
            raise NetworkError() from None
        if not parsed or parsed != override:
            raise NetworkError()


def save_routing(store, conn, source, body):
    config = routing(store, conn, source["id"])
    config.update({k: body[k] for k in ROUTING_KEYS if k in body})
    policy, override = config["egressPolicy"], config["rateLimitOverride"]
    resolve_route(store, conn, policy, bool(access_profiles.collector_ref(source)), for_write=True)
    validate_override(override)
    encode = store.dialect.json_param
    conn.execute(
        "UPDATE collectors SET egress_policy_json=?,rate_limit_override_json=? WHERE id=?",
        (encode(policy), encode(override) if override else None, source["id"]),
    )
    return config


def plan(store, collector_id, authenticated, connection=None):
    if connection is None:
        with store.connect() as conn:
            return plan(store, collector_id, authenticated, conn)
    config = routing(store, connection, collector_id)
    policy = config["egressPolicy"]
    rows = resolve_route(store, connection, policy, authenticated)
    if rows:
        ttl = rows[0]["sticky_ttl_seconds"]
        epoch = int(time.time() / ttl) if ttl else time.time_ns()
        rows.sort(key=lambda row: (row["state"] != "healthy", hashlib.sha256(f"{collector_id}:{epoch}:{row['id']}".encode()).digest()))
    return config, rows


def summary(mode, endpoint=None):
    if not endpoint:
        return {"mode": "direct"}
    return {"mode": mode, "poolId": endpoint["pool_id"], "endpointId": endpoint["id"], "regionTag": endpoint["region_tag"]}
