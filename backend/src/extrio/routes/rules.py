import copy
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Header, Request, Response
from jsonschema import ValidationError

from extrio import access_profiles as profiles
from extrio import network_controls as network
from extrio import proposals
from extrio.collector_lifecycle import (
    require_active,
    source_execution_digest,
)
from extrio.harvest import discover_records_from_spec, field_evidence, make_item
from extrio.integrity import (
    IntegrityError,
    calculate_rule_digest,
    digest_value,
)
from extrio.official_documents import supports_resolution
from extrio.routes import dependencies as deps
from extrio.routes.common import (
    TERMINAL,
    RequestBody,
    check_owner,
    platform_error,
    principal_scope,
    read_contract_body,
    replay,
    request_audit,
    require_idempotency,
)
from extrio.routes.publishing import publish_reviewed
from extrio.store import (
    Store,
    stable_id,
    utc_now,
)

router = APIRouter()


def _valid_selector(value: Any) -> bool:
    return isinstance(value, str) and 5 <= len(value) <= 4096 and value.startswith(("css:", "jsonpath:"))


def _normalize_candidate_pagination(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        return None
    if value["type"] == "none" and set(value) == {"type"}:
        return {"type": "none"}
    if value["type"] == "next_link" and set(value) == {"type", "selector", "maxPages", "allowCrossHost"}:
        if not _valid_selector(value["selector"]) or value["allowCrossHost"] is not False:
            return None
        max_pages = value["maxPages"]
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= 100_000:
            return None
        return dict(value)
    if value["type"] == "page" and set(value) == {"type", "parameter", "start", "step", "maxPages", "stopWhenNoItems"}:
        integers = (value["start"], value["step"], value["maxPages"])
        if any(isinstance(item, bool) or not isinstance(item, int) for item in integers):
            return None
        if not str(value["parameter"]).strip() or value["start"] < 0 or not 1 <= value["step"] <= 1_000:
            return None
        if not 1 <= value["maxPages"] <= 100_000 or not isinstance(value["stopWhenNoItems"], bool):
            return None
        return dict(value)
    return None


def _validate_candidate_against_latest_samples(
    collector: dict[str, Any],
    candidate: dict[str, Any],
    *,
    db: Store | None = None,
) -> list[dict[str, Any]]:
    operation = next(
        (
            item
            for item in (db or deps.services.store).list_operations()
            if item.get("kind") == "explore"
            and item.get("resourceId") == collector["id"]
            and item.get("status") == "succeeded"
            and (deps.services.settings.artifact_path / item["id"] / "list-001.html").exists()
        ),
        None,
    )
    if operation is None:
        raise ValueError("没有可用于验证手工规则的最近探索样本，请先重新生成规则")
    artifact_dir = deps.services.settings.artifact_path / operation["id"]
    list_html = (artifact_dir / "list-001.html").read_text(encoding="utf-8")
    entrypoint = candidate["gatherSpec"]["sourceContext"]["entrypoints"][0]
    records_by_url: dict[str, dict[str, str]] = {}
    if candidate["mode"] == "list_detail":
        records, _next_url = discover_records_from_spec(
            list_html,
            entrypoint,
            candidate["gatherSpec"]["collect"]["list"],
        )
        records_by_url = {record["detailUrl"]: record for record in records}
        if not records:
            raise ValueError("列表 selector 或详情链接 selector 未能从最近样本发现任何详情 URL")
        sampled_urls = set(candidate["discovery"].get("detailUrlSamples", []))
        if sampled_urls and sampled_urls.isdisjoint(record["detailUrl"] for record in records):
            raise ValueError("详情链接 selector 的发现结果与最近探索样本不一致")
        detail_files = sorted(artifact_dir.glob("detail-*.html"))
        detail_urls = candidate["discovery"].get("detailUrlSamples", [])
        samples = []
        for path in detail_files:
            index = int(path.stem.removeprefix("detail-")) - 1
            if not 0 <= index < len(detail_urls):
                raise ValueError("详情证据文件缺少对应的采样 URL，不使用列表行序号推断来源")
            samples.append((detail_urls[index], path.read_text(encoding="utf-8")))
    else:
        samples = [(collector["sourceUrl"], list_html)]
    if not samples:
        raise ValueError("最近探索没有可用于验证输出字段的详情样本")

    preview_run = {"id": f"preview_manual_{operation['id']}", "ruleVersion": "candidate"}
    candidate_collector = {**collector, "candidate": candidate}
    preview_items = [
        make_item(candidate_collector, preview_run, url, html, index, source_record=records_by_url.get(url))
        for index, (url, html) in enumerate(samples, start=1)
    ]
    accepted = next((item for item in preview_items if item["decision"] == "accepted"), None)
    if accepted is None:
        reason = preview_items[0].get("rejectionReason") or "输出字段未通过质量门"
        raise ValueError(f"手工规则未通过最近样本验证：{reason}")

    accepted_index = next(index for index, item in enumerate(preview_items) if item["decision"] == "accepted")
    evidence_url, evidence_html = samples[accepted_index]
    for field in candidate["fields"]:
        sample = accepted.get("extractedData", {}).get(field["key"], accepted.get(field["key"]))
        field["sample"] = "字段缺失" if sample is None else str(sample)[:240]
        field["evidence"] = field_evidence(candidate["gatherSpec"], field["key"], list_html, evidence_url, evidence_html)
        field["confidence"] = max(float(field.get("confidence", 0)), 0.9)
    return preview_items


@router.patch("/api/v1/collectors/{collector_id}/candidate-rule")
def update_candidate_rule(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, error = read_contract_body(
        request,
        raw_body,
        required={"listSelector", "detailLinkSelector", "pagination", "fields"},
        optional={"listFields", "listDateSelector", "officialResolutionVersion", "accessProfileRef",
                  "listRequest", "detailRequest", "filterVariants"},
    )
    if error:
        return error
    with deps.services.store.command(collector_id) as db:
        scope = f"PATCH:/collectors/{collector_id}/candidate-rule"
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        collector = db.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        require_active(collector)
        if collector.get("activeOperationId") or db.has_active_run(collector_id):
            return platform_error(request, "OPERATION_ALREADY_ACTIVE", "异步任务运行期间不能修改候选规则", 409)
        candidate = copy.deepcopy(collector.get("candidate"))
        if not candidate:
            return platform_error(request, "CANDIDATE_RULE_NOT_FOUND", "请先探索并生成候选规则", 409)
        if not _valid_selector(body.get("listSelector")):
            return platform_error(
                request,
                "VALIDATION_FAILED",
                "listSelector 必须是有效的 css: 或 jsonpath: selector",
                422,
                pointer="/listSelector",
            )
        pagination = _normalize_candidate_pagination(body.get("pagination"))
        if pagination is None:
            return platform_error(request, "VALIDATION_FAILED", "pagination 与候选规则合同不一致", 422, pointer="/pagination")
        mode = candidate["mode"]
        detail_link_selector = body.get("detailLinkSelector")
        if mode == "single" and (detail_link_selector is not None or pagination["type"] != "none"):
            return platform_error(request, "VALIDATION_FAILED", "单阶段规则不能配置详情链接或分页", 422)
        disabling_pagination = pagination["type"] == "none" and candidate["pagination"]["type"] != "none"
        if mode == "list_detail" and (not _valid_selector(detail_link_selector) or disabling_pagination):
            return platform_error(request, "VALIDATION_FAILED", "两阶段规则必须配置详情链接与分页", 422)

        field_inputs = body.get("fields")
        expected_keys = [field["key"] for field in candidate["fields"]]
        if not isinstance(field_inputs, list) or len(field_inputs) != len(expected_keys):
            return platform_error(request, "VALIDATION_FAILED", "fields 必须完整覆盖候选输出字段", 422, pointer="/fields")
        selectors: dict[str, str] = {}
        for index, field in enumerate(field_inputs):
            if not isinstance(field, dict) or set(field) != {"key", "selector"}:
                return platform_error(request, "VALIDATION_FAILED", "字段编辑项与合同不一致", 422, pointer=f"/fields/{index}")
            key = field.get("key")
            selector = field.get("selector")
            if key in selectors or key not in expected_keys or not _valid_selector(selector):
                return platform_error(request, "VALIDATION_FAILED", "字段 key 或 selector 无效", 422, pointer=f"/fields/{index}")
            selectors[key] = selector
        if set(selectors) != set(expected_keys):
            return platform_error(request, "VALIDATION_FAILED", "fields 必须完整覆盖候选输出字段", 422, pointer="/fields")

        spec = copy.deepcopy(candidate["gatherSpec"])
        if "accessProfileRef" in body:
            _, ref = profiles.resolve(db, db.conn, body["accessProfileRef"], collector["sourceUrl"], binding=True)
            policy = network.routing(db, db.conn, collector_id)["egressPolicy"]
            network.resolve_route(db, db.conn, policy, authenticated=True, for_write=True)
            spec["sourceContext"]["accessProfileRef"] = collector["accessProfileRef"] = ref
        if "listDateSelector" in body:
            if mode != "list_detail" or not _valid_selector(body["listDateSelector"]):
                return platform_error(request, "VALIDATION_FAILED", "列表日期必须是有效的两阶段 selector", 422)
            spec["collect"]["list"]["fields"]["listPublishedAt"] = {
                "label": "列表日期",
                "selector": body["listDateSelector"],
                "valueType": "string",
                "required": False,
                "onError": "null",
                "multipleMatchPolicy": "first",
                "transforms": ["trim"],
            }
            spec["contract"].setdefault("fieldBindings", {})["listPublishedAt"] = "list.listPublishedAt"
        if "officialResolutionVersion" in body:
            if (
                body["officialResolutionVersion"] not in {"official_notice_v2", "official_notice_v3"}
                or (body["officialResolutionVersion"] == "official_notice_v3" and collector["sourceHost"] != "www.gdebidding.com")
                or not supports_resolution(collector["sourceUrl"])
                or not spec["collect"].get("detail", {}).get("resolution")
            ):
                return platform_error(request, "VALIDATION_FAILED", "官方解析版本不适用于此来源", 422)
            spec["collect"]["detail"]["resolution"] = body["officialResolutionVersion"]
        list_field_inputs = body.get("listFields")
        if mode == "list_detail" and list_field_inputs is not None:
            expected_list_keys = list(spec["collect"]["list"]["fields"])
            if not isinstance(list_field_inputs, list) or len(list_field_inputs) != len(expected_list_keys):
                return platform_error(
                    request,
                    "VALIDATION_FAILED",
                    "listFields 必须完整覆盖列表阶段字段",
                    422,
                    pointer="/listFields",
                )
            list_selectors: dict[str, str] = {}
            for index, field in enumerate(list_field_inputs):
                if not isinstance(field, dict) or set(field) != {"key", "selector"}:
                    return platform_error(
                        request,
                        "VALIDATION_FAILED",
                        "列表字段编辑项与合同不一致",
                        422,
                        pointer=f"/listFields/{index}",
                    )
                key = field.get("key")
                selector = field.get("selector")
                if key in list_selectors or key not in expected_list_keys or not _valid_selector(selector):
                    return platform_error(
                        request,
                        "VALIDATION_FAILED",
                        "列表字段 key 或 selector 无效",
                        422,
                        pointer=f"/listFields/{index}",
                    )
                list_selectors[key] = selector
            if set(list_selectors) != set(expected_list_keys):
                return platform_error(
                    request,
                    "VALIDATION_FAILED",
                    "listFields 必须完整覆盖列表阶段字段",
                    422,
                    pointer="/listFields",
                )
            if list_selectors.get("detailUrl") != detail_link_selector:
                return platform_error(
                    request,
                    "VALIDATION_FAILED",
                    "listFields.detailUrl 必须与 detailLinkSelector 一致",
                    422,
                    pointer="/listFields",
                )
            for key, selector in list_selectors.items():
                spec["collect"]["list"]["fields"][key]["selector"] = selector
        spec["collect"]["list"]["itemsSelector"] = body["listSelector"]
        spec_pagination = dict(pagination)
        if spec_pagination["type"] == "page":
            spec_pagination["location"] = "query"
        spec["collect"]["list"]["pagination"] = spec_pagination
        for stage in ("list", "detail"):
            key = stage + "Request"
            if key in body:
                if stage not in spec["collect"] or not isinstance(body[key], dict):
                    return platform_error(request, "VALIDATION_FAILED", "请求配置与采集阶段不一致", 422, pointer="/" + key)
                spec["collect"][stage]["request"] = body[key]
        if "filterVariants" in body:
            if body["filterVariants"] is None:
                spec["collect"]["list"].pop("filterVariants", None)
            elif isinstance(body["filterVariants"], list):
                spec["collect"]["list"]["filterVariants"] = body["filterVariants"]
            else:
                return platform_error(request, "VALIDATION_FAILED", "筛选配置无效", 422, pointer="/filterVariants")
        filters = spec["collect"]["list"].get("filterVariants", [{}])
        spec["collect"]["budget"]["maxPages"] = min(100000, pagination.get("maxPages", 1) * len(filters))
        if mode == "list_detail":
            spec["collect"]["list"]["fields"]["detailUrl"]["selector"] = detail_link_selector
        bindings = spec.get("contract", {}).get("fieldBindings", {})
        for key, selector in selectors.items():
            binding = bindings.get(key)
            default_stage = (
                "list"
                if (key in spec["collect"]["list"]["fields"] and key not in spec["collect"].get("detail", {}).get("fields", {}))
                else ("detail" if mode == "list_detail" else "list")
            )
            stage, field_key = binding.split(".", 1) if isinstance(binding, str) and "." in binding else (default_stage, key)
            stage_fields = spec["collect"].get(stage, {}).get("fields", {})
            if field_key not in stage_fields:
                return platform_error(request, "VALIDATION_FAILED", "输出字段未绑定到有效的采集阶段", 422, pointer="/fields")
            if stage == "list" and field_key == "detailUrl" and selector != detail_link_selector:
                return platform_error(request, "VALIDATION_FAILED", "公告链接 selector 必须与详情交接链接一致", 422, pointer="/fields")
            if mode == "list_detail" and stage == "list" and list_field_inputs is not None and list_selectors.get(field_key) != selector:
                return platform_error(request, "VALIDATION_FAILED", "输出字段与列表字段的 selector 不一致", 422, pointer="/fields")
            stage_fields[field_key]["selector"] = selector
        try:
            override = {"overrideId": stable_id("override", uuid.uuid4().hex), "digest": digest_value(body)}
            spec["compiler"]["overrideRefs"] = [*spec["compiler"].get("overrideRefs", []), override]
            spec["compiler"]["compiledAt"] = datetime.now().astimezone().isoformat()
            spec["integrity"]["ruleDigest"] = calculate_rule_digest(spec)
            deps.services.contracts.validate_gather_spec(spec)
        except (ValidationError, IntegrityError):
            return platform_error(request, "VALIDATION_FAILED", "候选 GatherSpec 校验失败", 422, pointer="/candidateRule")

        candidate.update(
            id=stable_id("candidate", uuid.uuid4().hex),
            digest=digest_value(spec),
            listSelector=body["listSelector"],
            detailLinkSelector=detail_link_selector,
            pagination=pagination,
            gatherSpec=spec,
        )
        for field in candidate["fields"]:
            field["selector"] = selectors[field["key"]]
        try:
            preview_items = _validate_candidate_against_latest_samples(collector, candidate, db=db)
        except Exception as exc:  # noqa: BLE001
            return platform_error(
                request,
                "CANDIDATE_VALIDATION_FAILED",
                str(exc),
                422,
                pointer="/candidateRule",
            )
        collector.update(
            status="ready_review",
            candidate=candidate,
            previewItems=preview_items,
            reviewDecisions=None,
            updatedAt=utc_now(),
        )
        db.save_collector(collector)
        db.record(scope, idempotency_key, body, 200, collector)
        return collector


class ActiveExploration(Exception):
    pass


def enqueue_exploration(db, collector, request, guidance=None):
    collector_id = collector["id"]
    profiles.require_ai_access(db, collector)
    require_active(collector)
    if collector["activeOperationId"]:
        active = db.get_operation(collector["activeOperationId"])
        if active and active["status"] not in TERMINAL:
            raise ActiveExploration
    network.plan(db, collector_id, bool(profiles.collector_ref(collector)), db.conn)
    ai_run_id = stable_id("ai_run", uuid.uuid4().hex, 32)
    trigger = "regeneration" if collector.get("activeRuleVersion") or collector.get("candidate") else "initial_generation"
    return db.create_async_command(
        kind="explore",
        audit=request_audit(request),
        collector_id=collector_id,
        expected_source_digest=source_execution_digest(collector),
        resource_type="collector",
        resource_id=collector_id,
        job_payload={
            "collectorId": collector_id,
            "previousStatus": collector["status"],
            "aiRunId": ai_run_id,
            "guidance": guidance,
        },
        collector_changes={"status": "exploring", "updatedAt": utc_now()},
        ai_run={
            "id": ai_run_id,
            "collectorId": collector_id,
            "collectorName": collector["name"],
            "sourceUrl": collector["sourceUrl"],
            "kind": "rule_generation",
            "trigger": trigger,
            "initiatedBy": request.state.auth_user["id"] if request.state.auth_user else "system",
            "guidance": guidance,
        },
    )


@router.post("/api/v1/collectors/{collector_id}/explorations", status_code=202)
def start_exploration(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    body: dict[str, Any] = {}
    if raw_body.strip():
        body, body_error = read_contract_body(request, raw_body, required=set(), optional={"guidance"})
        if body_error:
            return body_error
    if error := require_idempotency(request, idempotency_key):
        return error
    raw_guidance = (body or {}).get("guidance")
    if raw_guidance is not None and (not isinstance(raw_guidance, str) or len(raw_guidance) > 500):
        return platform_error(request, "VALIDATION_FAILED", "guidance 必须是不超过 500 字的字符串", 422, pointer="/guidance")
    guidance = (raw_guidance.strip() or None) if isinstance(raw_guidance, str) else None
    replay_body = {"collectorId": collector_id}
    if guidance is not None:
        replay_body["guidance"] = guidance
    scope = principal_scope(request, f"POST:/collectors/{collector_id}/explorations")
    with deps.services.store.command(collector_id, source_work=True) as db:
        if request.state.allowed_ids:
            check_owner(request, (db.get_collector(collector_id) or {}).get("collectionId"))
        if found := replay(scope, idempotency_key, replay_body, request, db=db):
            return found
        collector = db.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        try:
            operation = enqueue_exploration(db, collector, request, guidance)
        except ActiveExploration:
            return platform_error(request, "OPERATION_ALREADY_ACTIVE", "Collector 已有进行中的异步任务", 409)
        response.headers["Location"] = operation["statusUrl"]
        db.record(scope, idempotency_key, replay_body, 202, operation)
        return operation


@router.post("/api/v1/collectors/{collector_id}/repairs", status_code=202)
def start_repair(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body: dict[str, Any] = {}
    if raw_body.strip():
        body, body_error = read_contract_body(request, raw_body, required=set(), optional={"note"})
        if body_error:
            return body_error
    raw_note = body.get("note")
    if raw_note is not None and (not isinstance(raw_note, str) or len(raw_note) > 500):
        return platform_error(request, "VALIDATION_FAILED", "note 必须是不超过 500 字的字符串", 422, pointer="/note")
    note = (raw_note.strip() or None) if isinstance(raw_note, str) else None
    replay_body = {"collectorId": collector_id, "note": note}
    scope = principal_scope(request, f"POST:/collectors/{collector_id}/repairs")
    with deps.services.store.command(collector_id, source_work=True) as db:
        if request.state.allowed_ids:
            check_owner(request, (db.get_collector(collector_id) or {}).get("collectionId"))
        if found := replay(scope, idempotency_key, replay_body, request, db=db):
            return found
        collector = db.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        profiles.require_ai_access(db, collector)
        require_active(collector)
        if collector.get("pendingCollectionVersion"):
            return platform_error(request, "MIGRATION_ALREADY_ACTIVE", "字段迁移需要重新生成规则，不使用保持旧合同的规则修复", 409)
        if not (collector.get("candidate") or {}).get("gatherSpec"):
            return platform_error(request, "REPAIR_NOT_APPLICABLE", "Collector 尚无可修复的规则，请先完成探索并发布或生成候选规则", 409)
        if collector["activeOperationId"]:
            active = db.get_operation(collector["activeOperationId"])
            if active and active["status"] not in TERMINAL:
                return platform_error(request, "OPERATION_ALREADY_ACTIVE", "Collector 已有进行中的异步任务", 409)
        network.plan(db, collector_id, bool(profiles.collector_ref(collector)), db.conn)
        ai_run_id = stable_id("ai_run", uuid.uuid4().hex, 32)
        ai_run = {
            "id": ai_run_id,
            "collectorId": collector_id,
            "collectorName": collector["name"],
            "sourceUrl": collector["sourceUrl"],
            "kind": "rule_repair",
            "trigger": "repair",
            "initiatedBy": request.state.auth_user["id"] if request.state.auth_user else "system",
        }
        if note:
            ai_run["note"] = note
        operation = db.create_async_command(
            kind="explore",
            audit=request_audit(request),
            collector_id=collector_id,
            expected_source_digest=source_execution_digest(collector),
            resource_type="collector",
            resource_id=collector_id,
            job_payload={
                "collectorId": collector_id,
                "previousStatus": collector["status"],
                "aiRunId": ai_run_id,
                "repair": True,
                "guidance": note,
            },
            collector_changes={"status": "exploring", "updatedAt": utc_now()},
            ai_run=ai_run,
        )
        response.headers["Location"] = operation["statusUrl"]
        db.record(scope, idempotency_key, replay_body, 202, operation)
        return operation


@router.post("/api/v1/collectors/{collector_id}/publish")
def publish_rule(
    collector_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required={"reviewDecisions"})
    if body_error:
        return body_error
    scope = f"POST:/collectors/{collector_id}/publish"
    with deps.services.store.command(collector_id) as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        collector = db.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        try:
            published = publish_reviewed(db, collector, body.get("reviewDecisions"), request_audit(request))
        except proposals.Error:
            return platform_error(
                request, "REVIEW_DECISION_INVALID", "每个候选字段都必须具有有效的审核决定", 409, pointer="/reviewDecisions"
            )
        except IntegrityError as exc:
            return platform_error(request, exc.code, str(exc), 409)
        db.record(scope, idempotency_key, body, 200, published)
        return published
