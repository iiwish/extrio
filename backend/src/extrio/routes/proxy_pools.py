import json

from fastapi import APIRouter, Request, Response

from extrio import proxy_pools as pools
from extrio.network_controls import NetworkError, NetworkSettings, settings_for
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, request_audit

router = APIRouter(prefix="/api/v1")


def body(raw):
    try:
        value = json.loads(raw)
    except ValueError:
        raise NetworkError() from None
    if not isinstance(value, dict) or not value:
        raise NetworkError()
    return value


def audit(conn, request, kind, key):
    actor = request_audit(request)
    deps.services.store._append_audit_event(
        conn,
        tenant_id=actor["tenantId"],
        target_type=kind,
        target_id=key,
        audit={**actor, "action": f"{kind}.{request.method.lower()}"},
        before_digest=None,
        after_digest=None,
    )


@router.get("/settings/network")
def get_network():
    return settings_for(deps.services.store, deps.services.settings)


@router.put("/settings/network")
def set_network(request: Request, raw: RequestBody):
    value = pools.parse(NetworkSettings, body(raw))
    if deps.services.store.dialect.name == "postgresql":
        try:
            deps.services.settings.validate_worker_pool(value)
        except ValueError:
            raise NetworkError("NETWORK_DATABASE_CAPACITY") from None
    with deps.services.store.transaction() as conn:
        conn.execute(
            """INSERT INTO platform_network_settings(id,http_slots,browser_slots,ai_slots,
                     default_host_max_concurrency,default_host_max_rps) VALUES(1,?,?,?,?,?)
                     ON CONFLICT(id) DO UPDATE SET http_slots=excluded.http_slots,browser_slots=excluded.browser_slots,
                     ai_slots=excluded.ai_slots,default_host_max_concurrency=excluded.default_host_max_concurrency,
                     default_host_max_rps=excluded.default_host_max_rps""",
            (value.httpSlots, value.browserSlots, value.aiSlots, value.defaultHostMaxConcurrency, value.defaultHostMaxRps),
        )
        audit(conn, request, "network_settings", "1")
    return value


@router.get("/proxy-pools")
def list_pools():
    with deps.services.store.connect() as conn:
        return {"items": pools.inventory(conn)}


def write_pool(request, raw, key=None):
    with deps.services.store.transaction() as conn:
        result = pools.change_pool(deps.services.store, conn, body(raw), key)
        audit(conn, request, "proxy_pool", result["id"])
        return result


@router.post("/proxy-pools", status_code=201)
def create_pool(request: Request, raw: RequestBody):
    return write_pool(request, raw)


@router.patch("/proxy-pools/{pool_id}")
def patch_pool(request: Request, pool_id: str, raw: RequestBody):
    return write_pool(request, raw, pool_id)


def remove(request, table, key, **references):
    store = deps.services.store
    with store.transaction() as conn:
        pools.lookup(conn, table, key, store)
        pools.guard_references(store, conn, **references)
        conn.execute(f"DELETE FROM {table} WHERE id=?", (key,))
        audit(conn, request, table[:-1], key)
    return Response(status_code=204)


@router.delete("/proxy-pools/{pool_id}", status_code=204)
def delete_pool(request: Request, pool_id: str):
    return remove(request, "proxy_pools", pool_id, pool_id=pool_id)


def write_endpoint(request, raw, **keys):
    with deps.services.store.transaction() as conn:
        result = pools.change_endpoint(deps.services, conn, body(raw), **keys)
        audit(conn, request, "proxy_endpoint", result["id"])
        return result


@router.post("/proxy-pools/{pool_id}/endpoints", status_code=201)
def create_endpoint(request: Request, pool_id: str, raw: RequestBody):
    return write_endpoint(request, raw, pool_id=pool_id)


@router.patch("/proxy-endpoints/{endpoint_id}")
def patch_endpoint(request: Request, endpoint_id: str, raw: RequestBody):
    return write_endpoint(request, raw, endpoint_id=endpoint_id)


@router.delete("/proxy-endpoints/{endpoint_id}", status_code=204)
def delete_endpoint(request: Request, endpoint_id: str):
    return remove(request, "proxy_endpoints", endpoint_id, endpoint_id=endpoint_id)


@router.post("/proxy-endpoints/{endpoint_id}/test")
def test_endpoint(endpoint_id: str):
    return pools.probe_endpoint(deps.services.store, deps.services.settings, endpoint_id)
