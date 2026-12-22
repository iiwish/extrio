from typing import Any

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse

from extrio import agent_tokens
from extrio.auth import (
    MAX_PASSWORD_LENGTH,
    hash_password,
    new_session,
    session_token_hash,
    validate_display_name,
    validate_password,
    validate_role,
    validate_username,
)
from extrio.routes import dependencies as deps
from extrio.routes.common import (
    AuthRequired,
    RequestBody,
    page,
    platform_error,
    read_contract_body,
    replay,
    request_audit,
    require_idempotency,
)
from extrio.security import trusted_client_identity
from extrio.store import (
    AuthSetupComplete,
    IdempotencyConflict,
    UsernameTaken,
)

router = APIRouter()


@router.get("/api/v1/agent-identity")
def agent_identity(request: Request):
    if not request.state.auth_user.get("agentTokenId"):
        raise AuthRequired
    return request.state.auth_user


@router.get("/api/v1/agent-tokens")
def list_agent_tokens():
    return {"items": agent_tokens.list_tokens(deps.services.store)}


@router.post("/api/v1/agent-tokens", status_code=201)
def issue_agent_token(
    request: Request,
    response: Response,
    spec: agent_tokens.TokenRequest,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    response.headers["Cache-Control"] = "no-store"
    if idempotency_key is not None and (error := require_idempotency(request, idempotency_key)):
        return error
    try:
        return agent_tokens.issue(deps.services.store, spec, request_audit(request), idempotency_key)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "此请求已签发 Token，无法再次显示明文", 409)


@router.post("/api/v1/agent-tokens/{token_id}/rotate", status_code=201)
def rotate_agent_token(token_id: str, request: Request, response: Response, spec: agent_tokens.RotationRequest | None = None):
    response.headers["Cache-Control"] = "no-store"
    try:
        result = agent_tokens.rotate(deps.services.store, token_id, spec or agent_tokens.RotationRequest(), request_audit(request))
    except IdempotencyConflict:
        return platform_error(request, "TOKEN_NOT_ROTATABLE", "仅可轮换有效且未轮换的 Token", 409)
    return result or platform_error(request, "AGENT_TOKEN_NOT_FOUND", "Agent Token 不存在", 404)


@router.post("/api/v1/agent-tokens/{token_id}/revoke")
def revoke_agent_token(token_id: str, request: Request):
    result = agent_tokens.revoke(deps.services.store, token_id, request_audit(request))
    return result or platform_error(request, "AGENT_TOKEN_NOT_FOUND", "Agent Token 不存在", 404)


def auth_state_view(request: Request) -> dict[str, Any]:
    return {
        "authEnabled": deps.services.settings.auth_enabled,
        "setupRequired": deps.services.settings.auth_enabled and deps.services.store.auth_setup_required(),
        "authenticated": request.state.auth_user is not None,
        "user": {k: v for k, v in request.state.auth_user.items() if k != "reauthenticatedAt"} if request.state.auth_user else None,
    }


def authenticated_response(request: Request, user: dict[str, Any], expected_password_hash: str | None = None) -> JSONResponse:
    token, token_hash, expires_at = new_session(deps.services.settings.auth_session_hours)
    try:
        deps.services.store.create_auth_session(
            token_hash=token_hash, user_id=user["id"], expires_at=expires_at, expected_password_hash=expected_password_hash
        )
    except ValueError as exc:
        if str(exc) != "AUTH_CREDENTIALS_CHANGED":
            raise
        request.state.auth_user = None
        return platform_error(request, "INVALID_CREDENTIALS", "用户名或密码不正确", 401)
    response = JSONResponse({**auth_state_view(request), "setupRequired": False, "authenticated": True, "user": user})
    response.set_cookie(
        deps.services.settings.auth_cookie_name,
        token,
        max_age=deps.services.settings.auth_session_hours * 3600,
        httponly=True,
        secure=deps.services.settings.auth_cookie_secure,
        samesite="strict",
        path="/",
    )
    return response


@router.get("/api/v1/auth/state")
def get_auth_state(request: Request):
    return auth_state_view(request)


