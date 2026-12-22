from fastapi import APIRouter, Header, Query, Request, Response

from extrio import authz
from extrio.evidence import EvidenceBundleError, build_evidence_bundle
from extrio.job_control import request_cancel
from extrio.routes import dependencies as deps
from extrio.routes.common import check_owner, page, platform_error, principal_scope, replay, request_audit, require_idempotency
from extrio.workspace_pagination import history_page

router = APIRouter()


@router.get("/api/v1/collectors/{collector_id}/evidence-bundle")
def download_evidence_bundle(
    collector_id: str,
    request: Request,
    since: str | None = Query(None),
    until: str | None = Query(None),
    rule_version_id: str | None = Query(None, alias="ruleVersionId"),
):
    if deps.services.store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    try:
        deps.services.rule_signer.validate_registered_identity(deps.services.store)
        zip_bytes = build_evidence_bundle(
            deps.services.store,
            collector_id=collector_id,
            rule_version_id=rule_version_id,
            since=since,
            until=until,
            signer=deps.services.rule_signer,
            cipher=deps.services.credential_cipher,
        )
    except (EvidenceBundleError, ValueError) as exc:
        # EvidenceBundleError subclasses ValueError; the rule-scope mismatch in the
        # evidence library also raises a plain ValueError and maps to the same code.
        return platform_error(request, "EVIDENCE_BUNDLE_ERROR", str(exc), 400)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="extrio-evidence-{collector_id}.zip"'},
    )


@router.get("/api/v1/operations/{operation_id}")
def get_operation(operation_id: str, request: Request, response: Response):
    operation = deps.services.store.get_operation(operation_id)
    if not operation:
        return platform_error(request, "OPERATION_NOT_FOUND", "Operation 不存在", 404)
    response.headers["Retry-After"] = str(max(0, operation["pollAfterMs"] // 1000))
    return operation


@router.post("/api/v1/operations/{operation_id}/cancel")
def cancel_operation(operation_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    try:
        with deps.services.store.command() as db:
            if request.state.auth_user.get("agentTokenId"):
                operation = db.get_operation(operation_id)
                if operation is None:
                    return platform_error(request, "OPERATION_NOT_FOUND", "Operation 不存在", 404)
                check_owner(request, authz.history_owner(operation), kind=operation.get("kind"))
            scope = principal_scope(request, f"POST:/operations/{operation_id}/cancel")
            body = {"operationId": operation_id}
            if found := replay(scope, idempotency_key, body, request, db=db):
                return found
            value = request_cancel(db, operation_id, request_audit(request))
            db.record(scope, idempotency_key, body, 200, value)
            return value
    except KeyError as exc:
        if exc.args != (operation_id,):
            raise
        return platform_error(request, "OPERATION_NOT_FOUND", "Operation 不存在", 404)


@router.get("/api/v1/ai-runs")
def list_ai_runs(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    collector_id: str | None = Query(None, alias="collectorId"),
    page_number: int | None = Query(None, alias="page", ge=1),
    q: str | None = Query(None, max_length=500),
    status: str = Query("all", pattern="^(all|running|attention|review)$"),
):
    if page_number is not None:
        return history_page(deps.services.store, "ai-runs", page_number, limit, status, q, collector_id, request.state.allowed_ids)
    ids = request.state.allowed_ids
    return page([row for row in deps.services.store.list_ai_runs(collector_id) if not ids or authz.history_owner(row) in ids], limit)


@router.get("/api/v1/ai-runs/{ai_run_id}")
def get_ai_run(ai_run_id: str, request: Request):
    ai_run = deps.services.store.get_ai_run(ai_run_id)
    return ai_run if ai_run else platform_error(request, "AI_RUN_NOT_FOUND", "AI 任务不存在", 404)
