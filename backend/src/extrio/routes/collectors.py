import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import JSONResponse

from extrio import access_profiles as profiles
from extrio import authz, sites
from extrio import network_controls as network
from extrio.collector_lifecycle import (
    LifecycleError,
    definition_command,
    lifecycle_command,
    lifecycle_plan,
    lock_source_url,
    reassignment_command,
    reassignment_plan,
    require_active,
)
from extrio.routes import dependencies as deps
from extrio.routes import intake
from extrio.routes.common import (
    COLLECTION_ERRORS,
    RequestBody,
    check_owner,
    collection_workflow_error,
    enforce,
    page,
    platform_error,
    principal_scope,
    read_contract_body,
    replay,
    request_audit,
    require_idempotency,
)
from extrio.schedule_state import with_schedule_summary
from extrio.security import SourceUrlError, normalize_source_url
from extrio.store import (
    DEFAULT_COLLECTION_POLICY,
    IdempotencyConflict,
    stable_id,
)
from extrio.workspace_pagination import collector_page, with_delivery_summary

router = APIRouter()
router.include_router(intake.router)


@router.get("/api/v1/collectors/{collector_id}/lifecycle")
def get_collector_lifecycle(collector_id: str, request: Request):
    try:
        return lifecycle_plan(deps.services.store, collector_id)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@router.post("/api/v1/collectors/{collector_id}/lifecycle")
def manage_collector_lifecycle(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, error = read_contract_body(request, raw_body, required={"action", "planDigest"})
    if error:
        return error
    if body["action"] not in ("archive", "restore", "delete") or not isinstance(body["planDigest"], str):
        return platform_error(request, "VALIDATION_FAILED", "Invalid lifecycle command", 422)
    try:
        status, value, repeated = lifecycle_command(deps.services.store, collector_id, body, idempotency_key, request_audit(request))
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if repeated else {})
    except IdempotencyConflict as exc:
        return collection_workflow_error(request, exc)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@router.get("/api/v1/collectors/{collector_id}/reassignment")
def get_collector_reassignment(collector_id: str, request: Request, target_collection_id: str = Query(alias="targetCollectionId")):
    try:
        return reassignment_plan(deps.services.store, collector_id, target_collection_id)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@router.post("/api/v1/collectors/{collector_id}/reassignment")
def reassign_collector(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, error = read_contract_body(request, raw_body, required={"targetCollectionId", "planDigest", "confirmedChanges"})
    if error:
        return error
    if (
        not isinstance(body["targetCollectionId"], str)
        or not body["targetCollectionId"]
        or not isinstance(body["planDigest"], str)
        or not isinstance(body["confirmedChanges"], list)
        or not all(isinstance(key, str) for key in body["confirmedChanges"])
    ):
        return platform_error(request, "VALIDATION_FAILED", "Invalid reassignment command", 422)
    try:
        status, value, repeated = reassignment_command(deps.services.store, collector_id, body, idempotency_key, request_audit(request))
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if repeated else {})
    except IdempotencyConflict as exc:
        return collection_workflow_error(request, exc)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@router.get("/api/v1/collectors")
def list_collectors(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    lifecycle: str = Query("active", pattern="^(active|archived|all)$"),
    page_number: int | None = Query(None, alias="page", ge=1),
    q: str | None = Query(None, max_length=500),
    view: str = Query("all", pattern="^(all|attention|published)$"),
    collection_id: str | None = Query(None, alias="collectionId"),
):
    if page_number is not None:
        return collector_page(deps.services.store, page_number, limit, lifecycle, view, q, collection_id, request.state.allowed_ids)
    ids = request.state.allowed_ids
    return page(
        with_delivery_summary(deps.services.store, [
            authz.visible_source(deps.services.store, row, ids)
            for row in deps.services.store.list_collectors()
            if (lifecycle == "all" or row["lifecycle"] == lifecycle)
            and (not ids or row["collectionId"] in ids)
            and (not collection_id or row["collectionId"] == collection_id)
        ], ids),
        limit,
    )


