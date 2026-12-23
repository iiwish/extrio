import asyncio

import httpx
from fastapi import APIRouter, Request, Response

from extrio import ops_alerts as alerts
from extrio.delivery import DELIVERY_TIMEOUT_SECONDS
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, platform_error, read_contract_body, request_audit
from extrio.source_network import SourceNetworkError
from extrio.store import utc_now

router = APIRouter(prefix="/api/v1/ops-alerts")


def missing(request):
    return platform_error(request, "OPS_ALERT_NOT_FOUND", "运维告警渠道不存在", 404)


@router.get("")
def list_channels():
    store = deps.services.store
    with store.connect() as conn:
        return {"items": [alerts.view(store, row) for row in conn.execute("SELECT * FROM ops_alert_channels ORDER BY created_at,id")]}


async def change(request, action, raw_body, key=None):
    body, error = read_contract_body(request, raw_body, required=set(), optional=set(alerts.Channel.model_fields))
    if error:
        return error
    services = deps.services
    try:
        if not body:
            raise ValueError("empty mutation")
        if action == "create":
            # Reject invalid configurations before performing any DNS lookup.
            alerts.Channel.model_validate(body)
        if "url" in body:
            async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
                await alerts.target(body["url"])
        result = await asyncio.to_thread(
            alerts.change, services.store, services.credential_cipher, request_audit(request), action, body, key
        )
    except (TimeoutError, SourceNetworkError, ValueError, httpx.InvalidURL):
        return platform_error(request, "VALIDATION_FAILED", "渠道配置无效或目标不是公网地址", 422)
    return result or missing(request)


@router.post("", status_code=201)
async def create_channel(request: Request, raw_body: RequestBody):
    return await change(request, "create", raw_body)


@router.patch("/{channel_id}")
async def update_channel(channel_id: str, request: Request, raw_body: RequestBody):
    return await change(request, "update", raw_body, channel_id)


@router.delete("/{channel_id}", status_code=204)
def delete_channel(channel_id: str, request: Request):
    if not alerts.change(deps.services.store, deps.services.credential_cipher, request_audit(request), "delete", {}, channel_id):
        return missing(request)
    return Response(status_code=204)


def _load(key):
    with deps.services.store.connect() as conn:
        return alerts.load(conn, key)


@router.post("/{channel_id}/test")
async def test_channel(channel_id: str, request: Request):
    row = await asyncio.to_thread(_load, channel_id)
    if not row:
        return missing(request)
    delivery = dict(row, channel_id=channel_id, event_type="test", dedup_key=channel_id, pending_at=utc_now())
    return await alerts.deliver(deps.services.store, deps.services.credential_cipher, delivery, request_audit(request))
