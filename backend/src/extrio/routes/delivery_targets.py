import time

from fastapi import APIRouter, Request, Response

from extrio import delivery_targets as targets
from extrio import storage_sinks
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, platform_error, read_contract_body, request_audit
from extrio.store import utc_now

router = APIRouter(prefix="/api/v1/delivery-targets")


def missing(request):
    return platform_error(request, "DELIVERY_TARGET_NOT_FOUND", "业务库目标不存在", 404)


@router.get("")
def list_delivery_targets():
    with deps.services.store.connect() as conn:
        return {"items": [targets.view(row) for row in conn.execute("SELECT * FROM delivery_targets ORDER BY created_at,id")]}


def change(request, raw_body, target_id=None):
    body, error = read_contract_body(request, raw_body, required=set(), optional=set(targets.Target.model_fields) | {"password"})
    if error:
        return error
    try:
        with deps.services.store.command() as db:
            current = targets.load(db, target_id, lock=True) if target_id else None
            if target_id and not current:
                return missing(request)
            if not body:
                raise ValueError
            return targets.save(db, deps.services.credential_cipher, request_audit(request), body, current)
    except targets.PasswordRequired:
        return platform_error(request, "VALIDATION_FAILED", "修改连接信息时请重新提供密码或显式清空密码", 422, pointer="/password")
    except (ValueError, OSError):
        return platform_error(request, "VALIDATION_FAILED", "业务库配置无效或主机端口未获授权", 422)


@router.post("", status_code=201)
def create_delivery_target(request: Request, raw_body: RequestBody):
    return change(request, raw_body)


@router.patch("/{target_id}")
def update_delivery_target(target_id: str, request: Request, raw_body: RequestBody):
    return change(request, raw_body, target_id)


@router.delete("/{target_id}", status_code=204)
def delete_delivery_target(target_id: str, request: Request):
    with deps.services.store.command() as db:
        if not targets.load(db, target_id, lock=True):
            return missing(request)
        count = db.conn.execute("SELECT COUNT(*) AS n FROM sinks WHERE delivery_target_id=?", (target_id,)).fetchone()["n"]
        if count:
            return platform_error(
                request, "DELIVERY_TARGET_IN_USE", f"仍有 {count} 个来源 Sink 引用此业务库目标", 409, details={"referenceCount": count}
            )
        db.conn.execute("DELETE FROM delivery_targets WHERE id=?", (target_id,))
        targets.audit(db, request_audit(request), "deleted", target_id)
    return Response(status_code=204)


@router.post("/{target_id}/test")
def test_delivery_target(target_id: str, request: Request):
    store = deps.services.store
    row = targets.load(store, target_id)
    if not row:
        return missing(request)
    start = time.monotonic()
    error = None
    try:
        storage_sinks.database_export(row, deps.services.credential_cipher)
    except ValueError:
        error = "目标已禁用、未获授权或凭据无效"
    except Exception:
        # Drivers may include server-provided text or a full connection string.
        error = "数据库连接或查询失败，请检查网络、TLS 和凭据"
    latency = round((time.monotonic() - start) * 1000)
    tested = utc_now()
    ok = error is None
    # Never hold a control-plane transaction during I/O or mark a replacement endpoint as tested.
    with store.command() as db:
        updated = db.conn.execute(
            """UPDATE delivery_targets SET last_tested_at=?,last_test_ok=?,last_test_error=?
               WHERE id=? AND updated_at=?""",
            (tested, db.dialect.bool_param(ok), error, target_id, row["updated_at"]),
        )
        targets.audit(db, request_audit(request), "tested", target_id, ok=ok, latencyMs=latency)
        if not updated.rowcount:
            return platform_error(request, "DELIVERY_TARGET_CHANGED", "业务库目标已更改，请重新测试", 409)
    return {"ok": ok, "latencyMs": latency, "error": error, "testedAt": tested}
