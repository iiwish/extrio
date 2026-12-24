import asyncio
import re
import sys
import uuid
from contextlib import asynccontextmanager

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from extrio import access_profiles as profiles
from extrio import agent_tokens, authz, proposals
from extrio.auth import (
    session_token_hash,
)
from extrio.auth import verify_password as verify_password
from extrio.collector_lifecycle import (
    LifecycleError,
)
from extrio.config import get_settings
from extrio.contracts import ContractBundle
from extrio.credentials import CredentialCipher, validate_stored_credentials
from extrio.demo import router as demo_router
from extrio.instance_guard import instance_lock
from extrio.integrity import (
    LocalEd25519Signer,
)
from extrio.network_controls import NetworkError
from extrio.routes import dependencies
from extrio.routes.access_profiles import router as access_profiles_router
from extrio.routes.analytics import router as analytics_router
from extrio.routes.auth import router as auth_router
from extrio.routes.collections import router as collections_router
from extrio.routes.collectors import router as collectors_router
from extrio.routes.common import AccessDenied, AuthRequired, check_owner, enforce, platform_error
from extrio.routes.delivery_targets import router as delivery_targets_router
from extrio.routes.items import SnapshotDownload as SnapshotDownload
from extrio.routes.items import export_csv_row as export_csv_row
from extrio.routes.items import router as items_router
from extrio.routes.operations import router as operations_router
from extrio.routes.ops_alerts import router as ops_alerts_router
from extrio.routes.proposals import router as proposals_router
from extrio.routes.proxy_pools import router as proxy_pools_router
from extrio.routes.publishing import next_rule_version_id as next_rule_version_id
from extrio.routes.publishing import persist_published_rule
from extrio.routes.publishing import verified_run_integrity as verified_run_integrity
from extrio.routes.rules import _validate_candidate_against_latest_samples as _validate_candidate_against_latest_samples
from extrio.routes.rules import router as rules_router
from extrio.routes.runs import create_run_operation as create_run_operation
from extrio.routes.runs import router as runs_router
from extrio.routes.settings import provider_credentials as provider_credentials
from extrio.routes.settings import router as settings_router
from extrio.routes.sinks import list_deliveries as list_deliveries
from extrio.routes.sinks import router as sinks_router
from extrio.routes.sites import router as sites_router
from extrio.routes.system import router as system_router
from extrio.run_dispatch import RunStartError as RunStartError
from extrio.runtime_health import deployment_digest
from extrio.store import EXPORT_ITEMS_CAP as EXPORT_ITEMS_CAP
from extrio.store import (
    Store,
)

settings = get_settings()
store = Store(settings.database_path, database_url=settings.database_url or "")
contracts = ContractBundle(settings.contracts_path)
rule_signer = LocalEd25519Signer(settings.signing_private_key_path, settings.signing_key_id)
credential_cipher = CredentialCipher(settings.credential_encryption_key_path)


