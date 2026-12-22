import asyncio
import copy
import csv
import io
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, asynccontextmanager, suppress
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, TextIO
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
import uvicorn
from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import AfterValidator
from starlette.background import BackgroundTask

from extrio import agent_tokens, analytics, proposals, snapshots, storage_sinks
from extrio.auth import (
    ROLE_ADMINISTRATOR,
    ROLE_ENGINEER,
    ROLE_REVIEWER,
    hash_password,
    new_session,
    session_token_hash,
    validate_display_name,
    validate_password,
    validate_role,
    validate_username,
    verify_password,
)
from extrio.collection_fields import validate_field_draft
from extrio.collector_lifecycle import (
    LifecycleError,
    definition_command,
    lifecycle_command,
    lifecycle_plan,
    reassignment_command,
    reassignment_plan,
    require_active,
    source_execution_digest,
)
from extrio.config import get_settings
from extrio.contracts import ContractBundle
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.demo import router as demo_router
from extrio.evidence import EvidenceBundleError, build_evidence_bundle
from extrio.harvest import discover_records_from_spec, make_item
from extrio.instance_guard import instance_lock
from extrio.integrity import (
    IntegrityError,
    LocalEd25519Signer,
    build_rule_attestation,
    calculate_rule_digest,
    digest_value,
    immutable_rule_version,
    verify_rule_attestation,
)
from extrio.local_evidence import evidence_status
from extrio.metrics import METRICS_CONTENT_TYPE, render_metrics
from extrio.runtime_health import deployment_digest, runtime_status
from extrio.security import SourceUrlError, normalize_source_url, trusted_client_identity
from extrio.store import (
    DEFAULT_COLLECTION_POLICY,
    EXPORT_ITEMS_CAP,
    AuthSetupComplete,
    IdempotencyConflict,
    InvalidCursor,
    Store,
    UsernameTaken,
    payload_hash,
    stable_id,
)
from extrio.store_dialect import DialectConnection

settings = get_settings()
store = Store(settings.database_path, database_url=settings.database_url or "")
contracts = ContractBundle(settings.contracts_path)
rule_signer = LocalEd25519Signer(settings.signing_private_key_path, settings.signing_key_id)
credential_cipher = CredentialCipher(settings.credential_encryption_key_path)
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out"}
ALLOWED_MODEL_PROVIDERS = {"openai", "deepseek", "qwen", "custom"}
MODEL_PROVIDER_NAMES = {"openai": "OpenAI", "deepseek": "DeepSeek", "qwen": "阿里云百炼", "custom": "OpenAI 兼容服务"}
mutation_lock = threading.RLock()
logger = logging.getLogger(__name__)


async def schedule_dispatch_loop() -> None:
    while True:
        try:
            with mutation_lock:
                store.claim_due_schedules()
            for occurrence in store.pending_schedule_occurrences():
                try:
                    dispatch_schedule_occurrence(occurrence)
                except Exception:
                    logger.exception("Schedule occurrence dispatch failed: %s", occurrence["occurrenceKey"])
        except Exception:  # noqa: BLE001
            logger.exception("Schedule dispatch failed")
        await asyncio.sleep(settings.schedule_poll_seconds)


async def recovery_dispatch_loop() -> None:
    from extrio.bounded_recovery import tick

    while True:
        try:
            tick(store, create_run_operation)
        except Exception:
            logger.exception('Bounded recovery dispatch failed; no success inferred')
        await asyncio.sleep(settings.schedule_poll_seconds)


def dispatch_schedule_occurrence(occurrence: dict[str, Any]) -> None:
    from extrio.collection_workflows import lock_collector

    with store.transaction() as connection:
        blocker = None
        try:
            lock_collector(store, connection, occurrence["collectorId"])
        except LifecycleError as exc:
            blocker = exc
        row = connection.execute(
            "SELECT status FROM schedule_occurrences WHERE occurrence_key=?"
            + (" FOR UPDATE" if store.dialect.name == "postgresql" else ""),
            (occurrence["occurrenceKey"],),
        ).fetchone()
        if not row or row["status"] != "claimed":
            return
        try:
            if blocker:
                raise blocker
            schedule = store._decode(connection.execute(
                "SELECT data FROM collector_schedules WHERE id=? AND collector_id=?",
                (occurrence["scheduleId"], occurrence["collectorId"]),
            ).fetchone())
            if not schedule or not schedule["enabled"]:
                raise RunStartError("SCHEDULE_DISABLED", "Schedule is disabled")
            seed = f"{schedule['id']}\n{schedule['revision']}\n{occurrence['scheduledAt']}"
            if occurrence["occurrenceKey"] != f"occurrence_{payload_hash(seed)[:32]}":
                raise RunStartError("SCHEDULE_CHANGED", "Schedule revision changed")
            operation = create_run_operation(occurrence["collectorId"], connection)
        except (RunStartError, LifecycleError) as exc:
            store.finish_schedule_occurrence(
                occurrence["occurrenceKey"], status="skipped", run_id=None, reason=exc.code, connection=connection,
            )
        else:
            # The job and its receipt commit together; an interrupted dispatch remains pending.
            store.finish_schedule_occurrence(
                occurrence["occurrenceKey"], status="dispatched", run_id=operation["resourceId"], reason=None, connection=connection,
            )


def persist_published_rule(
    collector: dict[str, Any],
    *,
    rule_version_id: str,
    review_decisions: dict[str, str],
    request_id: str,
    actor_id: str,
    action: str = "rule.published",
    command_store=None,
    audit_details=None,
) -> dict[str, Any]:
    publishing_store = command_store or store
    rule_signer.validate_registered_identity(publishing_store)
    rule_version = immutable_rule_version(
        collector_id=collector["id"],
        spec=collector["candidate"]["gatherSpec"],
        rule_version_id=rule_version_id,
        tenant_id=settings.tenant_id,
    )
    signing_key = publishing_store.ensure_signing_key(rule_signer.trust_record(tenant_id=settings.tenant_id, revision=1))
    if signing_key["status"] != "trusted":
        raise IntegrityError("configured signing key is not trusted for publishing")
    attestation = build_rule_attestation(
        spec=rule_version["gatherSpec"],
        rule_version_id=rule_version_id,
        review_decisions=review_decisions,
        signer=rule_signer,
        contracts=contracts,
        tenant_id=settings.tenant_id,
        reviewer_subject_id=actor_id,
    )
    rule_version["ruleDigest"] = attestation["ruleDigest"]
    candidate = copy.deepcopy(collector["candidate"])
    candidate["gatherSpec"] = rule_version["gatherSpec"]
    candidate["digest"] = digest_value(rule_version["gatherSpec"])
    return publishing_store.publish_rule_bundle(
        collector_id=collector["id"],
        expected_source_digest=source_execution_digest(collector),
        rule_version=rule_version,
        attestation=attestation,
        collector_changes={
            "status": "published",
            "activeRuleVersion": rule_version_id,
            "reviewDecisions": review_decisions,
            "candidate": candidate,
            "updatedAt": "刚刚",
        },
        audit={
            "actorId": actor_id,
            "action": action,
            "requestId": request_id,
            "details": {**(audit_details or {}), "attestationId": attestation["attestationId"], "keyId": attestation["keyId"]},
        },
    )


def verified_run_integrity(collector: dict[str, Any], connection: DialectConnection | None = None) -> dict[str, Any]:
    rule_version_id = collector.get("activeRuleVersion")
    rule_version = store.get_rule_version(rule_version_id, connection) if rule_version_id else None
    attestation = store.latest_rule_attestation(rule_version_id, connection) if rule_version_id else None
    signing_key = store.get_signing_key(attestation["keyId"], connection) if attestation else None
    if not rule_version or not attestation or not signing_key:
        raise IntegrityError("published rule does not have a complete integrity bundle")
    verified = verify_rule_attestation(
        spec=rule_version["gatherSpec"],
        attestation=attestation,
        signing_key=signing_key,
        contracts=contracts,
        expected_rule_version_id=rule_version_id,
        expected_tenant_id=settings.tenant_id,
    )
    return {**verified, "ruleVersionId": rule_version_id}


def next_rule_version_id(collector_id: str, version: int) -> str:
    token = collector_id.removeprefix("collector_")
    suffix = f"_v{version}"
    return f"rule_{token[: 128 - len('rule_') - len(suffix)]}{suffix}"


def platform_error(
    request: Request,
    code: str,
    message: str,
    status_code: int,
    *,
    pointer: str | None = None,
    retryable: bool = False,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:16]}")
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "requestId": request_id, "retryable": retryable, "pointer": pointer, "details": {}},
        headers={"X-Request-ID": request_id},
    )


def page(items: list[dict[str, Any]], limit: int = 50) -> dict[str, Any]:
    return {"items": items[:limit], "page": {"nextCursor": None}}


def model_setting_view(value: dict[str, Any] | None = None) -> dict[str, Any]:
    configured = value or {
        "provider": settings.model_provider,
        "baseUrl": settings.model_base_url,
        "model": settings.model_name,
        "secretRef": settings.model_secret_ref,
        "updatedAt": None,
    }
    secret_ref = str(configured.get("secretRef", ""))
    secret_name = secret_ref.removeprefix("env:") if secret_ref.startswith("env:") else ""
    return {
        "provider": configured.get("provider", "openai"),
        "baseUrl": configured.get("baseUrl", ""),
        "model": configured.get("model", ""),
        "secretRef": secret_ref,
        "secretConfigured": bool(secret_name and os.getenv(secret_name)),
        "updatedAt": configured.get("updatedAt"),
    }


def provider_credentials() -> dict[str, str]:
    stored = store.get_platform_setting("model-provider-credentials") or {}
    credentials = stored.get("credentials", {})
    return credentials if isinstance(credentials, dict) else {}


def model_configuration_view(value: dict[str, Any] | None = None) -> dict[str, Any]:
    configured = value
    if configured is None:
        legacy = store.get_platform_setting("model")
        provider = legacy or {
            "provider": settings.model_provider,
            "baseUrl": settings.model_base_url,
            "model": settings.model_name,
            "secretRef": settings.model_secret_ref,
            "updatedAt": None,
        }
        provider_id = "provider_default"
        model_id = "model_default"
        configured = {
            "providers": [
                {
                    "id": provider_id,
                    "name": MODEL_PROVIDER_NAMES.get(str(provider.get("provider", "openai")), "模型供应商"),
                    "provider": provider.get("provider", "openai"),
                    "baseUrl": provider.get("baseUrl", ""),
                    "secretRef": provider.get("secretRef", ""),
                    "enabled": True,
                    "updatedAt": provider.get("updatedAt"),
                }
            ],
            "models": (
                [
                    {
                        "id": model_id,
                        "providerId": provider_id,
                        "modelId": provider.get("model", ""),
                        "enabled": True,
                        "updatedAt": provider.get("updatedAt"),
                    }
                ]
                if provider.get("model")
                else []
            ),
            "defaultModelId": model_id if provider.get("model") else None,
            "updatedAt": provider.get("updatedAt"),
        }

    encrypted_credentials = provider_credentials()
    default_model_id = configured.get("defaultModelId")
    providers = []
    for provider in configured.get("providers", []):
        secret_ref = str(provider.get("secretRef", ""))
        secret_name = secret_ref.removeprefix("env:") if secret_ref.startswith("env:") else ""
        providers.append(
            {
                "id": provider.get("id", ""),
                "name": provider.get("name", ""),
                "provider": provider.get("provider", "openai"),
                "baseUrl": provider.get("baseUrl", ""),
                "enabled": provider.get("enabled", True),
                "credentialConfigured": credential_cipher.can_decrypt(encrypted_credentials.get(str(provider.get("id", ""))))
                or bool(secret_name and os.getenv(secret_name)),
                "updatedAt": provider.get("updatedAt", configured.get("updatedAt")),
            }
        )
    models = [
        {
            **model,
            "isDefault": model.get("id") == default_model_id,
            "updatedAt": model.get("updatedAt", configured.get("updatedAt")),
        }
        for model in configured.get("models", [])
    ]
    return {
        "providers": providers,
        "models": models,
        "defaultModelId": default_model_id,
        "updatedAt": configured.get("updatedAt"),
    }


