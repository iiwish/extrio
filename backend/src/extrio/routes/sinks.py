import uuid
from typing import Any
from urllib.parse import urlparse

import psycopg
from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse

from extrio import authz, delivery_targets, storage_sinks
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, enforce, platform_error, read_contract_body, replay, request_audit, require_idempotency
from extrio.store import (
    IdempotencyConflict,
    Store,
)

router = APIRouter()
BINDING = {"deliveryTargetId", "tableName", "schemaName"}


def sink_view(sink: dict[str, Any]) -> dict[str, Any]:
    """API projection of a stored sink; the secret itself never leaves the store."""
    return {
        **{key: sink[key] for key in BINDING if key in sink},
        "id": sink["id"],
        "collectorId": sink["collectorId"],
        "type": sink["type"],
        "url": sink["url"],
        "enabled": bool(sink["enabled"]),
        "version": int(sink["version"]),
        "credentialConfigured": bool(sink["secretConfigured"]),
        "createdAt": sink["createdAt"],
        "updatedAt": sink["updatedAt"],
    }


def delivery_view(delivery: dict[str, Any]) -> dict[str, Any]:
    """API projection of a delivery; synthetic sink-test deliveries carry kind=test."""
    view = {key: value for key, value in delivery.items() if key != "secretEncrypted"}
    if str(view.get("itemEventId", "")).startswith("test_"):
        view["kind"] = "test"
    return view


def sink_url_error(value: Any) -> str | None:
    """Return a stable rejection message when the sink URL is not a plain http(s) URL."""
    if not isinstance(value, str) or not value.strip():
        return "Sink URL 不能为空"
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "Sink URL 仅支持 HTTP 或 HTTPS"
    if parsed.username or parsed.password:
        return "Sink URL 不能嵌入用户名或密码"
    return None


def validate_sink_target(request, db, kind, body, current=None):
    current = current or {}
    if current and body.keys() == {"enabled"} and body["enabled"] is False and kind != "webhook":
        return None
    if BINDING.intersection(body) or current.get("deliveryTargetId"):
        try:
            target_id = body.get("deliveryTargetId", current.get("deliveryTargetId"))
            if (kind not in {"postgres_sink", "mysql_sink"} or "url" in body or "secret" in body
                    or not isinstance(target_id, str) or not target_id or "\x00" in target_id):
                raise ValueError
            delivery_targets.identifier(body.get("tableName", current.get("tableName")))
            schema = body.get("schemaName", current.get("schemaName", ""))
            if schema != "":
                if kind != "postgres_sink":
                    raise ValueError
                delivery_targets.identifier(schema)
            row = delivery_targets.load(db, target_id, lock=True)
            delivery_targets.validate_binding(row, kind)
            return None
        except ValueError:
            return platform_error(request, "VALIDATION_FAILED", "业务库目标或表名无效", 422, pointer="/deliveryTargetId")
    url = body.get("url", current.get("url"))
    if kind == "webhook":
        if url_error := sink_url_error(url):
            return platform_error(request, "INVALID_URL", url_error, 400, pointer="/url")
        return None
    try:
        storage_sinks.validate(kind, url, body.get("secret"), existing=bool(current))
    except (ValueError, OSError, psycopg.Error):
        return platform_error(request, "VALIDATION_FAILED", "存储目标、授权范围或凭据无效", 422, pointer="/url")


def sink_url(body, current=None):
    current = current or {}
    if body.get("deliveryTargetId") or current.get("deliveryTargetId"):
        schema = body.get("schemaName", current.get("schemaName", ""))
        table = body.get("tableName", current.get("tableName"))
        return f"{schema}.{table}" if schema else table
    return body["url"].strip() if "url" in body else None


def sink_not_found(request: Request) -> JSONResponse:
    return platform_error(request, "SINK_NOT_FOUND", "Sink 不存在", 404)


def get_collector_sink(db: Store, collector_id: str, sink_id: str) -> dict[str, Any] | None:
    sink = db.get_sink(sink_id)
    if sink is None or sink["collectorId"] != collector_id:
        return None
    return sink


@router.get("/api/v1/collectors/{collector_id}/sinks")
def list_sinks(collector_id: str, request: Request):
    if deps.services.store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    sinks = [sink_view(sink) for sink in deps.services.store.list_sinks_for_collector(collector_id)]
    return {"items": sinks, "page": {"nextCursor": None}}


@router.post("/api/v1/collectors/{collector_id}/sinks", status_code=201)
def create_sink(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required=set(), optional=BINDING | {"url", "type", "secret", "enabled"})
    if body_error:
        return body_error
    if "url" not in body and "deliveryTargetId" not in body:
        return platform_error(request, "VALIDATION_FAILED", "请提供 URL 或业务库目标", 422, pointer="/url")
    sink_type = str(body.get("type") or "webhook")
    bind = sink_type in {"postgres_sink", "mysql_sink"} and "deliveryTargetId" in body
    enforce(request, "sink.bind" if bind else authz.sink_action(sink_type, edit=True))
    with deps.services.store.command(collector_id) as db:
        scope = f"POST:/collectors/{collector_id}/sinks"
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        if error := validate_sink_target(request, db, sink_type, body):
            return error
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            return platform_error(request, "VALIDATION_FAILED", "enabled 必须是布尔值", 422, pointer="/enabled")
        secret = body.get("secret")
        if secret is not None and (not isinstance(secret, str) or not secret.strip()):
            return platform_error(request, "VALIDATION_FAILED", "secret 必须是非空字符串", 422, pointer="/secret")
        sink = db.create_sink(
            collector_id,
            cipher=deps.services.credential_cipher,
            url=sink_url(body),
            delivery_target_id=body.get("deliveryTargetId"),
            secret=secret,
            enabled=enabled,
            sink_type=sink_type,
        )
        value = sink_view(sink)
        db.record(scope, idempotency_key, body, 201, value)
        return value