def initialize_api(_app: FastAPI):
    settings.site_adapters()
    store.initialize()
    validate_stored_credentials(store, credential_cipher)
    _app.state.deployment_digest = deployment_digest(settings)
    if settings.seed_demo and not store.list_collectors():
        with store.connect() as connection:
            has_deleted_sources = connection.execute("SELECT 1 FROM deleted_collectors LIMIT 1").fetchone()
        if not has_deleted_sources:
            store.create_collector(
                "发布日志与安全通告演示源",
                "采集公开软件发布日志与安全通告，提取标题、发布方、组件、发布日期、详情链接和正文。",
                f"http://{settings.host}:{settings.port}/demo/advisories",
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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with instance_lock(settings.artifact_path):
        try:
            await asyncio.to_thread(initialize_api, _app)
            yield
        finally:
            await asyncio.to_thread(store.close)


def enforce_route(request: Request):
    actor = request.state.auth_user
    path = request.scope["route"].path
    agent = actor and actor.get("agentTokenId")
    action = authz.ROUTES.get(f"{request.method} {path.removeprefix('/api/v1')}")
    if path in {"/healthz", "/readyz"} or (not agent and (not path.startswith("/api/v1/") or action == "auth.session")):
        return
    enforce(request, action)
    request.state.action = action
    ids = actor.get("allowedCollectionIds") or ()
    request.state.allowed_ids = ids
    if not ids:
        return
    params = request.path_params
    if "collection_id" in params:
        check_owner(request, params["collection_id"])
    if "collector_id" in params:
        source = store.get_collector(params["collector_id"], include_deleted=True)
        check_owner(request, (source or {}).get("collectionId"))
    for key, load in (
        ("run_id", store.get_run),
        ("operation_id", store.get_operation),
        ("ai_run_id", store.get_ai_run),
        ("item_id", store.get_item),
    ):
        if key in params:
            row = load(params[key])
            check_owner(request, authz.history_owner(row), kind=(row or {}).get("kind"))
    if "delivery_id" in params:
        check_owner(request, store.delivery_owner(params["delivery_id"]))
    if "collectionId" in request.query_params:
        check_owner(request, request.query_params["collectionId"])
    if "runId" in request.query_params:
        check_owner(request, authz.history_owner(store.get_run(request.query_params["runId"])))


app = FastAPI(
    dependencies=[Depends(enforce_route)],
    title="Extrio Control Plane API",
    version=str(contracts.openapi["info"]["version"]),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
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
        if (
            len(request.headers.getlist("authorization")) == 1
            and scheme.lower() == "bearer"
            and re.fullmatch(r"ext_[A-Za-z0-9_-]{16,128}", token)
        ):
            request.state.auth_user = await asyncio.to_thread(agent_tokens.authenticate, store, token)
        if request.state.auth_user is None:
            return platform_error(request, "AUTH_REQUIRED", "Agent Token 无效、已过期或已撤销", 401)
        # FastAPI's built-in docs and other non-APIRoutes skip route dependencies.
        if request.url.path not in {"/healthz", "/readyz"} and not request.url.path.startswith("/api/v1/"):
            return await access_denied(request, AccessDenied())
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
            session_user = await asyncio.to_thread(store.get_auth_session, session_token_hash(token))
            if session_user is not None and not session_user.get("enabled", True):
                # Disabled accounts lose their sessions immediately; the request is unauthenticated.
                await asyncio.to_thread(store.delete_auth_session, session_token_hash(token))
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


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return platform_error(request, "AUTH_REQUIRED", "请先登录", 401)


@app.exception_handler(AccessDenied)
async def access_denied(request: Request, exc: AccessDenied):
    if exc.code == "STEP_UP_REQUIRED":
        return platform_error(request, exc.code, "请重新验证当前账号密码后再试", 403)
    if exc.code == "AUTH_REQUIRED":
        return platform_error(request, exc.code, "请先登录", 401)
    policy = getattr(request.state, "denied_policy", None)
    if policy and request.state.auth_user["role"] not in policy.roles:
        return platform_error(request, exc.code, f"当前角色无权执行该操作，需要 {'、'.join(policy.roles)} 角色", 403)
    return platform_error(request, exc.code, "当前身份无权执行该操作或访问该资源", 403)


@app.exception_handler(NetworkError)
async def network_error(request: Request, exc: NetworkError):
    messages = {
        "NETWORK_DATABASE_CAPACITY": "数据库连接池容量不足，请降低并发槽位或调整连接池上限",
        "PROXY_ADDRESS_BLOCKED": "代理主机地址不可用或不在允许范围内",
        "ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT": "绑定访问档案的来源仅支持直连或指定静态代理节点",
        "PROXY_UNAVAILABLE": "没有可用代理节点",
        "PROXY_NOT_FOUND": "代理池或节点不存在",
        "PROXY_IN_USE": "请先解除来源绑定",
        "PROXY_AUTH_REQUIRED": "修改代理地址时请重新提供或清除凭据",
    }
    return platform_error(request, exc.code, messages.get(exc.code, "网络配置无效"), exc.status)


@app.exception_handler(profiles.ProfileError)
async def profile_error(request: Request, exc: profiles.ProfileError):
    messages = {
        "ACCESS_PROFILE_NOT_FOUND": "访问档案不存在",
        profiles.AuthExpired.code: "来源鉴权已失效，请管理员更新凭据后重新运行。",
        "MODEL_EXPOSURE_DENIED": "此访问档案禁止向模型发送页面样本。",
    }
    return platform_error(
        request,
        exc.code,
        messages.get(exc.code, "访问档案不可用，请检查版本、范围和凭据"),
        404 if exc.code == "ACCESS_PROFILE_NOT_FOUND" else 409,
    )


@app.exception_handler(LifecycleError)
async def lifecycle_error(request: Request, exc: LifecycleError):
    code = str(exc)
    messages = {
        "SOURCE_RECOVERY_ACTIVE": "该来源主机已有有限恢复批次，冷却或执行结束前不能叠加请求",
        "RECOVERY_ALREADY_EXISTS": "该限流运行已有恢复批次，请查看既有记录",
        "RECOVERY_SEED_INVALID": "仅可从当前规则和策略下最新的限流运行及有效续跑进度创建恢复批次",
        "RECOVERY_NOT_FOUND": "恢复批次不存在",
        "RUN_NOT_FOUND": "运行不存在",
    }
    return platform_error(
        request,
        code,
        messages.get(code, code),
        404 if code in {"COLLECTOR_NOT_FOUND", "COLLECTION_NOT_FOUND", "RECOVERY_NOT_FOUND", "RUN_NOT_FOUND"} else 409,
    )


def custom_openapi():
    return contracts.openapi


app.openapi = custom_openapi


@app.exception_handler(proposals.Error)
async def proposal_error(request: Request, exc: proposals.Error):
    return platform_error(request, exc.code, "Proposal cannot be processed", exc.status)


dependencies.services = sys.modules[__name__]
app.include_router(proxy_pools_router)
app.include_router(settings_router)
app.include_router(auth_router)
app.include_router(system_router)
app.include_router(sites_router)
app.include_router(access_profiles_router)
app.include_router(ops_alerts_router)
app.include_router(collections_router)
app.include_router(collectors_router)
app.include_router(rules_router)
app.include_router(operations_router)
app.include_router(runs_router)
app.include_router(items_router)
app.include_router(delivery_targets_router)
app.include_router(sinks_router)
app.include_router(analytics_router)
app.include_router(proposals_router)


def run() -> None:
    # Resolve forwarding once, using the application's explicit trusted hop count.
    uvicorn.run("extrio.app:app", host=settings.host, port=settings.port, reload=False, proxy_headers=False)


if __name__ == "__main__":
    run()