@router.post("/api/v1/auth/setup")
def setup_auth(request: Request, raw_body: RequestBody):
    if not deps.services.settings.auth_enabled:
        return platform_error(request, "FORBIDDEN", "当前部署未启用身份认证", 409)
    body, body_error = read_contract_body(request, raw_body, required={"username", "password"}, optional={"displayName"})
    if body_error:
        return body_error
    try:
        username = validate_username(body["username"])
        password = validate_password(body["password"])
        display_name = validate_display_name(body.get("displayName"), username)
        password_hash = hash_password(password)
        user = deps.services.store.create_first_auth_user(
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


def login_limit(request, username):
    client_host = trusted_client_identity(
        request.client.host if request.client else "unknown",
        request.headers.get("X-Forwarded-For", ""),
        deps.services.settings.trusted_proxy_count,
    )
    if not deps.services.store.allow_login(f"{client_host}:{username.casefold()}", deps.services.settings.auth_login_limit):
        response = platform_error(request, "RATE_LIMITED", "登录尝试过于频繁，请稍后再试", 429, retryable=True)
        response.headers["Retry-After"] = "60"
        return response


@router.post("/api/v1/auth/reauthenticate", status_code=204)
def reauthenticate(request: Request, raw_body: RequestBody):
    body, error = read_contract_body(request, raw_body, required={"password"})
    if error:
        return error
    if not isinstance(body["password"], str) or len(body["password"]) > MAX_PASSWORD_LENGTH:
        return platform_error(request, "VALIDATION_FAILED", "密码必须是最多 256 个字符的字符串", 422)
    actor = request.state.auth_user
    if limited := login_limit(request, actor["username"]):
        return limited
    credentials = deps.services.store.get_auth_credentials(actor["username"])
    if (
        not credentials
        or credentials["id"] != actor["id"]
        or not deps.services.verify_password(body["password"], credentials["passwordHash"])
    ):
        return platform_error(request, "INVALID_CREDENTIALS", "密码不正确", 401)
    token_hash = session_token_hash(request.cookies.get(deps.services.settings.auth_cookie_name, ""))
    if not deps.services.store.reauthenticate_session(token_hash, actor["id"], credentials["passwordHash"]):
        raise AuthRequired
    return Response(status_code=204)


@router.post("/api/v1/auth/login")
def login(request: Request, raw_body: RequestBody):
    if not deps.services.settings.auth_enabled:
        return platform_error(request, "FORBIDDEN", "当前部署未启用身份认证", 409)
    body, body_error = read_contract_body(request, raw_body, required={"username", "password"})
    if body_error:
        return body_error
    username = str(body.get("username", "")).strip()
    if limited := login_limit(request, username):
        return limited
    credentials = deps.services.store.get_auth_credentials(username)
    password_valid = deps.services.verify_password(str(body.get("password", "")), credentials.get("passwordHash") if credentials else None)
    if credentials is None or not password_valid or not credentials.get("enabled", True):
        return platform_error(request, "INVALID_CREDENTIALS", "用户名或密码不正确", 401)
    user = {key: value for key, value in credentials.items() if key != "passwordHash"}
    request.state.auth_user = user
    return authenticated_response(request, user, credentials["passwordHash"])


@router.post("/api/v1/auth/logout")
def logout(request: Request):
    token = request.cookies.get(deps.services.settings.auth_cookie_name, "")
    if token:
        deps.services.store.delete_auth_session(session_token_hash(token))
    request.state.auth_user = None
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(
        deps.services.settings.auth_cookie_name, path="/", samesite="strict", secure=deps.services.settings.auth_cookie_secure
    )
    return response


@router.get("/api/v1/users")
def list_users():
    return page(deps.services.store.list_users())


@router.post("/api/v1/users", status_code=201)
def create_user(
    request: Request,
    raw_body: RequestBody,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required={"username", "password", "role"}, optional={"displayName"})
    if body_error:
        return body_error
    scope = "POST:/users"
    with deps.services.store.command() as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        try:
            username = validate_username(body.get("username"))
            password = validate_password(body.get("password"))
            role = validate_role(body.get("role"))
            display_name = validate_display_name(body.get("displayName"), username)
        except ValueError as exc:
            return platform_error(request, "VALIDATION_FAILED", str(exc), 422)
        try:
            user = db.create_user(
                username=username,
                password_hash=hash_password(password),
                role=role,
                display_name=display_name,
            )
        except UsernameTaken:
            return platform_error(request, "USERNAME_TAKEN", "用户名已存在", 409, pointer="/username")
        response.headers["Location"] = f"/api/v1/users/{user['id']}"
        db.record(scope, idempotency_key, body, 201, user)
        return user


@router.patch("/api/v1/users/{user_id}")
def update_user(
    user_id: str,
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required=set(), optional={"role", "displayName", "enabled", "password"})
    if body_error:
        return body_error
    scope = f"PATCH:/users/{user_id}"
    with deps.services.store.command() as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        if db.dialect.name == "postgresql":
            db.conn.execute("LOCK TABLE auth_users IN EXCLUSIVE MODE")
        target = db.get_user(user_id)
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
        try:
            user = db.update_user(user_id, **changes) if changes else target
        except ValueError as exc:
            if str(exc) == "LAST_ADMINISTRATOR":
                return platform_error(request, "LAST_ADMINISTRATOR", "不能移除最后一个可用的管理员账号", 409)
            raise
        if password_hash is not None:
            db.update_user_password(user_id, password_hash)
            user = db.get_user(user_id)
        db.record(scope, idempotency_key, body, 200, user)
        return user