@router.get("/api/v1/collectors/{collector_id}")
def get_collector(collector_id: str, request: Request):
    collector = deps.services.store.get_collector(collector_id)
    if not collector:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    check_owner(request, collector.get("collectionId"))
    enriched = dict(authz.visible_source(deps.services.store, collector, request.state.allowed_ids))
    version_id = collector.get("pendingCollectionVersion") or collector.get("collectionVersion")
    version = deps.services.store.get_collection_version(version_id)
    if authz.authorize(request.state.auth_user, "network.read").allowed:
        with deps.services.store.connect() as conn:
            enriched.update(network.routing(deps.services.store, conn, collector_id))
            enriched["effectiveRateLimit"] = sites.effective_rate_limit(deps.services.store, conn, collector["sourceHost"])
    enriched["collectionFields"] = version["fields"] if version and version["collectionId"] == collector["collectionId"] else []
    if request.state.auth_user.get("agentTokenId") and collector.get("activeRuleVersion"):
        rule = deps.services.store.get_rule_version(collector["activeRuleVersion"]) or {}
        spec = rule.get("gatherSpec", {})
        collect = spec.get("collect", {})
        fields = (collect.get("detail") or collect.get("list") or {}).get("fields", {})
        enriched["activeRule"] = {
            "ruleVersion": collector["activeRuleVersion"],
            "ruleDigest": spec.get("integrity", {}).get("ruleDigest"),
            "fields": [{"key": k, "required": bool(v.get("required"))} for k, v in fields.items()],
        }
    return with_schedule_summary(enriched)


@router.patch("/api/v1/collectors/{collector_id}")
def update_collector_definition(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(
        request, raw_body, required={"name", "intent", "sourceUrl", "managementRevision"},
        optional=network.ROUTING_KEYS | {"accessProfileRef"},
    )
    if body_error:
        return body_error
    if (
        not isinstance(body["name"], str)
        or not body["name"].strip()
        or not isinstance(body["intent"], str)
        or not body["intent"].strip()
        or not isinstance(body["sourceUrl"], str)
        or type(body["managementRevision"]) is not int
        or body["managementRevision"] < 0
    ):
        return platform_error(request, "VALIDATION_FAILED", "Invalid source definition or management revision", 422)
    try:
        source_url, source_host = normalize_source_url(
            body["sourceUrl"],
            allow_http_localhost=deps.services.settings.allow_http_localhost,
            allow_http_public=deps.services.store.effective_allow_http_public(),
        )
    except SourceUrlError as exc:
        return platform_error(request, exc.code, str(exc), 422, pointer="/sourceUrl")
    try:
        status, value, repeated = definition_command(
            deps.services.store,
            collector_id,
            body,
            idempotency_key,
            request_audit(request),
            {"name": body["name"].strip(), "intent": body["intent"].strip(), "sourceUrl": source_url, "sourceHost": source_host},
        )
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if repeated else {})
    except SourceUrlError as exc:
        return platform_error(request, exc.code, str(exc), 422, pointer="/sourceUrl")
    except profiles.ProfileError:
        raise
    except IdempotencyConflict as exc:
        return collection_workflow_error(request, exc)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@router.post("/api/v1/collectors/{collector_id}/collection-policy")