@router.put("/api/v1/collectors/{collector_id}/sinks/{sink_id}")
def update_sink(
    collector_id: str,
    sink_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required=set(), optional=BINDING | {"url", "secret", "enabled"})
    if body_error:
        return body_error
    with deps.services.store.command(collector_id) as db:
        current = get_collector_sink(db, collector_id, sink_id)
        if current is None:
            return sink_not_found(request)
        enforce(request, "sink.bind" if current.get("deliveryTargetId") else authz.sink_action(current["type"], edit=True))
        scope = f"PUT:/collectors/{collector_id}/sinks/{sink_id}"
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        if error := validate_sink_target(request, db, current["type"], body, current):
            return error
        url = sink_url(body, current)
        enabled = body.get("enabled") if "enabled" in body else None
        if enabled is not None and not isinstance(enabled, bool):
            return platform_error(request, "VALIDATION_FAILED", "enabled 必须是布尔值", 422, pointer="/enabled")
        secret = body.get("secret") if "secret" in body else None
        if secret is not None and (not isinstance(secret, str) or not secret.strip()):
            return platform_error(request, "VALIDATION_FAILED", "secret 必须是非空字符串", 422, pointer="/secret")
        updated = db.update_sink(
            sink_id, cipher=deps.services.credential_cipher, url=url, secret=secret, enabled=enabled,
            delivery_target_id=body.get("deliveryTargetId"),
        )
        value = sink_view(updated)
        db.record(scope, idempotency_key, body, 200, value)
        return value


@router.delete("/api/v1/collectors/{collector_id}/sinks/{sink_id}", status_code=204)
def delete_sink(
    collector_id: str,
    sink_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"collectorId": collector_id, "sinkId": sink_id}
    scope = f"DELETE:/collectors/{collector_id}/sinks/{sink_id}"
    with deps.services.store.command(collector_id) as db:
        current = get_collector_sink(db, collector_id, sink_id)
        kind = current["type"] if current else db.deleted_sink_type(scope, idempotency_key)
        if kind is None:
            return sink_not_found(request)
        enforce(request, authz.sink_action(kind))
        try:
            replayed = db.idempotency_replay(scope, idempotency_key, body)
        except IdempotencyConflict:
            return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
        if replayed is not None:
            return Response(status_code=204, headers={"Idempotency-Replayed": "true"})
        if current is None:
            return sink_not_found(request)
        db.delete_sink(sink_id)
        db.record(scope, idempotency_key, body, 204, {"type": kind})
        return Response(status_code=204)


@router.post("/api/v1/collectors/{collector_id}/sinks/{sink_id}/test", status_code=202)
def test_sink(
    collector_id: str,
    sink_id: str,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"collectorId": collector_id, "sinkId": sink_id}
    scope = f"POST:/collectors/{collector_id}/sinks/{sink_id}/test"
    with deps.services.store.command(collector_id) as db:
        current = get_collector_sink(db, collector_id, sink_id)
        if current is None:
            return sink_not_found(request)
        enforce(request, authz.sink_action(current["type"]))
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        delivery = db.enqueue_delivery(
            collector_id=collector_id,
            sink_id=sink_id,
            item_event_id=f"test_{uuid.uuid4().hex}",
        )
        value = delivery_view(delivery)
        response.headers["Location"] = f"/api/v1/deliveries/{delivery['id']}"
        db.record(scope, idempotency_key, body, 202, value)
        return value


@router.get("/api/v1/collectors/{collector_id}/deliveries")
def list_deliveries(collector_id: str, request: Request):
    if deps.services.store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    deliveries = deps.services.store.list_deliveries_for_collector(collector_id, allowed_ids=request.state.allowed_ids)
    attempts = deps.services.store.latest_delivery_attempts([d["id"] for d in deliveries])
    items = [{**delivery_view(d), "latestAttempt": attempts.get(d["id"])} for d in deliveries]
    return {"items": items, "page": {"nextCursor": None}}


@router.get("/api/v1/deliveries/{delivery_id}")
def get_delivery(delivery_id: str, request: Request):
    delivery = deps.services.store.get_delivery(delivery_id)
    if delivery is None:
        return platform_error(request, "DELIVERY_NOT_FOUND", "Delivery 不存在", 404)
    return {**delivery_view(delivery), "attempts": deps.services.store.list_delivery_attempts(delivery_id)}


@router.post("/api/v1/deliveries/{delivery_id}/redeliver")
def redeliver_delivery(
    delivery_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"deliveryId": delivery_id}
    scope = f"POST:/deliveries/{delivery_id}/redeliver"
    with deps.services.store.command() as db:
        delivery = db.get_delivery(delivery_id)
        if delivery is None:
            return platform_error(request, "DELIVERY_NOT_FOUND", "Delivery 不存在", 404)
        sink = get_collector_sink(db, delivery["collectorId"], delivery["sinkId"])
        if sink is None:
            return sink_not_found(request)
        enforce(request, authz.sink_action(sink["type"], event=delivery["itemEventId"]))
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        try:
            redelivered = db.redeliver_delivery(delivery_id, audit=request_audit(request))
        except ValueError:
            return platform_error(request, "DELIVERY_IN_FLIGHT", "Delivery 正在投递中，请等待租约过期后再重试", 409)
        value = delivery_view(redelivered)
        db.record(scope, idempotency_key, body, 200, value)
        return value