def validate_model_configuration(body: dict[str, Any], request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    providers = body.get("providers")
    models = body.get("models")
    default_model_id = body.get("defaultModelId")
    if not isinstance(providers, list) or not isinstance(models, list):
        return None, platform_error(request, "VALIDATION_FAILED", "供应商与模型必须是数组", 422, pointer="/providers")

    provider_ids: set[str] = set()
    provider_names: set[str] = set()
    normalized_providers = []
    for index, provider in enumerate(providers):
        pointer = f"/providers/{index}"
        required_fields = {"id", "name", "provider", "baseUrl", "enabled"}
        allowed_fields = required_fields | {"apiKey"}
        if not isinstance(provider, dict) or not required_fields.issubset(provider) or not set(provider).issubset(allowed_fields):
            return None, platform_error(request, "VALIDATION_FAILED", "供应商字段与 API 合同不一致", 422, pointer=pointer)
        provider_id = str(provider.get("id", "")).strip()
        name = str(provider.get("name", "")).strip()
        provider_type = str(provider.get("provider", "")).strip()
        base_url = str(provider.get("baseUrl", "")).strip().rstrip("/")
        api_key_value = provider.get("apiKey")
        if api_key_value is not None and not isinstance(api_key_value, str):
            return None, platform_error(request, "VALIDATION_FAILED", "API Key 必须是字符串", 422, pointer=f"{pointer}/apiKey")
        api_key = api_key_value.strip() if isinstance(api_key_value, str) else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,128}", provider_id) or provider_id in provider_ids:
            return None, platform_error(request, "VALIDATION_FAILED", "供应商 ID 无效或重复", 422, pointer=f"{pointer}/id")
        if not name or name.casefold() in provider_names:
            return None, platform_error(request, "VALIDATION_FAILED", "供应商名称不能为空或重复", 422, pointer=f"{pointer}/name")
        if provider_type not in ALLOWED_MODEL_PROVIDERS:
            return None, platform_error(request, "VALIDATION_FAILED", "不支持的模型供应商", 422, pointer=f"{pointer}/provider")
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            return None, platform_error(
                request, "VALIDATION_FAILED", "模型 API 地址必须是有效的 HTTPS URL", 422, pointer=f"{pointer}/baseUrl"
            )
        if not isinstance(provider.get("enabled"), bool):
            return None, platform_error(request, "VALIDATION_FAILED", "供应商启用状态必须是布尔值", 422, pointer=f"{pointer}/enabled")
        provider_ids.add(provider_id)
        provider_names.add(name.casefold())
        normalized_providers.append(
            {
                "id": provider_id,
                "name": name,
                "provider": provider_type,
                "baseUrl": base_url,
                "enabled": provider["enabled"],
                "apiKey": api_key or None,
            }
        )

    model_ids: set[str] = set()
    provider_model_ids: set[tuple[str, str]] = set()
    normalized_models = []
    for index, model in enumerate(models):
        pointer = f"/models/{index}"
        required_model_fields = {"id", "providerId", "modelId", "enabled"}
        if (
            not isinstance(model, dict)
            or not required_model_fields.issubset(model)
            or not set(model).issubset(required_model_fields | {"limits"})
        ):
            return None, platform_error(request, "VALIDATION_FAILED", "模型字段与 API 合同不一致", 422, pointer=pointer)
        model_id = str(model.get("id", "")).strip()
        provider_id = str(model.get("providerId", "")).strip()
        provider_model_id = str(model.get("modelId", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,128}", model_id) or model_id in model_ids:
            return None, platform_error(request, "VALIDATION_FAILED", "模型配置 ID 无效或重复", 422, pointer=f"{pointer}/id")
        if provider_id not in provider_ids:
            return None, platform_error(request, "VALIDATION_FAILED", "模型引用的供应商不存在", 422, pointer=f"{pointer}/providerId")
        if not provider_model_id or (provider_id, provider_model_id.casefold()) in provider_model_ids:
            return None, platform_error(
                request, "VALIDATION_FAILED", "同一供应商下的模型 ID 不能为空或重复", 422, pointer=f"{pointer}/modelId"
            )
        if not isinstance(model.get("enabled"), bool):
            return None, platform_error(request, "VALIDATION_FAILED", "模型启用状态必须是布尔值", 422, pointer=f"{pointer}/enabled")
        if "limits" in model:
            from extrio.model_budget import ModelLimits

            limits = model["limits"]
            fields = {"contextTokens", "maxInputTokens", "maxOutputTokens", "reasoningTokens"}
            valid = isinstance(limits, dict) and set(limits) == fields and all(type(value) is int for value in limits.values())
            if valid:
                context = limits["contextTokens"]
                valid = (
                    4096 <= context <= 2_000_000
                    and 1 <= limits["maxInputTokens"] <= context
                    and 256 <= limits["maxOutputTokens"] <= context
                    and 0 <= limits["reasoningTokens"] <= context
                    and ModelLimits.from_config(limits).input_budget() > 0
                )
            if not valid:
                return None, platform_error(
                    request,
                    "VALIDATION_FAILED",
                    "模型上下文、输入、输出与推理预留预算无效",
                    422,
                    pointer=f"{pointer}/limits",
                )
        model_ids.add(model_id)
        provider_model_ids.add((provider_id, provider_model_id.casefold()))
        normalized_models.append(
            {
                "id": model_id,
                "providerId": provider_id,
                "modelId": provider_model_id,
                "enabled": model["enabled"],
                **({"limits": model["limits"]} if "limits" in model else {}),
            }
        )

    if default_model_id is not None:
        default = next((model for model in normalized_models if model["id"] == default_model_id), None)
        provider = next((row for row in normalized_providers if default and row["id"] == default["providerId"]), None)
        if not default or not default["enabled"] or not provider or not provider["enabled"]:
            return None, platform_error(
                request, "VALIDATION_FAILED", "默认模型必须来自已启用的供应商和模型", 422, pointer="/defaultModelId"
            )

    return {
        "providers": normalized_providers,
        "models": normalized_models,
        "defaultModelId": default_model_id,
    }, None


def legacy_model_setting_from_configuration(configured: dict[str, Any]) -> dict[str, Any]:
    view = model_configuration_view(configured)
    model = next((row for row in view["models"] if row["id"] == view["defaultModelId"]), None)
    provider = next((row for row in view["providers"] if model and row["id"] == model["providerId"]), None)
    provider = provider or next(iter(view["providers"]), None)
    return {
        "provider": provider["provider"] if provider else "openai",
        "baseUrl": provider["baseUrl"] if provider else "",
        "model": model["modelId"] if model else "",
        "secretRef": "",
        "secretConfigured": provider["credentialConfigured"] if provider else False,
        "updatedAt": view["updatedAt"],
    }


def require_idempotency(request: Request, key: str | None) -> JSONResponse | None:
    if not key or not 16 <= len(key) <= 128:
        return platform_error(request, "IDEMPOTENCY_KEY_REQUIRED", "缺少有效的 Idempotency-Key", 400, pointer="/headers/Idempotency-Key")
    return None


def replay(scope: str, key: str, body: Any, request: Request) -> JSONResponse | None:
    try:
        result = store.idempotency_replay(scope, key, body)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
    if result is None:
        return None
    status, value = result
    return JSONResponse(value, status_code=status, headers={"X-Request-ID": request.state.request_id, "Idempotency-Replayed": "true"})


def remember(scope: str, key: str, body: Any, status: int, value: dict[str, Any]) -> None:
    store.remember_idempotency(scope, key, body, status, value)


async def read_contract_body(
    request: Request,
    *,
    required: set[str],
    optional: set[str] | None = None,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return None, platform_error(request, "VALIDATION_FAILED", "请求体必须是有效 JSON 对象", 422, pointer="/")
    fields = set(body) if isinstance(body, dict) else set()
    allowed = required | (optional or set())
    if not isinstance(body, dict) or not required.issubset(fields) or not fields.issubset(allowed):
        return None, platform_error(request, "VALIDATION_FAILED", "请求字段与 API 合同不一致", 422, pointer="/")
    return body, None


@asynccontextmanager
async def active_lifespan(_app: FastAPI):
    store.initialize()
    _app.state.deployment_digest = deployment_digest(settings)
    if settings.seed_demo and not store.list_collectors():
        with store.connect() as connection:
            has_deleted_sources = connection.execute("SELECT 1 FROM deleted_collectors LIMIT 1").fetchone()
        if not has_deleted_sources:
            store.create_collector(
                "北京市公共资源交易演示源",
                "采集公开招标公告，提取项目名称、采购单位、发布日期、预算、详情链接和公告正文。",
                f"http://{settings.host}:{settings.port}/demo/tenders",
                settings.host,
            )
    if settings.seed_demo:
        for collector in store.list_collectors():
            if (
                collector.get("status") == "published"
                and collector.get("activeRuleVersion")
                and collector.get("candidate")
                and store.get_rule_version(collector["activeRuleVersion"]) is None
            ):
                persist_published_rule(
                    collector,
                    rule_version_id=collector["activeRuleVersion"],
                    review_decisions=collector.get("reviewDecisions") or {},
                    request_id="startup_integrity_migration",
                    actor_id="system_startup",
                    action="rule.integrity_bootstrapped",
                )
    schedule_task = asyncio.create_task(schedule_dispatch_loop())
    recovery_task = asyncio.create_task(recovery_dispatch_loop())
    try:
        yield
    finally:
        schedule_task.cancel()
        recovery_task.cancel()
        with suppress(asyncio.CancelledError):
            await schedule_task
        with suppress(asyncio.CancelledError):
            await recovery_task


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with instance_lock(settings.artifact_path):
        try:
            async with active_lifespan(_app):
                yield
        finally:
            store.close()


class ScopeDenied(Exception):
    pass


async def enforce_agent_scope(request: Request):
    actor = request.state.auth_user
    if actor and actor.get("agentTokenId"):
        if not agent_tokens.permitted(request.method, request.scope["route"].path, actor["scopes"]):
            raise ScopeDenied
    elif not settings.auth_enabled and request.url.path.startswith("/api/v1/agent-tokens"):
        raise AuthRequired


app = FastAPI(
    dependencies=[Depends(enforce_agent_scope)],
    title="Extrio Control Plane API",
    version=str(contracts.openapi["info"]["version"]),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    expose_headers=["Location", "Retry-After", "X-Request-ID", "Idempotency-Replayed"],
)
app.include_router(demo_router)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    incoming = request.headers.get("X-Request-ID", "")
    request.state.request_id = incoming if re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", incoming) else f"req_{uuid.uuid4().hex[:20]}"

    request.state.auth_user = None
    if "authorization" in request.headers and request.method != "OPTIONS":
        scheme, _, token = request.headers["authorization"].partition(" ")
        if len(request.headers.getlist("authorization")) == 1 and scheme.lower() == "bearer" and re.fullmatch(
            r"ext_[A-Za-z0-9_-]{16,128}", token
        ):
            request.state.auth_user = await asyncio.to_thread(agent_tokens.authenticate, store, token)
        if request.state.auth_user is None:
            return platform_error(request, "AUTH_REQUIRED", "Agent Token 无效、已过期或已撤销", 401)
        # FastAPI's built-in docs and other non-APIRoutes skip route dependencies.
        if request.url.path not in {"/healthz", "/readyz"} and not request.url.path.startswith("/api/v1/"):
            return await scope_denied(request, ScopeDenied())
    elif not settings.auth_enabled:
        request.state.auth_user = {
            "id": "user_local_development",
            "username": "local",
            "displayName": "Local Administrator",
            "role": "administrator",
            "enabled": True,
        }
    else:
        token = request.cookies.get(settings.auth_cookie_name, "")
        if token:
            session_user = store.get_auth_session(session_token_hash(token))
            if session_user is not None and not session_user.get("enabled", True):
                # Disabled accounts lose their sessions immediately; the request is unauthenticated.
                store.delete_auth_session(session_token_hash(token))
                session_user = None
            request.state.auth_user = session_user

        public_path = (
            request.url.path in {"/healthz", "/readyz", "/robots.txt"}
            or request.url.path == "/metrics"
            or request.url.path.startswith("/demo/")
            or request.url.path
            in {
                "/api/v1/auth/state",
                "/api/v1/auth/setup",
                "/api/v1/auth/login",
            }
        )
        if request.method != "OPTIONS" and not public_path and request.state.auth_user is None:
            return platform_error(request, "AUTH_REQUIRED", "请先登录", 401)

    if settings.auth_enabled:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            fetch_site = request.headers.get("Sec-Fetch-Site")
            if fetch_site not in {None, "same-origin", "none"}:
                return platform_error(request, "FORBIDDEN", "请求来源不受信任", 403)
            origin = request.headers.get("Origin")
            if origin and origin not in settings.cors_origin_list:
                return platform_error(request, "FORBIDDEN", "请求来源不受信任", 403)

    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    location = exc.errors()[0].get("loc", ()) if exc.errors() else ()
    pointer = "/" + "/".join(str(part) for part in location)
    return platform_error(request, "VALIDATION_FAILED", "请求不符合 API 合同", 422, pointer=pointer)


@app.exception_handler(Exception)
async def internal_error(request: Request, exc: Exception):
    return platform_error(request, "INTERNAL_ERROR", "服务内部错误", 500, retryable=True)


class AuthRequired(Exception):
    """Raised by role guards when no session user is resolved (defensive; middleware 401s first)."""


class RoleDenied(Exception):
    """Raised by role guards when the authenticated user lacks a required role."""

    def __init__(self, required: tuple[str, ...]):
        super().__init__("、".join(required))
        self.required = required


# Role matrix (v0.4): GETs stay open to any authenticated user; mutations require roles.
ADMIN_ONLY = (ROLE_ADMINISTRATOR,)
ENGINEER_OR_ADMIN = (ROLE_ENGINEER, ROLE_ADMINISTRATOR)
REVIEWER_OR_ADMIN = (ROLE_REVIEWER, ROLE_ADMINISTRATOR)


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return platform_error(request, "AUTH_REQUIRED", "请先登录", 401)


@app.exception_handler(RoleDenied)
async def role_denied_handler(request: Request, exc: RoleDenied):
    required = "、".join(exc.required)
    return platform_error(request, "FORBIDDEN", f"当前角色无权执行该操作，需要 {required} 角色", 403)


def require_roles(*roles: str):
    """Dependency factory enforcing that the authenticated user holds one of ``roles``.

    The local development profile resolves a synthetic administrator. Explicit
    bearer credentials always retain their assigned role.
    """

    def dependency(request: Request) -> None:
        user = request.state.auth_user
        if user is None:
            raise AuthRequired
        if str(user.get("role")) not in roles:
            raise RoleDenied(roles)

    return Depends(dependency)


@app.exception_handler(ScopeDenied)
async def scope_denied(request: Request, exc: ScopeDenied):
    return platform_error(request, "FORBIDDEN", "Agent Token 未获此操作的作用域授权", 403)


@app.get("/api/v1/agent-identity")
def agent_identity(request: Request):
    if not request.state.auth_user.get("agentTokenId"):
        raise AuthRequired
    return request.state.auth_user


@app.get("/api/v1/agent-tokens", dependencies=[require_roles(*ADMIN_ONLY)])
def list_agent_tokens():
    return {"items": agent_tokens.list_tokens(store)}


@app.post("/api/v1/agent-tokens", status_code=201, dependencies=[require_roles(*ADMIN_ONLY)])
def issue_agent_token(request: Request, response: Response, spec: agent_tokens.TokenRequest,
                      idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    response.headers["Cache-Control"] = "no-store"
    if idempotency_key is not None and (error := require_idempotency(request, idempotency_key)):
        return error
    try:
        return agent_tokens.issue(store, spec, request_audit(request), idempotency_key)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "此请求已签发 Token，无法再次显示明文", 409)


@app.post("/api/v1/agent-tokens/{token_id}/revoke", dependencies=[require_roles(*ADMIN_ONLY)])
def revoke_agent_token(token_id: str, request: Request):
    result = agent_tokens.revoke(store, token_id, request_audit(request))
    return result or platform_error(request, "AGENT_TOKEN_NOT_FOUND", "Agent Token 不存在", 404)


@app.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
def demo_robots():
    return "User-agent: *\nAllow: /demo/\nDisallow: /\n"


@app.get("/healthz", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok", "contract": "extrio.control-plane.v1"}


@app.get("/readyz", include_in_schema=False)
def readiness():
    try:
        state = runtime_status(store, app.state.deployment_digest, settings)
    except Exception:
        return JSONResponse({"ready": False}, status_code=503)
    return JSONResponse({"ready": state["ready"]}, status_code=200 if state["ready"] else 503)


@app.get("/api/v1/runtime")
def runtime_diagnostics():
    return runtime_status(store, app.state.deployment_digest, settings)


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Prometheus scrape endpoint; public only when explicitly enabled."""

    if not settings.metrics_enabled:
        return Response(status_code=404)
    return Response(render_metrics(store), media_type=METRICS_CONTENT_TYPE)


def auth_state_view(request: Request) -> dict[str, Any]:
    return {
        "authEnabled": settings.auth_enabled,
        "setupRequired": settings.auth_enabled and store.auth_setup_required(),
        "authenticated": request.state.auth_user is not None,
        "user": request.state.auth_user,
    }


def authenticated_response(request: Request, user: dict[str, Any], expected_password_hash: str | None = None) -> JSONResponse:
    token, token_hash, expires_at = new_session(settings.auth_session_hours)
    try:
        store.create_auth_session(
            token_hash=token_hash, user_id=user["id"], expires_at=expires_at, expected_password_hash=expected_password_hash
        )
    except ValueError as exc:
        if str(exc) != "AUTH_CREDENTIALS_CHANGED":
            raise
        request.state.auth_user = None
        return platform_error(request, "INVALID_CREDENTIALS", "用户名或密码不正确", 401)
    response = JSONResponse({**auth_state_view(request), "setupRequired": False, "authenticated": True, "user": user})
    response.set_cookie(
        settings.auth_cookie_name,
        token,
        max_age=settings.auth_session_hours * 3600,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="strict",
        path="/",
    )
    return response


@app.get("/api/v1/auth/state")
def get_auth_state(request: Request):
    return auth_state_view(request)


@app.post("/api/v1/auth/setup")
async def setup_auth(request: Request):
    if not settings.auth_enabled:
        return platform_error(request, "FORBIDDEN", "当前部署未启用身份认证", 409)
    body, body_error = await read_contract_body(request, required={"username", "password"}, optional={"displayName"})
    if body_error:
        return body_error
    try:
        username = validate_username(body["username"])
        password = validate_password(body["password"])
        display_name = validate_display_name(body.get("displayName"), username)
        password_hash = hash_password(password)
        user = store.create_first_auth_user(
            username=username,
            display_name=display_name,
            password_hash=password_hash,
        )
    except ValueError as exc:
        return platform_error(request, "VALIDATION_FAILED", str(exc), 422)
    except AuthSetupComplete:
        return platform_error(request, "SETUP_ALREADY_COMPLETED", "管理员初始化已经完成", 409)
    request.state.auth_user = user
    return authenticated_response(request, user, password_hash)


@app.post("/api/v1/auth/login")
async def login(request: Request):
    if not settings.auth_enabled:
        return platform_error(request, "FORBIDDEN", "当前部署未启用身份认证", 409)
    body, body_error = await read_contract_body(request, required={"username", "password"})
    if body_error:
        return body_error
    username = str(body.get("username", "")).strip()
    client_host = trusted_client_identity(
        request.client.host if request.client else "unknown",
        request.headers.get("X-Forwarded-For", ""),
        settings.trusted_proxy_count,
    )
    if not store.allow_login(f"{client_host}:{username.casefold()}", settings.auth_login_limit):
        response = platform_error(request, "RATE_LIMITED", "登录尝试过于频繁，请稍后再试", 429, retryable=True)
        response.headers["Retry-After"] = "60"
        return response
    credentials = store.get_auth_credentials(username)
    password_valid = verify_password(str(body.get("password", "")), credentials.get("passwordHash") if credentials else None)
    if credentials is None or not password_valid or not credentials.get("enabled", True):
        return platform_error(request, "INVALID_CREDENTIALS", "用户名或密码不正确", 401)
    user = {key: value for key, value in credentials.items() if key != "passwordHash"}
    request.state.auth_user = user
    return authenticated_response(request, user, credentials["passwordHash"])


@app.post("/api/v1/auth/logout")
def logout(request: Request):
    token = request.cookies.get(settings.auth_cookie_name, "")
    if token:
        store.delete_auth_session(session_token_hash(token))
    request.state.auth_user = None
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(settings.auth_cookie_name, path="/", samesite="strict", secure=settings.auth_cookie_secure)
    return response


@app.get("/api/v1/users", dependencies=[require_roles(ROLE_ADMINISTRATOR)])
def list_users():
    return page(store.list_users())


@app.post("/api/v1/users", status_code=201, dependencies=[require_roles(ROLE_ADMINISTRATOR)])
async def create_user(
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"username", "password", "role"}, optional={"displayName"})
    if body_error:
        return body_error
    scope = "POST:/users"
    if found := replay(scope, idempotency_key, body, request):
        return found
    try:
        username = validate_username(body.get("username"))
        password = validate_password(body.get("password"))
        role = validate_role(body.get("role"))
        display_name = validate_display_name(body.get("displayName"), username)
    except ValueError as exc:
        return platform_error(request, "VALIDATION_FAILED", str(exc), 422)
    try:
        user = store.create_user(
            username=username,
            password_hash=hash_password(password),
            role=role,
            display_name=display_name,
        )
    except UsernameTaken:
        return platform_error(request, "USERNAME_TAKEN", "用户名已存在", 409, pointer="/username")
    response.headers["Location"] = f"/api/v1/users/{user['id']}"
    remember(scope, idempotency_key, body, 201, user)
    return user


@app.patch("/api/v1/users/{user_id}", dependencies=[require_roles(ROLE_ADMINISTRATOR)])
async def update_user(
    user_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required=set(), optional={"role", "displayName", "enabled", "password"})
    if body_error:
        return body_error
    scope = f"PATCH:/users/{user_id}"
    if found := replay(scope, idempotency_key, body, request):
        return found
    target = store.get_user(user_id)
    if target is None:
        return platform_error(request, "USER_NOT_FOUND", "用户不存在", 404)
    changes: dict[str, Any] = {}
    password_hash = None
    if "role" in body:
        try:
            changes["role"] = validate_role(body.get("role"))
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/role")
    if "displayName" in body:
        try:
            changes["display_name"] = validate_display_name(body.get("displayName"), target["username"])
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/displayName")
    if "enabled" in body:
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            return platform_error(request, "VALIDATION_FAILED", "enabled 必须是布尔值", 422, pointer="/enabled")
        changes["enabled"] = enabled
    if "password" in body:
        try:
            password_hash = hash_password(validate_password(body.get("password")))
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/password")
    if request.state.auth_user and request.state.auth_user.get("id") == user_id and changes.get("enabled") is False:
        return platform_error(request, "SELF_DISABLE", "不能禁用当前登录的账号", 409)
    demotes_last_administrator = (
        target["role"] == ROLE_ADMINISTRATOR
        and target["enabled"]
        and (("role" in changes and changes["role"] != ROLE_ADMINISTRATOR) or changes.get("enabled") is False)
        and store.count_active_administrators() <= 1
    )
    if demotes_last_administrator:
        return platform_error(request, "LAST_ADMINISTRATOR", "不能移除最后一个可用的管理员账号", 409)
    try:
        user = store.update_user(user_id, **changes) if changes else target
    except ValueError as exc:
        if str(exc) == "LAST_ADMINISTRATOR":
            return platform_error(request, "LAST_ADMINISTRATOR", "不能移除最后一个可用的管理员账号", 409)
        raise
    if password_hash is not None:
        store.update_user_password(user_id, password_hash)
        user = store.get_user(user_id)
    remember(scope, idempotency_key, body, 200, user)
    return user


@app.get("/gather-spec.schema.json", include_in_schema=False)
def gather_spec_schema() -> JSONResponse:
    return JSONResponse(contracts.gather_schema)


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
    return {"tenantId": settings.tenant_id, "actorId": request.state.auth_user["id"], "requestId": request.state.request_id}


@app.exception_handler(LifecycleError)
async def lifecycle_error(request: Request, exc: LifecycleError):
    code = str(exc)
    messages = {'SOURCE_RECOVERY_ACTIVE': '该来源主机已有有限恢复批次，冷却或执行结束前不能叠加请求',
        'RECOVERY_ALREADY_EXISTS': '该限流运行已有恢复批次，请查看既有记录',
        'RECOVERY_SEED_INVALID': '仅可从当前规则和策略下最新的限流运行及有效续跑进度创建恢复批次',
        'RECOVERY_NOT_FOUND': '恢复批次不存在', 'RUN_NOT_FOUND': '运行不存在'}
    return platform_error(request, code, messages.get(code, code),
                          404 if code in {'COLLECTOR_NOT_FOUND', 'COLLECTION_NOT_FOUND', 'RECOVERY_NOT_FOUND', 'RUN_NOT_FOUND'} else 409)


@app.get("/api/v1/collectors/{collector_id}/lifecycle")
def get_collector_lifecycle(collector_id: str, request: Request):
    try:
        return lifecycle_plan(store, collector_id)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@app.post("/api/v1/collectors/{collector_id}/lifecycle", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def manage_collector_lifecycle(
    collector_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, error = await read_contract_body(request, required={"action", "planDigest"})
    if error:
        return error
    if body["action"] not in ("archive", "restore", "delete") or not isinstance(body["planDigest"], str):
        return platform_error(request, "VALIDATION_FAILED", "Invalid lifecycle command", 422)
    try:
        status, value, repeated = lifecycle_command(store, collector_id, body, idempotency_key, request_audit(request))
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if repeated else {})
    except IdempotencyConflict as exc:
        return collection_workflow_error(request, exc)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@app.get("/api/v1/collectors/{collector_id}/reassignment")
def get_collector_reassignment(collector_id: str, request: Request, target_collection_id: str = Query(alias="targetCollectionId")):
    try:
        return reassignment_plan(store, collector_id, target_collection_id)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@app.post("/api/v1/collectors/{collector_id}/reassignment", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def reassign_collector(collector_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, error = await read_contract_body(request, required={"targetCollectionId", "planDigest", "confirmedChanges"})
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
        status, value, repeated = reassignment_command(store, collector_id, body, idempotency_key, request_audit(request))
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if repeated else {})
    except IdempotencyConflict as exc:
        return collection_workflow_error(request, exc)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


@app.get("/api/v1/collection-templates")
def collection_templates():
    from extrio.field_suggestions import TEMPLATES

    return {"items": TEMPLATES}


@app.get("/api/v1/collections/{collection_id}/field-suggestions")
def collection_field_suggestions(collection_id: str, request: Request):
    from extrio.field_suggestions import list_suggestions

    try:
        return {"items": list_suggestions(store, collection_id)}
    except ValueError as exc:
        return collection_workflow_error(request, exc)


@app.post("/api/v1/collections/{collection_id}/apply-template", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def apply_collection_template(
    collection_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    return await execute_field_workflow(request, collection_id, "apply-template", idempotency_key)


@app.post("/api/v1/collections/{collection_id}/field-suggestions", status_code=202, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def start_field_suggestion(collection_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await execute_field_workflow(request, collection_id, "field-suggestions", idempotency_key)


@app.post("/api/v1/collections/{collection_id}/field-suggestions/{suggestion_id}/apply", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def apply_field_suggestion(
    collection_id: str, suggestion_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    return await execute_field_workflow(request, collection_id, "apply-suggestion", idempotency_key, suggestion_id)


async def execute_field_workflow(request, collection_id, kind, key, suggestion_id=None):
    from extrio.field_suggestions import field_workflow_command

    if error := require_idempotency(request, key):
        return error
    extra = {"templateId"} if kind == "apply-template" else {"selectedKeys"} if kind == "apply-suggestion" else set()
    body, error = await read_contract_body(request, required={"revision"} | extra)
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
        status, value, replayed = field_workflow_command(store, collection_id, kind, body, key, request_audit(request), suggestion_id)
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if replayed else {})
    except (ValueError, IdempotencyConflict) as exc:
        return collection_workflow_error(request, exc)


@app.get("/api/v1/collections")
def list_collections(
    page_number: int | None = Query(None, alias="page", ge=1), limit: int = Query(50, ge=1, le=200),
    status: str = Query("active", pattern="^(active|archived|all)$"), q: str | None = Query(None, max_length=500),
    sort: str = Query("updated_desc", pattern="^(updated_asc|updated_desc)$"),
):
    if page_number is not None:
        from extrio.workspace_pagination import collection_page
        return collection_page(store, page_number, limit, status, q, sort)
    values = store.list_collections()
    return {"items": values, "total": len(values)}


@app.get("/api/v1/collections/{collection_id}/schema")
@app.get("/api/v1/collections/{collection_id}/summary")
def collection_schema(collection_id: str, request: Request):
    value = store.get_collection(collection_id)
    if value is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    version = value.get("activeVersion") or {}
    result = {"collectionId": collection_id, "name": value["name"], "versionId": value.get("activeVersionId"),
              "fields": version.get("fields", []), "identityFields": version.get("identityFields", [])}
    if not version:
        # Legacy datasets can have different published schemas per source.
        sources = [source for source in store.collection_sources(collection_id) if source.get("activeRuleVersion")]
        contracts = store.collection_source_contracts(sources, value)
        if contracts and all(row["fields"] == contracts[0]["fields"] for row in contracts):
            result["fields"] = contracts[0]["fields"]
            result["identityFields"] = [item["key"] for item in result["fields"] if item["identity"]]
        elif contracts:
            result["sourceFields"] = [{"collectorId": row["sourceId"], "fields": row["fields"]} for row in contracts]
    if request.url.path.endswith("/summary"):
        result.update(store.dataset_summary(collection_id))
    return result


@app.get("/api/v1/collections/{collection_id}")
def collection_detail(collection_id: str, request: Request):
    value = store.get_collection(collection_id)
    if value is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    sources = store.collection_sources(collection_id)
    return {
        **value,
        "sources": sources,
        "sourceContracts": store.collection_source_contracts(sources, value),
        "sourceCount": len(sources),
        "publishedSourceCount": sum(bool(source.get("activeRuleVersion")) for source in sources),
    }


async def execute_collection_command(request: Request, collection_id: str | None, key: str | None):
    if error := require_idempotency(request, key):
        return error
    method = request.method
    required = {"name", "intent"} if method == "POST" else {"revision"}
    optional = {"name", "intent", "status", "fieldDraft"} if method == "PATCH" else set()
    body, error = await read_contract_body(request, required=required, optional=optional)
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
        if request.state.auth_user.get("agentTokenId") and set(body) != {"revision", "fieldDraft"}:
            raise ScopeDenied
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
        status, value, replayed = store.collection_command(
            method,
            collection_id,
            body,
            key,
            audit={
                "tenantId": settings.tenant_id,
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


@app.post("/api/v1/collections", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def create_collection(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await execute_collection_command(request, None, idempotency_key)


@app.patch("/api/v1/collections/{collection_id}", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def update_collection(collection_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await execute_collection_command(request, collection_id, idempotency_key)


@app.delete("/api/v1/collections/{collection_id}", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def delete_collection(collection_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await execute_collection_command(request, collection_id, idempotency_key)


@app.post(
    "/api/v1/collections/{collection_id}/publish-version",
    status_code=201,
    dependencies=[require_roles(*REVIEWER_OR_ADMIN)],
)
async def publish_collection_version(
    collection_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    target = store.get_collection(collection_id)
    if target is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    body, error = await read_contract_body(request, required={"revision"}, optional={"note"})
    if error:
        return error
    if type(body["revision"]) is not int or body["revision"] < 1:
        return platform_error(request, "VALIDATION_FAILED", "revision 必须是正整数", 422, pointer="/revision")
    if "note" in body and (not isinstance(body["note"], str) or len(body["note"]) > 1000):
        return platform_error(request, "VALIDATION_FAILED", "版本说明必须是不超过 1000 字的字符串", 422, pointer="/note")

    try:
        status, value, replayed = store.publish_collection_version_command(
            collection_id,
            body,
            idempotency_key,
            audit={
                "tenantId": settings.tenant_id,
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


@app.get("/api/v1/collections/{collection_id}/versions")
def list_collection_versions(collection_id: str, request: Request):
    target = store.get_collection(collection_id)
    if target is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    items = store.list_collection_versions(collection_id)
    return {"collectionId": collection_id, "items": items, "total": len(items)}


@app.get("/api/v1/collections/{collection_id}/versions/{version_id}")
def get_collection_version(collection_id: str, version_id: str, request: Request):
    target = store.get_collection(collection_id)
    if target is None:
        return platform_error(request, "COLLECTION_NOT_FOUND", COLLECTION_ERRORS["COLLECTION_NOT_FOUND"][1], 404)
    version = store.get_collection_version(version_id)
    if version is None or version.get("collectionId") != collection_id:
        return platform_error(request, "VERSION_NOT_FOUND", COLLECTION_ERRORS["VERSION_NOT_FOUND"][1], 404)
    return version


@app.get("/api/v1/collectors")
def list_collectors(
    limit: int = Query(50, ge=1, le=200), lifecycle: str = Query("active", pattern="^(active|archived|all)$"),
    page_number: int | None = Query(None, alias="page", ge=1), q: str | None = Query(None, max_length=500),
    view: str = Query("all", pattern="^(all|attention|published)$"), collection_id: str | None = Query(None, alias="collectionId"),
):
    if page_number is not None:
        from extrio.workspace_pagination import collector_page
        return collector_page(store, page_number, limit, lifecycle, view, q, collection_id)
    return page([value for value in store.list_collectors() if lifecycle == "all" or value["lifecycle"] == lifecycle], limit)


@app.get("/api/v1/collectors/{collector_id}/collection-migration")
def get_collection_migration(collector_id: str, request: Request, target_version_id: str = Query(alias="targetVersionId")):
    from extrio.collection_workflows import migration_plan

    try:
        return migration_plan(store, collector_id, target_version_id)
    except ValueError as exc:
        return collection_workflow_error(request, exc)


@app.post("/api/v1/collectors/{collector_id}/collection-migration", dependencies=[require_roles(*REVIEWER_OR_ADMIN)])
async def migrate_collection_version(
    collector_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    return await execute_migration(request, collector_id, idempotency_key)


@app.post("/api/v1/collectors/{collector_id}/collection-migration/cancel", dependencies=[require_roles(*REVIEWER_OR_ADMIN)])
async def cancel_collection_migration(
    collector_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")
):
    return await execute_migration(request, collector_id, idempotency_key, cancel=True)


async def execute_migration(request, collector_id, key, *, cancel=False):
    from extrio.collection_workflows import migration_command

    if error := require_idempotency(request, key):
        return error
    body, error = await read_contract_body(
        request, required={"targetVersionId"} if cancel else {"targetVersionId", "planDigest", "confirmedChanges"}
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
        with mutation_lock:
            status, value, replayed = migration_command(store, collector_id, body, key, request_audit(request), cancel=cancel)
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if replayed else {})
    except (ValueError, IdempotencyConflict) as exc:
        return collection_workflow_error(request, exc)


@app.get("/api/v1/settings/model")
def get_model_setting():
    configured = store.get_platform_setting("model-configurations")
    return legacy_model_setting_from_configuration(configured) if configured else model_setting_view(store.get_platform_setting("model"))


@app.put("/api/v1/settings/model", dependencies=[require_roles(*ADMIN_ONLY)])
async def update_model_setting(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"provider", "baseUrl", "model", "secretRef"})
    if body_error:
        return body_error
    scope = "PUT:/settings/model"
    if found := replay(scope, idempotency_key, body, request):
        return found
    provider = str(body.get("provider", "")).strip()
    base_url = str(body.get("baseUrl", "")).strip().rstrip("/")
    model = str(body.get("model", "")).strip()
    secret_ref = str(body.get("secretRef", "")).strip()
    if provider not in ALLOWED_MODEL_PROVIDERS:
        return platform_error(request, "VALIDATION_FAILED", "不支持的模型供应商", 422, pointer="/provider")
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        return platform_error(request, "VALIDATION_FAILED", "模型 API 地址必须是有效的 HTTPS URL", 422, pointer="/baseUrl")
    if not model:
        return platform_error(request, "VALIDATION_FAILED", "模型 ID 不能为空", 422, pointer="/model")
    if not re.fullmatch(r"env:[A-Z][A-Z0-9_]{2,127}", secret_ref):
        return platform_error(request, "VALIDATION_FAILED", "密钥引用必须使用 env:VARIABLE_NAME 格式", 422, pointer="/secretRef")
    saved = store.save_platform_setting(
        "model",
        {"provider": provider, "baseUrl": base_url, "model": model, "secretRef": secret_ref},
    )
    store.save_platform_setting(
        "model-configurations",
        {
            "providers": [
                {
                    "id": "provider_legacy",
                    "name": MODEL_PROVIDER_NAMES.get(provider, "模型供应商"),
                    "provider": provider,
                    "baseUrl": base_url,
                    "secretRef": secret_ref,
                    "enabled": True,
                }
            ],
            "models": [{"id": "model_legacy", "providerId": "provider_legacy", "modelId": model, "enabled": True}],
            "defaultModelId": "model_legacy",
        },
    )
    value = model_setting_view(saved)
    remember(scope, idempotency_key, body, 200, value)
    return value


@app.get("/api/v1/settings/models")
def get_model_configuration():
    return model_configuration_view(store.get_platform_setting("model-configurations"))


@app.put("/api/v1/settings/models", dependencies=[require_roles(*ADMIN_ONLY)])
async def update_model_configuration(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"providers", "models", "defaultModelId"})
    if body_error:
        return body_error
    scope = "PUT:/settings/models"
    if found := replay(scope, idempotency_key, body, request):
        return found
    normalized, validation_error = validate_model_configuration(body, request)
    if validation_error:
        return validation_error
    existing_credentials = provider_credentials()
    try:
        validate_stored_credentials(store, credential_cipher)
    except (ValueError, OSError):
        return platform_error(request, "KEY_MATERIAL_UNAVAILABLE", "凭据密钥不可用，请管理员恢复原密钥", 503)
    existing_configuration = store.get_platform_setting("model-configurations") or {}
    legacy_secret_refs = {
        str(provider.get("id")): str(provider.get("secretRef"))
        for provider in existing_configuration.get("providers", [])
        if provider.get("secretRef")
    }
    if not existing_configuration and settings.model_secret_ref:
        legacy_secret_refs["provider_default"] = settings.model_secret_ref
    next_credentials: dict[str, str] = {}
    normalized_providers = []
    for provider in normalized["providers"]:
        api_key = provider.pop("apiKey", None)
        provider_id = provider["id"]
        if api_key:
            next_credentials[provider_id] = credential_cipher.encrypt(api_key)
        elif provider_id in existing_credentials:
            next_credentials[provider_id] = existing_credentials[provider_id]
        elif provider_id in legacy_secret_refs:
            provider["secretRef"] = legacy_secret_refs[provider_id]
        normalized_providers.append(provider)
    normalized["providers"] = normalized_providers
    store.save_platform_setting("model-provider-credentials", {"credentials": next_credentials})
    saved = store.save_platform_setting("model-configurations", normalized)
    value = model_configuration_view(saved)
    remember(scope, idempotency_key, body, 200, value)
    return value


@app.get("/api/v1/settings/platform")
def get_platform_settings():
    detail = store.get_platform_setting_value_detail("allowAnonymousHttp")
    if detail is None:
        return {"allowAnonymousHttp": store.effective_allow_http_public(), "updatedBy": None, "updatedAt": None}
    return {
        "allowAnonymousHttp": str(detail["value"]).strip().lower() == "true",
        "updatedBy": detail["updatedBy"],
        "updatedAt": detail["updatedAt"],
    }


@app.put("/api/v1/settings/platform", dependencies=[require_roles(*ADMIN_ONLY)])
async def update_platform_settings(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"allowAnonymousHttp"})
    if body_error:
        return body_error
    scope = "PUT:/settings/platform"
    if found := replay(scope, idempotency_key, body, request):
        return found
    flag = body.get("allowAnonymousHttp")
    if not isinstance(flag, bool):
        return platform_error(request, "VALIDATION_FAILED", "allowAnonymousHttp 必须是布尔值", 422, pointer="/allowAnonymousHttp")
    saved = store.set_platform_setting_value(
        "allowAnonymousHttp",
        "true" if flag else "false",
        updated_by=request.state.auth_user["id"] if request.state.auth_user else "system",
    )
    value = {
        "allowAnonymousHttp": saved["value"] == "true",
        "updatedBy": saved["updatedBy"],
        "updatedAt": saved["updatedAt"],
    }
    remember(scope, idempotency_key, body, 200, value)
    return value


@app.get("/api/v1/collectors/{collector_id}")
def get_collector(collector_id: str, request: Request):
    collector = store.get_collector(collector_id)
    if not collector:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    enriched = dict(collector)
    version_id = collector.get("pendingCollectionVersion") or collector.get("collectionVersion")
    version = store.get_collection_version(version_id)
    enriched["collectionFields"] = version["fields"] if version and version["collectionId"] == collector["collectionId"] else []
    if request.state.auth_user.get("agentTokenId") and collector.get("activeRuleVersion"):
        rule = store.get_rule_version(collector["activeRuleVersion"]) or {}
        spec = rule.get("gatherSpec", {})
        collect = spec.get("collect", {})
        fields = (collect.get("detail") or collect.get("list") or {}).get("fields", {})
        enriched["activeRule"] = {"ruleVersion": collector["activeRuleVersion"], "ruleDigest": spec.get("integrity", {}).get("ruleDigest"),
                                  "fields": [{"key": k, "required": bool(v.get("required"))} for k, v in fields.items()]}
    return enriched


@app.patch("/api/v1/collectors/{collector_id}", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def update_collector_definition(
    collector_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"name", "intent", "sourceUrl", "managementRevision"})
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
            body["sourceUrl"], allow_http_localhost=settings.allow_http_localhost, allow_http_public=store.effective_allow_http_public()
        )
    except SourceUrlError as exc:
        return platform_error(request, exc.code, str(exc), 422, pointer="/sourceUrl")
    try:
        status, value, repeated = definition_command(
            store,
            collector_id,
            body,
            idempotency_key,
            request_audit(request),
            {"name": body["name"].strip(), "intent": body["intent"].strip(), "sourceUrl": source_url, "sourceHost": source_host},
        )
        return JSONResponse(value, status_code=status, headers={"Idempotency-Replayed": "true"} if repeated else {})
    except IdempotencyConflict as exc:
        return collection_workflow_error(request, exc)
    except ValueError as exc:
        raise LifecycleError(str(exc)) from exc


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
) -> list[dict[str, Any]]:
    operation = next(
        (
            item
            for item in store.list_operations()
            if item.get("kind") == "explore"
            and item.get("resourceId") == collector["id"]
            and item.get("status") == "succeeded"
            and (settings.artifact_path / item["id"] / "list-001.html").exists()
        ),
        None,
    )
    if operation is None:
        raise ValueError("没有可用于验证手工规则的最近探索样本，请先重新生成规则")
    artifact_dir = settings.artifact_path / operation["id"]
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
            index = int(path.stem.removeprefix('detail-')) - 1
            if not 0 <= index < len(detail_urls):
                raise ValueError('详情证据文件缺少对应的采样 URL，不使用列表行序号推断来源')
            samples.append((detail_urls[index], path.read_text(encoding='utf-8')))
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

    accepted_index = next(index for index, item in enumerate(preview_items) if item['decision'] == 'accepted')
    evidence_url, evidence_html = samples[accepted_index]
    from extrio.harvest import field_evidence

    for field in candidate["fields"]:
        sample = accepted.get("extractedData", {}).get(field["key"], accepted.get(field["key"]))
        field["sample"] = "字段缺失" if sample is None else str(sample)[:240]
        field['evidence'] = field_evidence(candidate['gatherSpec'], field['key'], list_html, evidence_url, evidence_html)
        field["confidence"] = max(float(field.get("confidence", 0)), 0.9)
    return preview_items


@app.patch("/api/v1/collectors/{collector_id}/candidate-rule", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def update_candidate_rule(
    collector_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    required = {"listSelector", "detailLinkSelector", "pagination", "fields"}
    allowed = required | {"listFields", 'listDateSelector', 'officialResolutionVersion'}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return platform_error(request, "VALIDATION_FAILED", "请求体必须是有效 JSON 对象", 422, pointer="/")
    if not isinstance(body, dict) or not required.issubset(body) or not set(body).issubset(allowed):
        return platform_error(request, "VALIDATION_FAILED", "请求字段与 API 合同不一致", 422, pointer="/")
    with mutation_lock:
        scope = f"PATCH:/collectors/{collector_id}/candidate-rule"
        if found := replay(scope, idempotency_key, body, request):
            return found
        collector = store.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        require_active(collector)
        if collector.get("activeOperationId") or store.has_active_run(collector_id):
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
        if 'listDateSelector' in body:
            if mode != 'list_detail' or not _valid_selector(body['listDateSelector']):
                return platform_error(request, 'VALIDATION_FAILED', '列表日期必须是有效的两阶段 selector', 422)
            spec['collect']['list']['fields']['listPublishedAt'] = {
                'label': '列表日期', 'selector': body['listDateSelector'], 'valueType': 'string',
                'required': False, 'onError': 'null', 'multipleMatchPolicy': 'first', 'transforms': ['trim']}
            spec['contract'].setdefault('fieldBindings', {})['listPublishedAt'] = 'list.listPublishedAt'
        if 'officialResolutionVersion' in body:
            from extrio.official_documents import supports_resolution

            if (body['officialResolutionVersion'] not in {'official_notice_v2', 'official_notice_v3'}
                    or (body['officialResolutionVersion'] == 'official_notice_v3' and collector['sourceHost'] != 'www.gdebidding.com')
                    or not supports_resolution(collector['sourceUrl'])
                    or not spec['collect'].get('detail', {}).get('resolution')):
                return platform_error(request, 'VALIDATION_FAILED', '官方解析版本不适用于此来源', 422)
            spec['collect']['detail']['resolution'] = body['officialResolutionVersion']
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
        spec["collect"]["budget"]["maxPages"] = pagination.get("maxPages", 1)
        if mode == "list_detail":
            spec["collect"]["list"]["fields"]["detailUrl"]["selector"] = detail_link_selector
        bindings = spec.get("contract", {}).get("fieldBindings", {})
        for key, selector in selectors.items():
            binding = bindings.get(key)
            default_stage = "list" if (
                key in spec["collect"]["list"]["fields"]
                and key not in spec["collect"].get("detail", {}).get("fields", {})
            ) else ("detail" if mode == "list_detail" else "list")
            stage, field_key = (
                binding.split(".", 1) if isinstance(binding, str) and "." in binding
                else (default_stage, key)
            )
            stage_fields = spec["collect"].get(stage, {}).get("fields", {})
            if field_key not in stage_fields:
                return platform_error(request, "VALIDATION_FAILED", "输出字段未绑定到有效的采集阶段", 422, pointer="/fields")
            if stage == "list" and field_key == "detailUrl" and selector != detail_link_selector:
                return platform_error(request, "VALIDATION_FAILED", "公告链接 selector 必须与详情交接链接一致", 422, pointer="/fields")
            if mode == "list_detail" and stage == "list" and list_field_inputs is not None and list_selectors.get(field_key) != selector:
                return platform_error(request, "VALIDATION_FAILED", "输出字段与列表字段的 selector 不一致", 422, pointer="/fields")
            stage_fields[field_key]["selector"] = selector
        override = {
            "overrideId": stable_id("override", uuid.uuid4().hex),
            "digest": digest_value(body),
        }
        spec["compiler"]["overrideRefs"] = [*spec["compiler"].get("overrideRefs", []), override]
        spec["compiler"]["compiledAt"] = datetime.now().astimezone().isoformat()
        spec["integrity"]["ruleDigest"] = calculate_rule_digest(spec)
        try:
            contracts.validate_gather_spec(spec)
        except Exception as exc:  # noqa: BLE001
            return platform_error(request, "VALIDATION_FAILED", f"候选 GatherSpec 校验失败：{exc}", 422, pointer="/candidateRule")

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
            preview_items = _validate_candidate_against_latest_samples(collector, candidate)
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
            updatedAt="刚刚",
        )
        store.save_collector(collector)
        remember(scope, idempotency_key, body, 200, collector)
        return collector


@app.post("/api/v1/collectors/{collector_id}/collection-policy", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def save_collection_policy(
    collector_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    required = {"mode", "initialWindowDays", "lookbackDays", "consecutiveOlderPages", "maxPages", "maxItems", "timezone"}
    body, body_error = await read_contract_body(request, required=required, optional={'checkpointMode'})
    if body_error:
        return body_error
    with mutation_lock:
        scope = f"POST:/collectors/{collector_id}/collection-policy"
        if found := replay(scope, idempotency_key, body, request):
            return found
        collector = store.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        require_active(collector)
        if collector.get("activeOperationId") or store.has_active_run(collector_id):
            return platform_error(request, "OPERATION_ALREADY_ACTIVE", "异步任务运行期间不能修改采集范围", 409)
        try:
            updated = store.create_collection_policy(collector_id, body)
        except LifecycleError:
            raise
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/collectionPolicy")
        remember(scope, idempotency_key, body, 200, updated)
        return updated


@app.put("/api/v1/collectors/{collector_id}/schedule", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def update_collector_schedule(
    collector_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    required = {"enabled", "cronExpression", "timezone", "overlapPolicy"}
    body, body_error = await read_contract_body(request, required=required)
    if body_error:
        return body_error
    with mutation_lock:
        scope = f"PUT:/collectors/{collector_id}/schedule"
        if found := replay(scope, idempotency_key, body, request):
            return found
        collector = store.get_collector(collector_id)
        if not collector:
            return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
        try:
            updated = store.save_schedule(collector_id, body)
        except LifecycleError:
            raise
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/schedule")
        remember(scope, idempotency_key, body, 200, updated)
        return updated


@app.post("/api/v1/collectors", status_code=201, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def create_collector(request: Request, response: Response, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(
        request, required={"name", "intent", "sourceUrl"}, optional={"collectionId", "limits"}
    )
    if body_error:
        return body_error
    scope = principal_scope(request, "POST:/collectors")
    if found := replay(scope, idempotency_key, body, request):
        return found
    try:
        source_url, source_host = normalize_source_url(
            body.get("sourceUrl", ""),
            allow_http_localhost=settings.allow_http_localhost,
            allow_http_public=store.effective_allow_http_public(),
        )
    except SourceUrlError as exc:
        return platform_error(request, exc.code, str(exc), 422, pointer="/sourceUrl")
    if store.source_exists(source_url):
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
        or type(value) is not int or not 1 <= value <= DEFAULT_COLLECTION_POLICY[key]
        for key, value in limits.items()
    ):
        return platform_error(request, "VALIDATION_FAILED", "采集上限必须为正整数且不能超过默认值", 422, pointer="/limits")
    name = body["name"].strip()
    try:
        collector = store.create_collector(
            name, body["intent"].strip(), source_url, source_host,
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
    response.headers["Location"] = f"/api/v1/collectors/{collector['id']}"
    remember(scope, idempotency_key, body, 201, collector)
    return collector


@app.post("/api/v1/collectors/batch", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def create_collectors_batch(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(
        request,
        required={"collectionName", "intent", "sources"},
        optional={"collectionId"},
    )
    if body_error:
        return body_error
    scope = "POST:/collectors/batch"
    if found := replay(scope, idempotency_key, body, request):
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
    if requested_collection_id:
        reference = store.get_collection(requested_collection_id)
        if reference is None:
            return platform_error(request, "COLLECTION_NOT_FOUND", "采集需求不存在", 404, pointer="/collectionId")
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
        raw_url = str(source_input.get("entryUrl", "")).strip()
        pointer = f"/sources/{index}/entryUrl"
        try:
            allowed_fields = {"entryUrl", "mode", "name", "scopeHint"}
            if not isinstance(raw, dict) or set(raw) - allowed_fields:
                raise SourceUrlError("VALIDATION_FAILED", "采集入口字段与 API 合同不一致")
            mode = str(source_input.get("mode", "exact") or "exact").strip().lower()
            if mode != "exact":
                pointer = f"/sources/{index}/mode"
                raise SourceUrlError("UNSUPPORTED_SOURCE_MODE", "当前版本仅支持 exact 模式")
            pointer = f"/sources/{index}/entryUrl"
            source_url, source_host = normalize_source_url(
                raw_url,
                allow_http_localhost=settings.allow_http_localhost,
                allow_http_public=store.effective_allow_http_public(),
            )
            parsed_url = urlparse(source_url)
            if parsed_url.path in {"", "/"} and not parsed_url.query:
                raise SourceUrlError("EXACT_ENTRY_REQUIRED", "exact 模式需要具体列表页，不能使用站点根目录")
            if source_url in seen:
                raise SourceUrlError("DUPLICATE_IN_BATCH", "批次内 URL 重复")
            seen.add(source_url)
            if store.source_exists(source_url):
                raise SourceUrlError("SOURCE_ALREADY_EXISTS", "该 Source URL 已存在")
            name = str(source_input.get("name", "")).strip() or source_host
            scope_hint = str(source_input.get("scopeHint", "")).strip()
            if len(name) > 200:
                pointer = f"/sources/{index}/name"
                raise SourceUrlError("VALIDATION_FAILED", "采集器名称不能超过 200 个字符")
            if len(scope_hint) > 1000:
                pointer = f"/sources/{index}/scopeHint"
                raise SourceUrlError("VALIDATION_FAILED", "范围提示不能超过 1000 个字符")
            collector = store.create_collector(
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
    remember(scope, idempotency_key, body, 200, value)
    return value


@app.post("/api/v1/collectors/{collector_id}/explorations", status_code=202, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def start_exploration(
    collector_id: str,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    body: dict[str, Any] = {}
    if (await request.body()).strip():
        body, body_error = await read_contract_body(request, required=set(), optional={"guidance"})
        if body_error:
            return body_error
    with mutation_lock:
        return _start_exploration(collector_id, request, response, idempotency_key, body)


def _start_exploration(
    collector_id: str,
    request: Request,
    response: Response,
    idempotency_key: str | None,
    body: dict[str, Any] | None = None,
):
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
    if found := replay(scope, idempotency_key, replay_body, request):
        return found
    collector = store.get_collector(collector_id)
    if not collector:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    require_active(collector)
    if collector["activeOperationId"]:
        active = store.get_operation(collector["activeOperationId"])
        if active and active["status"] not in TERMINAL:
            return platform_error(request, "OPERATION_ALREADY_ACTIVE", "Collector 已有进行中的异步任务", 409)
    ai_run_id = stable_id("ai_run", uuid.uuid4().hex, 32)
    trigger = "regeneration" if collector.get("activeRuleVersion") or collector.get("candidate") else "initial_generation"
    operation = store.create_async_command(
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
        collector_changes={"status": "exploring", "updatedAt": "刚刚"},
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
    response.headers["Location"] = operation["statusUrl"]
    remember(scope, idempotency_key, replay_body, 202, operation)
    return operation


@app.post("/api/v1/collectors/{collector_id}/repairs", status_code=202, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def start_repair(
    collector_id: str,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body: dict[str, Any] = {}
    if (await request.body()).strip():
        body, body_error = await read_contract_body(request, required=set(), optional={"note"})
        if body_error:
            return body_error
    with mutation_lock:
        return _start_repair(collector_id, request, response, idempotency_key, body)


def _start_repair(
    collector_id: str,
    request: Request,
    response: Response,
    idempotency_key: str | None,
    body: dict[str, Any],
):
    raw_note = body.get("note")
    if raw_note is not None and (not isinstance(raw_note, str) or len(raw_note) > 500):
        return platform_error(request, "VALIDATION_FAILED", "note 必须是不超过 500 字的字符串", 422, pointer="/note")
    note = (raw_note.strip() or None) if isinstance(raw_note, str) else None
    replay_body = {"collectorId": collector_id, "note": note}
    scope = principal_scope(request, f"POST:/collectors/{collector_id}/repairs")
    if found := replay(scope, idempotency_key, replay_body, request):
        return found
    collector = store.get_collector(collector_id)
    if not collector:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    require_active(collector)
    if collector.get("pendingCollectionVersion"):
        return platform_error(request, "MIGRATION_ALREADY_ACTIVE", "字段迁移需要重新生成规则，不使用保持旧合同的规则修复", 409)
    if not (collector.get("candidate") or {}).get("gatherSpec"):
        return platform_error(request, "REPAIR_NOT_APPLICABLE", "Collector 尚无可修复的规则，请先完成探索并发布或生成候选规则", 409)
    if collector["activeOperationId"]:
        active = store.get_operation(collector["activeOperationId"])
        if active and active["status"] not in TERMINAL:
            return platform_error(request, "OPERATION_ALREADY_ACTIVE", "Collector 已有进行中的异步任务", 409)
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
    operation = store.create_async_command(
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
        collector_changes={"status": "exploring", "updatedAt": "刚刚"},
        ai_run=ai_run,
    )
    response.headers["Location"] = operation["statusUrl"]
    remember(scope, idempotency_key, replay_body, 202, operation)
    return operation


@app.get("/api/v1/collectors/{collector_id}/evidence-bundle")
def download_evidence_bundle(
    collector_id: str,
    request: Request,
    since: str | None = Query(None),
    until: str | None = Query(None),
    rule_version_id: str | None = Query(None, alias="ruleVersionId"),
):
    # Read endpoint for any authenticated role (mirrors items/export): intentionally no require_roles.
    if store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    try:
        rule_signer.validate_registered_identity(store)
        zip_bytes = build_evidence_bundle(
            store,
            collector_id=collector_id,
            rule_version_id=rule_version_id,
            since=since,
            until=until,
            signer=rule_signer,
            cipher=credential_cipher,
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


@app.get("/api/v1/operations/{operation_id}")
def get_operation(operation_id: str, request: Request, response: Response):
    operation = store.get_operation(operation_id)
    if not operation:
        return platform_error(request, "OPERATION_NOT_FOUND", "Operation 不存在", 404)
    response.headers["Retry-After"] = str(max(0, operation["pollAfterMs"] // 1000))
    return operation


@app.post("/api/v1/operations/{operation_id}/cancel", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
def cancel_operation(operation_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    from extrio.job_control import request_cancel

    if error := require_idempotency(request, idempotency_key):
        return error
    if request.state.auth_user.get("agentTokenId"):
        operation = store.get_operation(operation_id)
        if operation is None:
            return platform_error(request, "OPERATION_NOT_FOUND", "Operation 不存在", 404)
        if operation.get("kind") != "run":
            raise ScopeDenied
    scope = principal_scope(request, f"POST:/operations/{operation_id}/cancel")
    body = {"operationId": operation_id}
    if found := replay(scope, idempotency_key, body, request):
        return found
    try:
        value = request_cancel(store, operation_id, request_audit(request))
    except KeyError:
        return platform_error(request, "OPERATION_NOT_FOUND", "Operation 不存在", 404)
    remember(scope, idempotency_key, body, 200, value)
    return value


@app.get("/api/v1/ai-runs")
def list_ai_runs(
    limit: int = Query(50, ge=1, le=200), collector_id: str | None = Query(None, alias="collectorId"),
    page_number: int | None = Query(None, alias="page", ge=1), q: str | None = Query(None, max_length=500),
    status: str = Query("all", pattern="^(all|running|attention|review)$"),
):
    if page_number is not None:
        from extrio.workspace_pagination import history_page
        return history_page(store, "ai-runs", page_number, limit, status, q, collector_id)
    return page(store.list_ai_runs(collector_id), limit)


@app.get("/api/v1/ai-runs/{ai_run_id}")
def get_ai_run(ai_run_id: str, request: Request):
    ai_run = store.get_ai_run(ai_run_id)
    return ai_run if ai_run else platform_error(request, "AI_RUN_NOT_FOUND", "AI 任务不存在", 404)


@app.post("/api/v1/collectors/{collector_id}/publish", dependencies=[require_roles(*REVIEWER_OR_ADMIN)])
async def publish_rule(collector_id: str, request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"reviewDecisions"})
    if body_error:
        return body_error
    with mutation_lock:
        return _publish_rule(collector_id, request, idempotency_key, body)


def _publish_rule(collector_id: str, request: Request, idempotency_key: str, body: dict[str, Any]):
    scope = f"POST:/collectors/{collector_id}/publish"
    if found := replay(scope, idempotency_key, body, request):
        return found
    collector = store.get_collector(collector_id)
    if not collector:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    try:
        published = publish_reviewed(store, collector, body.get("reviewDecisions"), request_audit(request))
    except proposals.Error:
        return platform_error(request, "REVIEW_DECISION_INVALID", "每个候选字段都必须具有有效的审核决定", 409, pointer="/reviewDecisions")
    except IntegrityError as exc:
        return platform_error(request, exc.code, str(exc), 409)
    remember(scope, idempotency_key, body, 200, published)
    return published


def publish_reviewed(command_store, collector, decisions, audit):
    require_active(collector)
    fields = (collector.get("candidate") or {}).get("fields", [])
    if not isinstance(decisions, dict) or set(decisions) != {field["key"] for field in fields}:
        raise proposals.Error("REVIEW_DECISION_INVALID")
    invalid = []
    for field in fields:
        decision = decisions.get(field["key"])
        valid = isinstance(decision, str) and decision in proposals.ALLOWED_REVIEW_DECISIONS
        valid = valid and (not field["required"] or decision == "approved")
        valid = valid and (not field["warning"] or decision in {"risk_accepted", "excluded"})
        if not valid:
            invalid.append(field["key"])
    if collector["status"] != "ready_review" or not fields or invalid:
        raise proposals.Error("REVIEW_DECISION_INVALID")
    versions = command_store.list_rule_versions_for_collector(collector["id"])
    current = max((int(match.group(1)) for version in versions if (match := re.search(r"_v(\d+)$", version["id"]))), default=0)
    return persist_published_rule(
        collector,
        rule_version_id=next_rule_version_id(collector["id"], current + 1),
        review_decisions=decisions,
        request_id=audit["requestId"],
        actor_id=audit["actorId"],
        command_store=command_store,
        audit_details=audit.get("details"),
    )


class RunStartError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def create_run_operation(collector_id: str, connection: DialectConnection | None = None, *, audit: dict | None = None,
                         retry_rejected: bool = False,
                         recovery_batch_id: str | None = None, request_limit: int | None = None) -> dict[str, Any]:
    collector = store.get_collector(collector_id, connection)
    if not collector:
        raise RunStartError("COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    if collector.get("lifecycle", "active") == "archived":
        raise RunStartError("COLLECTOR_ARCHIVED", "请先恢复采集来源")
    if collector.get("pendingCollectionVersion"):
        raise RunStartError("MIGRATION_ALREADY_ACTIVE", "请完成字段迁移审核并发布规则，或放弃迁移")
    if collector["status"] != "published" or not collector["activeRuleVersion"]:
        raise RunStartError("RULE_NOT_PUBLISHED", "Collector 没有可执行的已发布规则")
    try:
        integrity = verified_run_integrity(collector, connection)
    except IntegrityError as exc:
        raise RunStartError(exc.code, str(exc)) from exc
    if store.has_active_run(collector_id, connection):
        raise RunStartError("RUN_ALREADY_ACTIVE", "Collector 已有进行中的 Run")
    collector = store.ensure_collection_policy(collector_id, connection)
    policy = collector["collectionPolicy"]
    from extrio.coverage import valid_progress

    observed = policy.get('checkpointMode') == 'observed'
    progress = collector.get('coverageProgress')
    if not observed or not valid_progress(progress, integrity['ruleDigest'], policy['id']):
        progress = None
    retry_records = None
    if retry_rejected:
        _, rejected = store.rejected_entities(collector_id, connection, limit=min(
            policy['maxItems'], collector['candidate']['gatherSpec']['collect']['budget']['maxItems']))
        if not rejected:
            raise RunStartError('NO_REJECTED_ITEMS', '没有待重新处理的拒收项')
        retry_records = [item['lineage'].get('listRecord') or {
            'detailUrl': item['extractedData'].get('detailUrl') or item['sourceUrl'], 'listTitle': item['listTitle']}
            for item in rejected]
    checkpoint = store.get_checkpoint(collector_id, connection)
    if observed and checkpoint and checkpoint.get('ruleDigest') != integrity['ruleDigest']:
        checkpoint = None
    if checkpoint and checkpoint.get("policyVersionId") == policy["id"]:
        execution_mode = "incremental"
        checkpoint_before = copy.deepcopy(checkpoint)
        window_start = datetime.fromisoformat(checkpoint["watermark"]).date() - timedelta(days=policy["lookbackDays"])
    else:
        execution_mode = "initial"
        checkpoint_before = None
        local_today = datetime.now(ZoneInfo(policy["timezone"])).date()
        window_start = local_today - timedelta(days=policy["initialWindowDays"])
    if progress and not retry_rejected:
        window_start = date.fromisoformat(progress['windowStart'])
    run_id = stable_id("run", uuid.uuid4().hex)
    run = {
        "id": run_id,
        "operationId": None,
        "collectorId": collector_id,
        "collectorName": collector["name"],
        "collectionMode": collector["candidate"]["mode"],
        "status": "queued",
        "startedAt": "刚刚",
        "duration": "—",
        "acceptedCount": 0,
        "rejectedCount": 0,
        "pagesFetched": 0,
        "listPagesFetched": 0,
        "detailUrlsDiscovered": 0,
        "detailPagesFetched": 0,
        "recordsOutsideWindow": 0,
        "duplicateDetailUrls": 0,
        "newItems": 0,
        "updatedItems": 0,
        "unchangedItems": 0,
        "paginationStopReason": "not_applicable",
        "ruleVersion": collector["activeRuleVersion"],
        "ruleDigest": integrity["ruleDigest"],
        "ruleAttestationId": integrity["attestationId"],
        "signingKeyId": integrity["keyId"],
        "trustRevision": integrity["trustRevision"],
        "integrityStatus": "verified",
        "policyContextStatus": "fixed",
        "policyVersion": policy["id"],
        "policyDigest": policy["digest"],
        "executionMode": execution_mode,
        "windowStart": window_start.isoformat(),
        "checkpointBefore": checkpoint_before,
        "checkpointAfter": None,
        "artifactMode": "sampled",
        "summary": "等待 Crawlee Worker 执行。",
        "recoveryAction": "无需操作。",
        "items": [],
        **({'coverageMode': 'observed', 'coverageProgressBefore': progress, 'coverageProgressAfter': None,
            'pendingQualityCount': store.rejected_entities(collector_id, connection, limit=1)[0]} if observed else {}),
        **({'runPurpose': 'retry_rejected'} if retry_rejected else {}),
        **({'recoveryBatchId': recovery_batch_id, 'sourceRequestLimit': request_limit} if recovery_batch_id else {}),
    }
    operation = store.create_async_command(
        kind="run",
        audit=audit,
        collector_id=collector_id,
        expected_source_digest=source_execution_digest(collector),
        resource_type="run",
        resource_id=run_id,
        job_payload={
            "collectorId": collector_id,
            "runId": run_id,
            "integrity": integrity,
            "policyVersionId": policy["id"],
            "policyDigest": policy["digest"],
            "checkpointBefore": checkpoint_before,
            **({'retryRecords': retry_records} if retry_records is not None else {}),
            **({'recoveryBatchId': recovery_batch_id, 'maxJobAttempts': 1} if recovery_batch_id else {}),
        },
        run=run,
        connection=connection,
    )
    return operation


@app.get('/api/v1/runs/{run_id}/recovery')
def run_recovery(run_id: str, request: Request):
    from extrio.bounded_recovery import for_run, public

    if not store.get_run(run_id):
        return platform_error(request, 'RUN_NOT_FOUND', '运行不存在', 404)
    return public(for_run(store, run_id))


@app.get('/api/v1/recovery-batches/{batch_id}')
def recovery_detail(batch_id: str, request: Request):
    from extrio.bounded_recovery import get, public

    value = get(store, batch_id)
    return public(value) if value else platform_error(request, 'RECOVERY_NOT_FOUND', '恢复批次不存在', 404)


async def recovery_command(request, key, *, run_id=None, batch_id=None):
    from extrio.bounded_recovery import public, request_stop, start

    if error := require_idempotency(request, key):
        return error
    _, error = await read_contract_body(request, required=set(), optional=set())
    if error:
        return error
    audit = {'tenantId': settings.tenant_id, 'actorId': request.state.auth_user['id'], 'requestId': request.state.request_id}
    try:
        status, value, replayed = (start(store, run_id, key, audit) if run_id else request_stop(store, batch_id, key, audit))
    except IdempotencyConflict:
        return platform_error(request, 'IDEMPOTENCY_KEY_REUSED', '幂等键已被其他请求占用', 409)
    return JSONResponse(public(value), status_code=status, headers={'Idempotency-Replayed': str(replayed).lower()})


@app.post('/api/v1/runs/{run_id}/recovery', dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def start_recovery(run_id: str, request: Request, idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    return await recovery_command(request, idempotency_key, run_id=run_id)


@app.post('/api/v1/recovery-batches/{batch_id}/cancel', dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def cancel_recovery(batch_id: str, request: Request, idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    return await recovery_command(request, idempotency_key, batch_id=batch_id)


@app.post("/api/v1/collectors/{collector_id}/runs", status_code=202, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
def start_run(collector_id: str, request: Request, response: Response, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    with mutation_lock:
        return _start_run(collector_id, request, response, idempotency_key)


def _start_run(collector_id: str, request: Request, response: Response, idempotency_key: str | None):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"collectorId": collector_id}
    scope = principal_scope(request, f"POST:/collectors/{collector_id}/runs")
    if found := replay(scope, idempotency_key, body, request):
        return found
    try:
        operation = create_run_operation(collector_id, audit=request_audit(request))
    except RunStartError as exc:
        return platform_error(request, exc.code, str(exc), exc.status_code)
    except ValueError as exc:
        if str(exc) == "MIGRATION_ALREADY_ACTIVE":
            return collection_workflow_error(request, exc)
        raise
    response.headers["Location"] = operation["statusUrl"]
    remember(scope, idempotency_key, body, 202, operation)
    return operation


@app.post('/api/v1/collectors/{collector_id}/reprocess-rejected', status_code=202, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
def reprocess_rejected(collector_id: str, request: Request, response: Response,
                       idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    if error := require_idempotency(request, idempotency_key):
        return error
    with mutation_lock:
        scope, body = f'POST:/collectors/{collector_id}/reprocess-rejected', {'collectorId': collector_id}
        if found := replay(scope, idempotency_key, body, request):
            return found
        try:
            operation = create_run_operation(collector_id, retry_rejected=True)
        except RunStartError as exc:
            return platform_error(request, exc.code, str(exc), exc.status_code)
        response.headers['Location'] = operation['statusUrl']
        remember(scope, idempotency_key, body, 202, operation)
        return operation


@app.get("/api/v1/overview")
def get_overview(request: Request, timezone: str = Query(default="UTC", max_length=100)):
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return platform_error(request, "INVALID_REQUEST", "Unknown IANA timezone", 422, pointer="/timezone")
    return store.overview(timezone=timezone)


@app.get("/api/v1/runs")
def list_runs(
    collector_id: str | None = Query(None, alias="collectorId"),
    limit: int = Query(50, ge=1, le=200), page_number: int | None = Query(None, alias="page", ge=1),
    q: str | None = Query(None, max_length=500), status: str = Query("all", pattern="^(all|attention|succeeded)$"),
):
    if page_number is not None:
        from extrio.workspace_pagination import history_page
        return history_page(store, "runs", page_number, limit, status, q, collector_id)
    if collector_id:
        return page(store.list_runs_for_collector(collector_id)[::-1], limit)
    return page(store.list_runs(), limit)


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, request: Request):
    run = store.get_run(run_id)
    return run if run else platform_error(request, "RUN_NOT_FOUND", "Run 不存在", 404)


@app.get("/api/v1/runs/{run_id}/evidence")
def get_run_evidence(run_id: str, request: Request):
    run = store.get_run(run_id)
    return evidence_status(settings.artifact_path, run) if run else platform_error(request, "RUN_NOT_FOUND", "Run 不存在", 404)


EXPORT_CSV_COLUMNS = (
    "entityKey",
    "revision",
    "decision",
    "changeType",
    "collectorName",
    "sourceHost",
    "sourceUrl",
    "publishedAt",
    "observedAt",
)


def invalid_cursor_error(request: Request) -> JSONResponse:
    return platform_error(request, "INVALID_CURSOR", "Cursor 无效，请使用上一页响应返回的 nextCursor", 400)


def sink_view(sink: dict[str, Any]) -> dict[str, Any]:
    """API projection of a stored sink; the secret itself never leaves the store."""
    return {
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


def require_sink_access(request, kind, *, event=""):
    actor = request.state.auth_user
    if kind != "webhook" or event.startswith("run:"):
        if actor["role"] != ROLE_ADMINISTRATOR or actor.get("agentTokenId"):
            raise RoleDenied(ADMIN_ONLY)


def validate_sink_target(request, kind, body, current=None):
    url = body.get("url", (current or {}).get("url"))
    if kind == "webhook":
        if url_error := sink_url_error(url):
            return platform_error(request, "INVALID_URL", url_error, 400, pointer="/url")
        return None
    if current and set(body) == {"enabled"} and body["enabled"] is False:
        return None
    try:
        storage_sinks.validate(kind, url, body.get("secret"), existing=current is not None)
    except (ValueError, OSError, psycopg.Error):
        return platform_error(request, "VALIDATION_FAILED", "存储目标、授权范围或凭据无效", 422, pointer="/url")


def sink_not_found(request: Request) -> JSONResponse:
    return platform_error(request, "SINK_NOT_FOUND", "Sink 不存在", 404)


def get_collector_sink(collector_id: str, sink_id: str) -> dict[str, Any] | None:
    sink = store.get_sink(sink_id)
    if sink is None or sink["collectorId"] != collector_id:
        return None
    return sink


def safe_csv_cell(value: Any) -> Any:
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


def export_csv_row(item: dict[str, Any], extracted_columns: list[str]) -> list[Any]:
    row = [item.get(column) for column in EXPORT_CSV_COLUMNS]
    extracted = item.get("extractedData")
    extracted = extracted if isinstance(extracted, dict) else {}
    for column in extracted_columns:
        value = extracted.get(column)
        if value is None or isinstance(value, str):
            row.append(value)
        else:
            row.append(json.dumps(value, ensure_ascii=False))
    return [safe_csv_cell(value) for value in row]


def iter_export_csv(
    snapshot: TextIO,
    columns: list[str],
) -> Iterator[str]:
    yield "\ufeff"
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([safe_csv_cell(column) for column in columns])
    yield buffer.getvalue()
    for line in snapshot:
        item = json.loads(line)
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(export_csv_row(item, columns[len(EXPORT_CSV_COLUMNS) :]))
        yield buffer.getvalue()


def iter_export_jsonl(snapshot: TextIO) -> Iterator[str]:
    yield from snapshot


EXPORT_BYTES_CAP = 256 * 1024 * 1024
EXPORT_SLOTS = threading.BoundedSemaphore(2)


class SnapshotDownload(StreamingResponse):
    """Keep capacity until transfer ends, including disconnects before the first chunk."""

    def __init__(self, stream, filename, media_type, resources):
        def chunks():
            try:
                while chunk := stream.read(1024 * 1024):
                    yield chunk
            finally:
                stream.close()

        super().__init__(chunks(), media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
        self.resources = resources.pop_all()

    async def __call__(self, scope, receive, send):
        with self.resources:
            await super().__call__(scope, receive, send)


ITEM_VIEWS = "^(observations|entities|latest_entities|latest_accepted_entities)$"


def validate_item_fields(groups: list[str] | None) -> list[str] | None:
    if groups is None:
        return None
    if sum(map(len, groups)) > 6500:
        raise ValueError("field projection too long")
    keys = [key.strip() for group in groups for key in group.split(",")]
    if len(keys) > 100 or any(not 1 <= len(key) <= 64 for key in keys):
        raise ValueError("invalid field projection")
    return keys


ItemFields = Annotated[list[str] | None, Query(max_length=100), AfterValidator(validate_item_fields)]


@app.get("/api/v1/items")
def list_items(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None),
    page_number: int | None = Query(None, alias="page", ge=1),
    view: str = Query("observations", pattern=ITEM_VIEWS),
    fields: ItemFields = None,
    compact: bool | None = Query(None),
    include_raw: bool | None = Query(None, alias="includeRaw"),
    include_lineage: bool | None = Query(None, alias="includeLineage"),
    collector_id: str | None = Query(None, alias="collectorId"),
    run_id: str | None = Query(None, alias="runId"),
    decision: str | None = Query(None),
    entity_key: str | None = Query(None, alias="entityKey"),
    source_host: str | None = Query(None, alias="sourceHost"),
    q: str | None = Query(None, max_length=500),
):
    if collector_id is not None and store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    if page_number is not None and cursor is not None:
        return platform_error(request, "INVALID_CURSOR", "page 与 cursor 不能同时使用", 400)
    try:
        result = store.list_items_cursor(
            fields=fields, compact=compact if compact is not None else bool(request.state.auth_user.get("agentTokenId")),
            include_raw=include_raw, include_lineage=include_lineage,
            limit=limit,
            cursor=cursor,
            page_number=page_number,
            view=view,
            collector_id=collector_id,
            run_id=run_id,
            decision=decision,
            entity_key=entity_key,
            source_host=source_host,
            q=q,
        )
    except InvalidCursor:
        return invalid_cursor_error(request)
    next_cursor = result["nextCursor"]
    return {**result, "page": {"nextCursor": next_cursor}}


@app.get("/api/v1/items/export")
def export_items(
    request: Request,
    format: str = Query(..., pattern="^(csv|jsonl|parquet|duckdb)$"),
    collection_id: str | None = Query(None, alias="collectionId"),
    collector_id: str | None = Query(None, alias="collectorId"),
    run_id: str | None = Query(None, alias="runId"),
    decision: str | None = Query(None),
    entity_key: str | None = Query(None, alias="entityKey"),
    view: str = Query("observations", pattern=ITEM_VIEWS),
    fields: ItemFields = None,
    compact: bool | None = Query(None),
    include_raw: bool | None = Query(None, alias="includeRaw"),
    include_lineage: bool | None = Query(None, alias="includeLineage"),
    source_host: str | None = Query(None, alias="sourceHost"),
    q: str | None = Query(None, max_length=500),
):
    if collector_id is not None and store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    filters = {
        "collector_id": collector_id,
        "run_id": run_id,
        "decision": decision,
        "entity_key": entity_key,
        "view": view,
        "source_host": source_host,
        "q": q,
    }
    if compact is None:
        compact = bool(request.state.auth_user.get("agentTokenId"))
    if collection_id is not None and not store.get_collection(collection_id):
        return platform_error(request, "COLLECTION_NOT_FOUND", "Collection 不存在", 404)
    filters["collection_id"] = collection_id
    if format in {"duckdb", "parquet"}:
        with ExitStack() as resources:
            if not EXPORT_SLOTS.acquire(blocking=False):
                return platform_error(request, "EXPORT_BUSY", "Snapshot export capacity reached. Retry shortly.", 429, retryable=True)
            resources.callback(EXPORT_SLOTS.release)
            scratch = resources.enter_context(tempfile.TemporaryDirectory())
            path = Path(scratch) / f"extrio-items.{format}"
            try:
                snapshots.write_snapshot(store, path, fields=fields, **filters, max_rows=EXPORT_ITEMS_CAP, max_bytes=EXPORT_BYTES_CAP)
            except snapshots.ExportTooLarge:
                return platform_error(request, "EXPORT_TOO_LARGE", "导出范围超过单次导出上限，请缩小过滤条件后重试", 400)
            stream = resources.enter_context(path.open("rb"))
            mime = "application/vnd.apache.parquet" if format == "parquet" else "application/octet-stream"
            return SnapshotDownload(stream, path.name, mime, resources)
    probe = store.iter_items_export(**filters, fields=fields, compact=compact, include_raw=include_raw, include_lineage=include_lineage)
    snapshot = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline="\n")
    count = 0
    byte_count = 0
    extracted_columns: set[str] = set()
    try:
        for item in probe:
            count += 1
            line = json.dumps(item, ensure_ascii=False) + "\n"
            byte_count += len(line.encode("utf-8"))
            if count > EXPORT_ITEMS_CAP or byte_count > EXPORT_BYTES_CAP:
                snapshot.close()
                return platform_error(request, "EXPORT_TOO_LARGE", "导出范围超过单次导出上限，请缩小过滤条件后重试", 400)
            snapshot.write(line)
            extracted = item.get("extractedData")
            if isinstance(extracted, dict):
                extracted_columns.update(str(key) for key in extracted)
        snapshot.seek(0)
    except BaseException:
        snapshot.close()
        raise
    finally:
        probe.close()

    if format == "csv":
        columns = [*EXPORT_CSV_COLUMNS, *sorted(extracted_columns)]
        return StreamingResponse(
            iter_export_csv(snapshot, columns),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="extrio-items.csv"'},
            background=BackgroundTask(snapshot.close),
        )
    return StreamingResponse(
        iter_export_jsonl(snapshot),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="extrio-items.jsonl"'},
        background=BackgroundTask(snapshot.close),
    )


@app.get("/api/v1/items/{item_id}")
def get_item(
    item_id: str, request: Request,
    view: str = Query("observations", pattern=ITEM_VIEWS),
    fields: ItemFields = None,
    compact: bool | None = Query(None),
    include_raw: bool | None = Query(None, alias="includeRaw"),
    include_lineage: bool | None = Query(None, alias="includeLineage"),
):
    if compact is None:
        compact = bool(request.state.auth_user.get("agentTokenId"))
    item = store.get_item(item_id, view, fields=fields, compact=compact, include_raw=include_raw, include_lineage=include_lineage)
    if not item:
        return platform_error(request, "ITEM_NOT_FOUND", "Item 或拒绝候选不存在", 404)
    return item


@app.get("/api/v1/collectors/{collector_id}/sinks")
def list_sinks(collector_id: str, request: Request):
    if store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    sinks = [sink_view(sink) for sink in store.list_sinks_for_collector(collector_id)]
    return {"items": sinks, "page": {"nextCursor": None}}


@app.post("/api/v1/collectors/{collector_id}/sinks", status_code=201, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def create_sink(
    collector_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required={"url"}, optional={"type", "secret", "enabled"})
    if body_error:
        return body_error
    sink_type = str(body.get("type") or "webhook")
    require_sink_access(request, sink_type)
    if store.get_collector(collector_id) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    scope = f"POST:/collectors/{collector_id}/sinks"
    if found := replay(scope, idempotency_key, body, request):
        return found
    if error := validate_sink_target(request, sink_type, body):
        return error
    enabled = body.get("enabled", True)
    if not isinstance(enabled, bool):
        return platform_error(request, "VALIDATION_FAILED", "enabled 必须是布尔值", 422, pointer="/enabled")
    secret = body.get("secret")
    if secret is not None and (not isinstance(secret, str) or not secret.strip()):
        return platform_error(request, "VALIDATION_FAILED", "secret 必须是非空字符串", 422, pointer="/secret")
    sink = store.create_sink(
        collector_id,
        cipher=credential_cipher,
        url=str(body["url"]).strip(),
        secret=secret,
        enabled=enabled,
        sink_type=sink_type,
    )
    value = sink_view(sink)
    remember(scope, idempotency_key, body, 201, value)
    return value


@app.put("/api/v1/collectors/{collector_id}/sinks/{sink_id}", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def update_sink(
    collector_id: str,
    sink_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = await read_contract_body(request, required=set(), optional={"url", "secret", "enabled"})
    if body_error:
        return body_error
    current = get_collector_sink(collector_id, sink_id)
    if current is None:
        return sink_not_found(request)
    require_sink_access(request, current["type"])
    scope = f"PUT:/collectors/{collector_id}/sinks/{sink_id}"
    if found := replay(scope, idempotency_key, body, request):
        return found
    if error := validate_sink_target(request, current["type"], body, current):
        return error
    url = body["url"].strip() if "url" in body else None
    enabled = body.get("enabled") if "enabled" in body else None
    if enabled is not None and not isinstance(enabled, bool):
        return platform_error(request, "VALIDATION_FAILED", "enabled 必须是布尔值", 422, pointer="/enabled")
    secret = body.get("secret") if "secret" in body else None
    if secret is not None and (not isinstance(secret, str) or not secret.strip()):
        return platform_error(request, "VALIDATION_FAILED", "secret 必须是非空字符串", 422, pointer="/secret")
    updated = store.update_sink(sink_id, cipher=credential_cipher, url=url, secret=secret, enabled=enabled)
    value = sink_view(updated)
    remember(scope, idempotency_key, body, 200, value)
    return value


@app.delete("/api/v1/collectors/{collector_id}/sinks/{sink_id}", status_code=204, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
async def delete_sink(
    collector_id: str,
    sink_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"collectorId": collector_id, "sinkId": sink_id}
    scope = f"DELETE:/collectors/{collector_id}/sinks/{sink_id}"
    current = get_collector_sink(collector_id, sink_id)
    kind = current["type"] if current else store.deleted_sink_type(scope, idempotency_key)
    if kind is None:
        return sink_not_found(request)
    require_sink_access(request, kind)
    try:
        replayed = store.idempotency_replay(scope, idempotency_key, body)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)
    if replayed is not None:
        return Response(status_code=204, headers={"Idempotency-Replayed": "true"})
    if current is None:
        return sink_not_found(request)
    store.delete_sink(sink_id)
    store.remember_idempotency(scope, idempotency_key, body, 204, {"type": kind})
    return Response(status_code=204)


@app.post("/api/v1/collectors/{collector_id}/sinks/{sink_id}/test", status_code=202, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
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
    if store.get_collector(collector_id) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    current = get_collector_sink(collector_id, sink_id)
    if current is None:
        return sink_not_found(request)
    require_sink_access(request, current["type"])
    if found := replay(scope, idempotency_key, body, request):
        return found
    delivery = store.enqueue_delivery(
        collector_id=collector_id,
        sink_id=sink_id,
        item_event_id=f"test_{uuid.uuid4().hex}",
    )
    value = delivery_view(delivery)
    response.headers["Location"] = f"/api/v1/deliveries/{delivery['id']}"
    remember(scope, idempotency_key, body, 202, value)
    return value


@app.get("/api/v1/collectors/{collector_id}/deliveries")
def list_deliveries(collector_id: str, request: Request):
    if store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    items = []
    for delivery in store.list_deliveries_for_collector(collector_id):
        attempts = store.list_delivery_attempts(delivery["id"])
        items.append({**delivery_view(delivery), "latestAttempt": attempts[-1] if attempts else None})
    return {"items": items, "page": {"nextCursor": None}}


@app.get("/api/v1/deliveries/{delivery_id}")
def get_delivery(delivery_id: str, request: Request):
    delivery = store.get_delivery(delivery_id)
    if delivery is None:
        return platform_error(request, "DELIVERY_NOT_FOUND", "Delivery 不存在", 404)
    return {**delivery_view(delivery), "attempts": store.list_delivery_attempts(delivery_id)}


@app.post("/api/v1/deliveries/{delivery_id}/redeliver", dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
def redeliver_delivery(
    delivery_id: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body = {"deliveryId": delivery_id}
    scope = f"POST:/deliveries/{delivery_id}/redeliver"
    delivery = store.get_delivery(delivery_id)
    if delivery is None:
        return platform_error(request, "DELIVERY_NOT_FOUND", "Delivery 不存在", 404)
    sink = get_collector_sink(delivery["collectorId"], delivery["sinkId"])
    if sink is None:
        return sink_not_found(request)
    require_sink_access(request, sink["type"], event=delivery["itemEventId"])
    if found := replay(scope, idempotency_key, body, request):
        return found
    try:
        redelivered = store.redeliver_delivery(delivery_id, audit=request_audit(request))
    except ValueError:
        return platform_error(request, "DELIVERY_IN_FLIGHT", "Delivery 正在投递中，请等待租约过期后再重试", 409)
    value = delivery_view(redelivered)
    remember(scope, idempotency_key, body, 200, value)
    return value


def custom_openapi():
    return contracts.openapi


app.openapi = custom_openapi


@app.post("/api/v1/analytics/query", dependencies=[require_roles(ROLE_ADMINISTRATOR, ROLE_ENGINEER, ROLE_REVIEWER, "viewer")])
def query_analytics(request: Request, spec: analytics.Query):
    try:
        return analytics.query(store, spec)
    except analytics.QueryBusy:
        return platform_error(request, "ANALYTICS_BUSY", "Analytics query capacity reached. Retry shortly.", 429, retryable=True)
    except KeyError:
        return platform_error(request, "COLLECTION_NOT_FOUND", "Collection not found", 404)
    except FileNotFoundError:
        return platform_error(request, "ANALYTICS_NOT_READY", "Rebuild this collection before querying", 409)
    except TimeoutError:
        return platform_error(request, "ANALYTICS_TIMEOUT", "Query exceeded the execution budget", 408)
    except ValueError:
        return platform_error(request, "INVALID_ANALYTICS_QUERY", "Expected one read-only SELECT within the query budget", 422)


@app.post("/api/v1/analytics/rebuild", dependencies=[require_roles(*ADMIN_ONLY)])
def rebuild_analytics(request: Request, spec: analytics.Rebuild | None = None):
    try:
        return analytics.rebuild(store, spec.collectionId if spec else None)
    except KeyError:
        return platform_error(request, "COLLECTION_NOT_FOUND", "Collection not found", 404)


@app.get("/api/v1/analytics/status", dependencies=[require_roles(*ADMIN_ONLY)])
def analytics_status():
    return analytics.status(store)


@app.exception_handler(proposals.Error)
async def proposal_error(request: Request, exc: proposals.Error):
    return platform_error(request, exc.code, "Proposal cannot be processed", exc.status)


@app.post("/api/v1/proposals", status_code=201, dependencies=[require_roles(*ENGINEER_OR_ADMIN)])
def create_proposal(request: Request, spec: proposals.Proposal, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if idempotency_key is not None and (error := require_idempotency(request, idempotency_key)):
        return error
    try:
        return proposals.create(store, spec, request.state.auth_user, request_audit(request), idempotency_key)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)


@app.get("/api/v1/proposals")
def list_proposals(request: Request, status: proposals.Status | None = None, page: int = Query(1, ge=1, le=1000000),
                   limit: int = Query(50, ge=1, le=100)):
    return proposals.read(store, request.state.auth_user, status=status, page=page, limit=limit)


@app.get("/api/v1/proposals/{proposal_id}")
def get_proposal(proposal_id: str, request: Request):
    return proposals.read(store, request.state.auth_user, key=proposal_id)


@app.post("/api/v1/proposals/{proposal_id}/approve", dependencies=[require_roles(*REVIEWER_OR_ADMIN)])
def approve_proposal(proposal_id: str, request: Request, spec: proposals.Decision | None = None):
    return proposals.decide(store, proposal_id, True, spec.note if spec else "", request.state.auth_user, request_audit(request),
                            publish_reviewed)


@app.post("/api/v1/proposals/{proposal_id}/reject", dependencies=[require_roles(*REVIEWER_OR_ADMIN)])
def reject_proposal(proposal_id: str, request: Request, spec: proposals.Decision):
    return proposals.decide(store, proposal_id, False, spec.note, request.state.auth_user, request_audit(request), publish_reviewed)


def run() -> None:
    # Resolve forwarding once, using the application's explicit trusted hop count.
    uvicorn.run("extrio.app:app", host=settings.host, port=settings.port, reload=False, proxy_headers=False)


if __name__ == "__main__":
    run()
