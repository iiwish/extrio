from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import JSONResponse

from extrio import authz
from extrio.bounded_recovery import for_run, get, public, request_stop, start
from extrio.local_evidence import evidence_status
from extrio.overview_summary import overview_summary
from extrio.routes import dependencies as deps
from extrio.routes.common import (
    RequestBody,
    check_owner,
    collection_workflow_error,
    page,
    platform_error,
    principal_scope,
    read_contract_body,
    replay,
    request_audit,
    require_idempotency,
)
from extrio.run_dispatch import RunDispatcher, RunStartError
from extrio.store import (
    IdempotencyConflict,
)
from extrio.store_dialect import DialectConnection
from extrio.workspace_pagination import history_page

router = APIRouter()


def create_run_operation(collector_id: str, connection: DialectConnection | None = None, **options):
    return RunDispatcher(deps.services.store, deps.services.contracts, deps.services.settings.tenant_id).create_run_operation(
        collector_id, connection, **options
    )


@router.get("/api/v1/runs/{run_id}/recovery")
def run_recovery(run_id: str, request: Request):
    if not deps.services.store.get_run(run_id):
        return platform_error(request, "RUN_NOT_FOUND", "运行不存在", 404)
    return public(for_run(deps.services.store, run_id))


@router.get("/api/v1/recovery-batches/{batch_id}")
def recovery_detail(batch_id: str, request: Request):
    value = get(deps.services.store, batch_id)
    return public(value) if value else platform_error(request, "RECOVERY_NOT_FOUND", "恢复批次不存在", 404)


def recovery_command(request, raw_body: bytes, key, *, run_id=None, batch_id=None):
    if error := require_idempotency(request, key):
        return error
    _, error = read_contract_body(request, raw_body, required=set(), optional=set())
    if error:
        return error
    audit = {"tenantId": deps.services.settings.tenant_id, "actorId": request.state.auth_user["id"], "requestId": request.state.request_id}
    try:
        status, value, replayed = (
            start(deps.services.store, run_id, key, audit) if run_id else request_stop(deps.services.store, batch_id, key, audit)
        )
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "幂等键已被其他请求占用", 409)
    return JSONResponse(public(value), status_code=status, headers={"Idempotency-Replayed": str(replayed).lower()})


@router.post("/api/v1/runs/{run_id}/recovery")
def start_recovery(
    run_id: str, request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    return recovery_command(request, raw_body, idempotency_key, run_id=run_id)


@router.post("/api/v1/recovery-batches/{batch_id}/cancel")
def cancel_recovery(
    batch_id: str, request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    return recovery_command(request, raw_body, idempotency_key, batch_id=batch_id)


@router.post("/api/v1/collectors/{collector_id}/runs", status_code=202)
def start_run(collector_id: str, request: Request, response: Response, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"collectorId": collector_id}
    scope = principal_scope(request, f"POST:/collectors/{collector_id}/runs")
    with deps.services.store.command(collector_id, source_work=True) as db:
        if request.state.allowed_ids:
            check_owner(request, (db.get_collector(collector_id) or {}).get("collectionId"))
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        try:
            operation = create_run_operation(collector_id, db.conn, audit=request_audit(request))
        except RunStartError as exc:
            return platform_error(request, exc.code, str(exc), exc.status_code)
        except ValueError as exc:
            if str(exc) == "MIGRATION_ALREADY_ACTIVE":
                return collection_workflow_error(request, exc)
            raise
        response.headers["Location"] = operation["statusUrl"]
        db.record(scope, idempotency_key, body, 202, operation)
        return operation


@router.post("/api/v1/collectors/{collector_id}/reprocess-rejected", status_code=202)
def reprocess_rejected(
    collector_id: str, request: Request, response: Response, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    if error := require_idempotency(request, idempotency_key):
        return error
    return dispatch_retry(collector_id, request, response, idempotency_key)


@router.post("/api/v1/items/{item_id}/retry", status_code=202)
def retry_item(item_id: str, request: Request, response: Response, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    item = deps.services.store.get_item(item_id)
    if not item:
        return platform_error(request, "ITEM_NOT_FOUND", "Item 不存在", 404)
    return dispatch_retry(item["collectorId"], request, response, idempotency_key, item)


def dispatch_retry(collector_id, request, response, idempotency_key, item=None):
    path = f"/items/{item['id']}/retry" if item else f"/collectors/{collector_id}/reprocess-rejected"
    scope = principal_scope(request, f"POST:{path}")
    body = {"itemId": item["id"]} if item else {"collectorId": collector_id}
    with deps.services.store.command(collector_id, source_work=True) as db:
        if request.state.allowed_ids:
            check_owner(request, (db.get_collector(collector_id) or {}).get("collectionId"))
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        try:
            operation = create_run_operation(
                collector_id, db.conn, retry_rejected=True, retry_item=item, audit=request_audit(request)
            )
        except RunStartError as exc:
            return platform_error(request, exc.code, str(exc), exc.status_code)
        if item:
            audit = request_audit(request)
            deps.services.store._append_audit_event(
                db.conn, tenant_id=audit["tenantId"], target_type="item", target_id=item["id"],
                audit={**audit, "action": "item.retry", "details": {"runId": operation["resourceId"]}},
                before_digest=None, after_digest=None,
            )
        response.headers["Location"] = operation["statusUrl"]
        db.record(scope, idempotency_key, body, 202, operation)
        return operation


@router.get("/api/v1/overview/summary")
def get_overview_summary(limit: int = Query(50, ge=1, le=200)):
    return overview_summary(deps.services.store, limit)


@router.get("/api/v1/overview")
def get_overview(request: Request, timezone: str = Query(default="UTC", max_length=100)):
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return platform_error(request, "INVALID_REQUEST", "Unknown IANA timezone", 422, pointer="/timezone")
    return deps.services.store.overview(timezone=timezone)


@router.get("/api/v1/runs")
def list_runs(
    request: Request,
    collector_id: str | None = Query(None, alias="collectorId"),
    limit: int = Query(50, ge=1, le=200),
    page_number: int | None = Query(None, alias="page", ge=1),
    q: str | None = Query(None, max_length=500),
    status: str = Query("all", pattern="^(all|attention|succeeded)$"),
):
    if page_number is not None:
        return history_page(deps.services.store, "runs", page_number, limit, status, q, collector_id, request.state.allowed_ids)
    ids = request.state.allowed_ids
    rows = deps.services.store.list_runs_for_collector(collector_id)[::-1] if collector_id else deps.services.store.list_runs()
    return page([row for row in rows if not ids or authz.history_owner(row) in ids], limit)


@router.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, request: Request):
    run = deps.services.store.get_run(run_id)
    return run if run else platform_error(request, "RUN_NOT_FOUND", "Run 不存在", 404)


@router.get("/api/v1/runs/{run_id}/evidence")
def get_run_evidence(run_id: str, request: Request):
    run = deps.services.store.get_run(run_id)
    return (
        evidence_status(deps.services.settings.artifact_path, run) if run else platform_error(request, "RUN_NOT_FOUND", "Run 不存在", 404)
    )
