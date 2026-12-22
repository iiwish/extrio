from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse

from extrio import authz
from extrio.collection_fields import validate_field_draft
from extrio.collection_workflows import migration_command, migration_plan
from extrio.field_suggestions import TEMPLATES, field_workflow_command, list_suggestions
from extrio.routes import dependencies as deps
from extrio.routes.common import (
    COLLECTION_ERRORS,
    RequestBody,
    check_owner,
    collection_workflow_error,
    platform_error,
    read_contract_body,
    request_audit,
    require_idempotency,
)
from extrio.store import (
    IdempotencyConflict,
)
from extrio.workspace_pagination import collection_page

router = APIRouter()


@router.get("/api/v1/collection-templates")
def collection_templates():
    return {"items": TEMPLATES}


@router.get("/api/v1/collections/{collection_id}/field-suggestions")
def collection_field_suggestions(collection_id: str, request: Request):
    try:
        return {"items": list_suggestions(deps.services.store, collection_id)}
    except ValueError as exc:
        return collection_workflow_error(request, exc)


@router.post("/api/v1/collections/{collection_id}/apply-template")
def apply_collection_template(
    collection_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_field_workflow(request, raw_body, collection_id, "apply-template", idempotency_key)


@router.post("/api/v1/collections/{collection_id}/field-suggestions", status_code=202)
def start_field_suggestion(
    collection_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_field_workflow(request, raw_body, collection_id, "field-suggestions", idempotency_key)


@router.post("/api/v1/collections/{collection_id}/field-suggestions/{suggestion_id}/apply")
def apply_field_suggestion(
    collection_id: str,
    suggestion_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_field_workflow(request, raw_body, collection_id, "apply-suggestion", idempotency_key, suggestion_id)


def execute_field_workflow(request, raw_body: bytes, collection_id, kind, key, suggestion_id=None):
    if error := require_idempotency(request, key):
        return error
    extra = {"templateId"} if kind == "apply-template" else {"selectedKeys"} if kind == "apply-suggestion" else set()
    body, error = read_contract_body(request, raw_body, required={"revision"} | extra)
    if error:
        return error
    if type(body["revision"]) is not int or body["revision"] < 1:
        return platform_error(request, "VALIDATION_FAILED", "revision 必须是正整数", 422)
    if kind == "apply-template" and not isinstance(body["templateId"], str):
        return platform_error(request, "VALIDATION_FAILED", "请选择字段模板", 422)
    if kind == "apply-suggestion" and (
        not isinstance(body["selectedKeys"], list)
        or len(body["selectedKeys"]) > 32
        or any(not isinstance(k, str) for k in body["selectedKeys"])
    ):
        return platform_error(request, "VALIDATION_FAILED", "建议字段选择无效", 422)
    try:
        status, value, replayed = field_workflow_command(
            deps.services.store, collection_id, kind, body, key, request_audit(request), suggestion_id
        )
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if replayed else {})
    except (ValueError, IdempotencyConflict) as exc:
        return collection_workflow_error(request, exc)


@router.get("/api/v1/collections")
def list_collections(
    request: Request,
    page_number: int | None = Query(None, alias="page", ge=1),
    limit: int = Query(50, ge=1, le=200),
    status: str = Query("active", pattern="^(active|archived|all)$"),
    q: str | None = Query(None, max_length=500),
    sort: str = Query("updated_desc", pattern="^(updated_asc|updated_desc)$"),
):
    if page_number is not None:
        return collection_page(deps.services.store, page_number, limit, status, q, sort, request.state.allowed_ids)
    values = [
        row for row in deps.services.store.list_collections() if not request.state.allowed_ids or row["id"] in request.state.allowed_ids
    ]
    return {"items": values, "total": len(values)}


@router.get("/api/v1/collections/{collection_id}/schema")
@router.get("/api/v1/collections/{collection_id}/summary")
def collection_schema(collection_id: str, request: Request):
    value = deps.services.store.get_collection(collection_id)
    if value is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    version = value.get("activeVersion") or {}
    result = {
        "collectionId": collection_id,
        "name": value["name"],
        "versionId": value.get("activeVersionId"),
        "fields": version.get("fields", []),
        "identityFields": version.get("identityFields", []),
    }
    if not version:
        # Legacy datasets can have different published schemas per source.
        sources = [source for source in deps.services.store.collection_sources(collection_id) if source.get("activeRuleVersion")]
        contracts = deps.services.store.collection_source_contracts(sources, value)
        if contracts and all(row["fields"] == contracts[0]["fields"] for row in contracts):
            result["fields"] = contracts[0]["fields"]
            result["identityFields"] = [item["key"] for item in result["fields"] if item["identity"]]
        elif contracts:
            result["sourceFields"] = [{"collectorId": row["sourceId"], "fields": row["fields"]} for row in contracts]
    if request.url.path.endswith("/summary"):
        result.update(deps.services.store.dataset_summary(collection_id))
    return result


@router.get("/api/v1/collections/{collection_id}")
def collection_detail(collection_id: str, request: Request):
    value = deps.services.store.get_collection(collection_id)
    if value is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    sources = [
        authz.visible_source(deps.services.store, row, request.state.allowed_ids)
        for row in deps.services.store.collection_sources(collection_id)
    ]
    return {
        **value,
        "sources": sources,
        "sourceContracts": deps.services.store.collection_source_contracts(sources, value),
        "sourceCount": len(sources),
        "publishedSourceCount": sum(bool(source.get("activeRuleVersion")) for source in sources),
    }


def execute_collection_command(request: Request, raw_body: bytes, collection_id: str | None, key: str | None):
    if error := require_idempotency(request, key):
        return error
    method = request.method
    required = {"name", "intent"} if method == "POST" else {"revision"}
    optional = {"name", "intent", "status", "fieldDraft"} if method == "PATCH" else set()
    body, error = read_contract_body(request, raw_body, required=required, optional=optional)
    if error:
        return error
    for field, maximum in (("name", 200), ("intent", 10000)):
        if field in body:
            if not isinstance(body[field], str) or not body[field].strip() or len(body[field].strip()) > maximum:
                return platform_error(request, "VALIDATION_FAILED", f"{field} 必须包含 1 至 {maximum} 个字符", 422, pointer=f"/{field}")
            body[field] = body[field].strip()
    if method != "POST" and (type(body["revision"]) is not int or body["revision"] < 1):
        return platform_error(request, "VALIDATION_FAILED", "revision 必须是正整数", 422, pointer="/revision")
    if method == "PATCH":
        check_owner(request, collection_id, keys=set(body))
        if "fieldDraft" in body:
            try:
                validate_field_draft(body["fieldDraft"])
            except ValueError as exc:
                return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/fieldDraft")
        if len(body) == 1 or (
            "status" in body and (not isinstance(body["status"], str) or body["status"] not in {"active", "archived"} or len(body) != 2)
        ):
            return platform_error(request, "VALIDATION_FAILED", "名称/目标编辑与归档/恢复必须分别提交", 422)
    try:
        status, value, replayed = deps.services.store.collection_command(
            method,
            collection_id,
            body,
            key,
            audit={
                "tenantId": deps.services.settings.tenant_id,
                "actorId": request.state.auth_user["id"],
                "requestId": request.state.request_id,
            },
        )
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
    except ValueError as exc:
        code = str(exc)
        if code not in COLLECTION_ERRORS:
            raise
        status, message = COLLECTION_ERRORS[code]
        return platform_error(request, code, message, status)
    headers = {"Idempotency-Replayed": "true"} if replayed else {}
    if method == "POST":
        headers["Location"] = f"/api/v1/collections/{value['id']}"
    return JSONResponse(value, status_code=status, headers=headers)


@router.post("/api/v1/collections")
def create_collection(request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return execute_collection_command(request, raw_body, None, idempotency_key)


@router.patch("/api/v1/collections/{collection_id}")
def update_collection(
    collection_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_collection_command(request, raw_body, collection_id, idempotency_key)


@router.delete("/api/v1/collections/{collection_id}")
def delete_collection(
    collection_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_collection_command(request, raw_body, collection_id, idempotency_key)


@router.post(
    "/api/v1/collections/{collection_id}/publish-version",
    status_code=201,
)
def publish_collection_version(
    collection_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    target = deps.services.store.get_collection(collection_id)
    if target is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    body, error = read_contract_body(request, raw_body, required={"revision"}, optional={"note"})
    if error:
        return error
    if type(body["revision"]) is not int or body["revision"] < 1:
        return platform_error(request, "VALIDATION_FAILED", "revision 必须是正整数", 422, pointer="/revision")
    if "note" in body and (not isinstance(body["note"], str) or len(body["note"]) > 1000):
        return platform_error(request, "VALIDATION_FAILED", "版本说明必须是不超过 1000 字的字符串", 422, pointer="/note")

    try:
        status, value, replayed = deps.services.store.publish_collection_version_command(
            collection_id,
            body,
            idempotency_key,
            audit={
                "tenantId": deps.services.settings.tenant_id,
                "actorId": request.state.auth_user["id"],
                "requestId": request.state.request_id,
            },
        )
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
    except ValueError as exc:
        code = str(exc)
        if code in COLLECTION_ERRORS:
            status, message = COLLECTION_ERRORS[code]
            return platform_error(request, code, message, status)
        return platform_error(request, "VALIDATION_FAILED", str(exc), 422)

    headers = {"Idempotency-Replayed": "true"} if replayed else {}
    return JSONResponse(value, status_code=status, headers=headers)


@router.get("/api/v1/collections/{collection_id}/versions")
def list_collection_versions(collection_id: str, request: Request):
    target = deps.services.store.get_collection(collection_id)
    if target is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    items = deps.services.store.list_collection_versions(collection_id)
    return {"collectionId": collection_id, "items": items, "total": len(items)}


@router.get("/api/v1/collections/{collection_id}/versions/{version_id}")
def get_collection_version(collection_id: str, version_id: str, request: Request):
    target = deps.services.store.get_collection(collection_id)
    if target is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    version = deps.services.store.get_collection_version(version_id)
    if version is None or version.get("collectionId") != collection_id:
        return platform_error(request, "VERSION_NOT_FOUND", COLLECTION_ERRORS["VERSION_NOT_FOUND"][1], 404)
    return version


@router.get("/api/v1/collectors/{collector_id}/collection-migration")
def get_collection_migration(collector_id: str, request: Request, target_version_id: str = Query(alias="targetVersionId")):
    try:
        return migration_plan(deps.services.store, collector_id, target_version_id)
    except ValueError as exc:
        return collection_workflow_error(request, exc)


@router.post("/api/v1/collectors/{collector_id}/collection-migration")
def migrate_collection_version(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_migration(request, raw_body, collector_id, idempotency_key)


@router.post("/api/v1/collectors/{collector_id}/collection-migration/cancel")
def cancel_collection_migration(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    return execute_migration(request, raw_body, collector_id, idempotency_key, cancel=True)


def execute_migration(request, raw_body: bytes, collector_id, key, *, cancel=False):
    if error := require_idempotency(request, key):
        return error
    body, error = read_contract_body(
        request, raw_body, required={"targetVersionId"} if cancel else {"targetVersionId", "planDigest", "confirmedChanges"}
    )
    if error:
        return error
    if not isinstance(body["targetVersionId"], str) or not body["targetVersionId"]:
        return platform_error(request, "VALIDATION_FAILED", "请选择目标字段版本", 422)
    if not cancel and (
        not isinstance(body["planDigest"], str)
        or not isinstance(body["confirmedChanges"], list)
        or any(not isinstance(k, str) for k in body["confirmedChanges"])
    ):
        return platform_error(request, "VALIDATION_FAILED", "迁移计划或审核决定无效", 422)
    try:
        status, value, replayed = migration_command(deps.services.store, collector_id, body, key, request_audit(request), cancel=cancel)
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if replayed else {})
    except (ValueError, IdempotencyConflict) as exc:
        return collection_workflow_error(request, exc)
