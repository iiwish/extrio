import json
import uuid
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from extrio import authz
from extrio.routes import dependencies as deps
from extrio.store import (
    IdempotencyConflict,
    Store,
)

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out"}


def platform_error(
    request: Request,
    code: str,
    message: str,
    status_code: int,
    *,
    pointer: str | None = None,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:16]}")
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "requestId": request_id,
                 "retryable": retryable, "pointer": pointer, "details": details or {}},
        headers={"X-Request-ID": request_id},
    )


def page(items: list[dict[str, Any]], limit: int = 50) -> dict[str, Any]:
    return {"items": items[:limit], "page": {"nextCursor": None}}


def require_idempotency(request: Request, key: str | None) -> JSONResponse | None:
    if not key or not 16 <= len(key) <= 128:
        return platform_error(request, "IDEMPOTENCY_KEY_REQUIRED", "缺少有效的 Idempotency-Key", 400, pointer="/headers/Idempotency-Key")
    return None


def replay(scope: str, key: str, body: Any, request: Request, *, db: Store) -> JSONResponse | None:
    try:
        result = db.idempotency_replay(scope, key, body)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
    if result is None:
        return None
    status, value = result
    return JSONResponse(value, status_code=status, headers={"X-Request-ID": request.state.request_id, "Idempotency-Replayed": "true"})


async def request_body(request: Request) -> bytes:
    return await request.body()


# Receive asynchronously, then parse and execute the whole contract in FastAPI's thread pool.
RequestBody = Annotated[bytes, Depends(request_body)]


def read_contract_body(
    request: Request,
    raw_body: bytes,
    *,
    required: set[str],
    optional: set[str] | None = None,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        body = json.loads(raw_body)
    except Exception:  # noqa: BLE001
        return None, platform_error(request, "VALIDATION_FAILED", "请求体必须是有效 JSON 对象", 422, pointer="/")
    fields = set(body) if isinstance(body, dict) else set()
    allowed = required | (optional or set())
    if not isinstance(body, dict) or not required.issubset(fields) or not fields.issubset(allowed):
        return None, platform_error(request, "VALIDATION_FAILED", "请求字段与 API 合同不一致", 422, pointer="/")
    return body, None


class AccessDenied(Exception):
    def __init__(self, code="FORBIDDEN"):
        self.code = code


def enforce(request, action, resource=None):
    decision = authz.authorize(request.state.auth_user, action, resource)
    if not decision.allowed:
        request.state.denied_policy = authz.POLICIES.get(action)
        raise AccessDenied(decision.code)


def check_owner(request, collection_id, **attributes):
    enforce(request, request.state.action, {"collectionId": collection_id, **attributes})


class AuthRequired(Exception):
    """Raised by role guards when no session user is resolved (defensive; middleware 401s first)."""


COLLECTION_ERRORS = {
    "COLLECTION_NOT_FOUND": (404, "采集需求不存在"),
    "COLLECTION_CONFLICT": (409, "需求已被其他操作修改，请重新加载后再试"),
    "COLLECTION_HAS_SOURCES": (409, "需求存在关联来源，不能删除；请使用归档保留采集成果"),
    "COLLECTION_ARCHIVED": (409, "需求已归档，请先恢复后再修改或添加来源"),
    "NO_FIELD_DRAFT": (422, "当前采集需求没有可发布的字段草稿"),
    "VERSION_NOT_FOUND": (404, "指定的字段版本不存在"),
    "COLLECTOR_NOT_FOUND": (404, "采集来源不存在"),
    "COLLECTOR_ARCHIVED": (409, "采集来源已归档，请先恢复"),
    "COLLECTOR_CONFLICT": (409, "采集来源已变化，请重新加载"),
    "TASK_ALREADY_ACTIVE": (409, "来源存在排队中或运行中的任务"),
    "SOURCE_ALREADY_EXISTS": (409, "该 Source URL 已存在"),
    "MIGRATION_ALREADY_ACTIVE": (409, "来源已有待完成的字段迁移"),
    "MIGRATION_NOT_ACTIVE": (409, "指定迁移已结束或不存在"),
    "VERSION_ALREADY_BOUND": (409, "来源已绑定该字段版本"),
    "MIGRATION_CONFLICT": (409, "迁移计划已过期，请重新加载并审核"),
    "MIGRATION_REVIEW_REQUIRED": (409, "请逐项确认全部字段差异"),
    "RUN_ALREADY_ACTIVE": (409, "来源存在运行中的任务，暂不能迁移"),
    "OPERATION_ALREADY_ACTIVE": (409, "来源存在未完成的异步任务"),
    "SUGGESTION_ALREADY_ACTIVE": (409, "该需求已有正在生成的字段建议"),
    "SUGGESTION_RATE_LIMIT": (429, "每个需求每小时最多生成 5 次字段建议，请稍后再试"),
    "SUGGESTION_NOT_FOUND": (404, "字段建议不存在"),
    "SUGGESTION_NOT_READY": (409, "建议尚未生成成功或已应用"),
    "SUGGESTION_SELECTION_INVALID": (422, "请选择有效且不重复的建议字段"),
    "TEMPLATE_NOT_FOUND": (404, "字段模板不存在"),
    "COLLECTION_HAS_HISTORY": (409, "需求已有已发布版本或 AI 建议记录，请使用归档保留历史"),
}


def collection_workflow_error(request, exc):
    if isinstance(exc, IdempotencyConflict):
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
    code = str(exc)
    status, message = COLLECTION_ERRORS.get(code, (422, "请求不符合字段工作流合同"))
    return platform_error(request, code if code in COLLECTION_ERRORS else "VALIDATION_FAILED", message, status)


def principal_scope(request, scope):
    agent = request.state.auth_user.get("agentTokenId")
    return f"{agent}:{scope}" if agent else scope


def request_audit(request):
    return {"tenantId": deps.services.settings.tenant_id, "actorId": request.state.auth_user["id"], "requestId": request.state.request_id}


def invalid_cursor_error(request: Request) -> JSONResponse:
    return platform_error(request, "INVALID_CURSOR", "Cursor 无效，请使用上一页响应返回的 nextCursor", 400)