def save_collection_policy(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    required = {"mode", "initialWindowDays", "lookbackDays", "consecutiveOlderPages", "maxPages", "maxItems", "timezone"}
    body, body_error = read_contract_body(request, raw_body, required=required, optional={"checkpointMode"})
    if body_error:
        return body_error
    with deps.services.store.command(collector_id) as db:
        scope = f"POST:/collectors/{collector_id}/collection-policy"
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        collector = db.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        require_active(collector)
        if collector.get("activeOperationId") or db.has_active_run(collector_id):
            return platform_error(request, "OPERATION_ALREADY_ACTIVE", "异步任务运行期间不能修改采集范围", 409)
        try:
            updated = db.create_collection_policy(collector_id, body)
        except LifecycleError:
            raise
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/collectionPolicy")
        db.record(scope, idempotency_key, body, 200, updated)
        return updated


@router.put("/api/v1/collectors/{collector_id}/schedule")
def update_collector_schedule(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    required = {"enabled", "cronExpression", "timezone", "overlapPolicy"}
    body, body_error = read_contract_body(request, raw_body, required=required)
    if body_error:
        return body_error
    with deps.services.store.command(collector_id) as db:
        scope = f"PUT:/collectors/{collector_id}/schedule"
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        collector = db.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        try:
            updated = db.save_schedule(collector_id, body)
        except LifecycleError:
            raise
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/schedule")
        db.record(scope, idempotency_key, body, 200, updated)
        return updated


@router.post("/api/v1/collectors", status_code=201)
def create_collector(
    request: Request,
    raw_body: RequestBody,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(
        request, raw_body, required={"name", "intent", "sourceUrl"},
        optional={"collectionId", "limits", "accessProfileRef"} | network.ROUTING_KEYS
    )
    if body_error:
        return body_error
    check_owner(request, str(body.get("collectionId", "")).strip())
    scope = principal_scope(request, "POST:/collectors")
    with deps.services.store.command() as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        try:
            source_url, source_host = normalize_source_url(
                body.get("sourceUrl", ""),
                allow_http_localhost=deps.services.settings.allow_http_localhost,
                has_access_profile="accessProfileRef" in body,
                allow_http_public=db.effective_allow_http_public(),
            )
        except SourceUrlError as exc:
            return platform_error(request, exc.code, str(exc), 422, pointer="/sourceUrl")
        ref = None
        if "accessProfileRef" in body:
            enforce(request, "collector.manage")
            _, ref = profiles.resolve(db, db.conn, body["accessProfileRef"], source_url, binding=True)
        if network.ROUTING_KEYS.intersection(body):
            enforce(request, "collector.manage")
        if db.source_exists(source_url):
            return platform_error(request, "SOURCE_ALREADY_EXISTS", "该 Source URL 已存在", 409, pointer="/sourceUrl")
        for field in ("name", "intent"):
            if not isinstance(body[field], str) or not body[field].strip():
                return platform_error(request, "VALIDATION_FAILED", f"{field} 必须是非空字符串", 422, pointer=f"/{field}")
        collection_id = body.get("collectionId")
        if "collectionId" in body and (not isinstance(collection_id, str) or not collection_id.strip()):
            return platform_error(request, "VALIDATION_FAILED", "collectionId 必须是非空字符串", 422, pointer="/collectionId")
        limits = body.get("limits", {})
        if not isinstance(limits, dict) or any(
            key not in {"initialWindowDays", "maxPages", "maxItems"}
            or type(value) is not int
            or not 1 <= value <= DEFAULT_COLLECTION_POLICY[key]
            for key, value in limits.items()
        ):
            return platform_error(request, "VALIDATION_FAILED", "采集上限必须为正整数且不能超过默认值", 422, pointer="/limits")
        name = body["name"].strip()
        try:
            collector = db.create_collector(
                name,
                body["intent"].strip(),
                source_url,
                source_host,
                collection_id=collection_id.strip() if collection_id else stable_id("collection", uuid.uuid4().hex, 40),
                collection_name=name,
                require_existing_collection=bool(collection_id),
                initial_policy={**DEFAULT_COLLECTION_POLICY, **limits},
                audit=request_audit(request),
            )
        except ValueError as exc:
            code = str(exc)
            if code not in COLLECTION_ERRORS:
                raise
            status, message = COLLECTION_ERRORS[code]
            pointer = "/collectionId" if code in {"COLLECTION_NOT_FOUND", "COLLECTION_ARCHIVED"} else None
            return platform_error(request, code, message, status, pointer=pointer)
        if ref:
            collector["accessProfileRef"] = ref
            db.save_collector(collector)
        if network.ROUTING_KEYS.intersection(body):
            collector.update(network.save_routing(db, db.conn, collector, body))
        response.headers["Location"] = f"/api/v1/collectors/{collector['id']}"
        db.record(scope, idempotency_key, body, 201, collector)
        return collector


@router.post("/api/v1/collectors/batch")
def create_collectors_batch(request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return _import_sources(request, raw_body, idempotency_key, intake_batch=False)


@router.post("/api/v1/intake-batches", status_code=201)
def create_intake_batch(request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return _import_sources(request, raw_body, idempotency_key, intake_batch=True)


def _import_sources(request, raw_body, idempotency_key, *, intake_batch):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(
        request,
        raw_body,
        required={"collectionName", "intent", "sources"},
        optional={"collectionId", "autoExplore", "name"} if intake_batch else {"collectionId"},
    )
    if body_error:
        return body_error
    if intake_batch:
        if not isinstance(body.get("autoExplore", True), bool) or any(
            not isinstance(body[key], str) or not body[key].strip() or "\x00" in body[key]
            for key in ("collectionId", "collectionName", "name", "intent") if key in body
        ):
            return platform_error(request, "VALIDATION_FAILED", "导入批次参数无效", 422)
    scope = "POST:/intake-batches" if intake_batch else "POST:/collectors/batch"
    with deps.services.store.command(source_work=intake_batch) as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        sources = body.get("sources") or []
        if not str(body.get("collectionName", "")).strip() or not str(body.get("intent", "")).strip():
            return platform_error(request, "VALIDATION_FAILED", "collectionName 与 intent 不能为空", 422)
        if not isinstance(sources, list) or not 1 <= len(sources) <= 1000:
            return platform_error(request, "VALIDATION_FAILED", "sources 必须包含 1 至 1000 个精确入口", 422, pointer="/sources")
        requested_collection_id = str(body.get("collectionId", "")).strip()
        collection_name = str(body.get("collectionName", "")).strip()
        intent = str(body.get("intent", "")).strip()
        collection_version = "tender_notice_v4"
        # Acquire every URL lock before any collection row, even for batches in opposite order.
        allow_http_public = db.effective_allow_http_public()
        entries = []
        for raw in sources:
            value = raw.get("entryUrl") if isinstance(raw, dict) else None
            url = value.strip() if isinstance(value, str) else ""
            try:
                if not intake.public_entry(url):
                    raise SourceUrlError("INVALID_URL", "请使用不含凭据的公开列表网址")
                entry = normalize_source_url(
                    url, allow_http_localhost=deps.services.settings.allow_http_localhost, allow_http_public=allow_http_public
                )
                entries.append((url, entry))
            except SourceUrlError as exc:
                # Both batch endpoints persist their response as an idempotency receipt.
                entries.append(("", exc))
        for url in sorted({entry[0] for _, entry in entries if not isinstance(entry, SourceUrlError)}):
            lock_source_url(db, db.conn, url)
        if requested_collection_id:
            try:
                db._lock_collection(db.conn, requested_collection_id)
            except ValueError:
                return platform_error(request, "COLLECTION_NOT_FOUND", "采集需求不存在", 404, pointer="/collectionId")
            reference = db.get_collection(requested_collection_id)
            collection_id = requested_collection_id
            if reference["status"] == "archived":
                return platform_error(request, "COLLECTION_ARCHIVED", COLLECTION_ERRORS["COLLECTION_ARCHIVED"][1], 409)
            collection_name = reference["name"]
            intent = reference["intent"]
            collection_version = reference.get("activeVersionId") or reference.get("collectionVersion", "tender_notice_v4")
        else:
            collection_id = stable_id("collection", f"{collection_name}_{uuid.uuid4().hex[:12]}", 40)
        seen: set[str] = set()
        results = []
        for index, raw in enumerate(sources):
            source_input = raw if isinstance(raw, dict) else {}
            raw_url, entry = entries[index]
            pointer = f"/sources/{index}/entryUrl"
            try:
                allowed_fields = {"entryUrl", "mode", "name", "scopeHint"}
                if not isinstance(raw, dict) or set(raw) - allowed_fields:
                    raise SourceUrlError("VALIDATION_FAILED", "采集入口字段与 API 合同不一致")
                if intake_batch and any(not isinstance(value, str) or "\x00" in value for value in raw.values()):
                    raise SourceUrlError("VALIDATION_FAILED", "采集入口字段必须为字符串")
                mode = str(source_input.get("mode", "exact") or "exact").strip().lower()
                if mode != "exact":
                    pointer = f"/sources/{index}/mode"
                    raise SourceUrlError("UNSUPPORTED_SOURCE_MODE", "当前版本仅支持 exact 模式")
                pointer = f"/sources/{index}/entryUrl"
                if isinstance(entry, SourceUrlError):
                    raise entry
                source_url, source_host = entry
                parsed_url = urlparse(source_url)
                if parsed_url.path in {"", "/"} and not parsed_url.query:
                    raise SourceUrlError("EXACT_ENTRY_REQUIRED", "exact 模式需要具体列表页，不能使用站点根目录")
                if source_url in seen:
                    raise SourceUrlError("DUPLICATE_IN_BATCH", "批次内 URL 重复")
                seen.add(source_url)
                if db.source_exists(source_url):
                    raise SourceUrlError("SOURCE_ALREADY_EXISTS", "该 Source URL 已存在")
                name = str(source_input.get("name", "")).strip() or source_host
                scope_hint = str(source_input.get("scopeHint", "")).strip()
                if len(name) > 200:
                    pointer = f"/sources/{index}/name"
                    raise SourceUrlError("VALIDATION_FAILED", "采集器名称不能超过 200 个字符")
                if len(scope_hint) > 1000:
                    pointer = f"/sources/{index}/scopeHint"
                    raise SourceUrlError("VALIDATION_FAILED", "范围提示不能超过 1000 个字符")
                collector = db.create_collector(
                    name,
                    intent,
                    source_url,
                    source_host,
                    scope_hint=scope_hint,
                    collection_id=collection_id,
                    collection_name=collection_name,
                    collection_version=collection_version,
                    require_existing_collection=bool(requested_collection_id),
                )
                results.append({"sourceUrl": raw_url, "status": "created", "collector": collector, "error": None})
            except (SourceUrlError, ValueError) as exc:
                if not isinstance(exc, SourceUrlError):
                    if str(exc) not in COLLECTION_ERRORS:
                        raise
                    exc = SourceUrlError(str(exc), COLLECTION_ERRORS[str(exc)][1])
                results.append(
                    {
                        "sourceUrl": raw_url,
                        "status": "rejected",
                        "collector": None,
                        "error": {
                            "code": exc.code,
                            "message": str(exc),
                            "requestId": request.state.request_id,
                            "retryable": False,
                            "pointer": pointer,
                            "details": {},
                        },
                    }
                )
        created = sum(item["status"] == "created" for item in results)
        value = {
            "collectionId": collection_id if created or requested_collection_id else None,
            "collectionName": collection_name,
            "collectionVersion": collection_version if created or requested_collection_id else None,
            "total": len(results),
            "createdCount": created,
            "rejectedCount": len(results) - created,
            "results": results,
        }
        if intake_batch:
            value = intake.save_intake(db, request, body, value)
            db.record(scope, idempotency_key, body, 201, value)
            return value
        db.record(scope, idempotency_key, body, 200, value)
        return value
