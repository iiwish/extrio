import asyncio
import json

from fastapi import APIRouter, Request
from pydantic import ValidationError

from extrio import access_profiles as profiles
from extrio import profile_verify
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, platform_error, read_contract_body, request_audit

router = APIRouter()


@router.get("/api/v1/access-profiles")
def list_access_profiles():
    return {"items": profiles.list_profiles(deps.services.store)}


@router.get("/api/v1/access-profiles/{profile_id}")
def get_access_profile(profile_id: str):
    with deps.services.store.connect() as conn:
        return profiles.get(deps.services.store, conn, profile_id)


def change_profile(request, raw_body, action, profile_id=None):
    try:
        body = json.loads(raw_body) if isinstance(raw_body, bytes) else raw_body
        return profiles.change(
            deps.services.store,
            deps.services.credential_cipher,
            request_audit(request),
            action,
            body,
            profile_id,
            allow_localhost=deps.services.settings.allow_http_localhost,
        )
    except profiles.ProfileError:
        raise
    except profiles.CookieSetError:
        return platform_error(
            request, "VALIDATION_FAILED", "请按声明的键各填写一个非空 Cookie 值，使用分号或换行分隔，总长度不超过 16 KiB",
            422, pointer="/secret",
        )
    except ValueError as exc:
        if isinstance(exc, ValidationError) and any(e["loc"][:1] == ("injectionSpec",) for e in exc.errors(include_input=False)):
            return platform_error(
                request, "VALIDATION_FAILED", "注入配置无效。name 和 cookieNames 必须二选一，Cookie 键名最多 30 个且不能重复",
                422, pointer="/injectionSpec",
            )
        return platform_error(request, "VALIDATION_FAILED", "访问档案或凭据格式无效", 422)


@router.post("/api/v1/access-profiles", status_code=201)
def create_access_profile(request: Request, raw_body: RequestBody):
    return change_profile(request, raw_body, "create")


@router.put("/api/v1/access-profiles")
def replace_access_profile(request: Request, raw_body: RequestBody):
    body, error = read_contract_body(request, raw_body, required={"id"}, optional=set(profiles.Shape.model_fields) | {"secret"})
    if error:
        return error
    profile_id = body.pop("id")
    if not isinstance(profile_id, str):
        return platform_error(request, "VALIDATION_FAILED", "访问档案 ID 无效", 422)
    return change_profile(request, body, "update", profile_id)


@router.put("/api/v1/access-profiles/{profile_id}")
def update_access_profile(profile_id: str, request: Request, raw_body: RequestBody):
    return change_profile(request, raw_body, "update", profile_id)


@router.post("/api/v1/access-profiles/{profile_id}/rotate-secret")
def rotate_access_secret(profile_id: str, request: Request, raw_body: RequestBody):
    return change_profile(request, raw_body, "rotate", profile_id)


@router.post("/api/v1/access-profiles/{profile_id}/disable")
def disable_access_profile(profile_id: str, request: Request, raw_body: RequestBody):
    return change_profile(request, raw_body or b"{}", "disable", profile_id)


@router.post("/api/v1/access-profiles/{profile_id}/verify")
async def verify_access_profile(profile_id: str, request: Request, raw_body: RequestBody):
    body, error = read_contract_body(request, raw_body or b"{}", required=set(), optional={"targetUrl"})
    if error:
        return error
    store = deps.services.store
    url = body.get("targetUrl")
    try:
        provider, route = await asyncio.to_thread(profile_verify.prepare, store, deps.services.credential_cipher, profile_id, url)
    except profiles.ProfileError:
        raise
    except ValueError:
        return platform_error(request, "VALIDATION_FAILED", "请提供访问档案允许的 HTTPS 验证地址", 422, pointer="/targetUrl")
    result = await profile_verify.verify(url, provider, route)
    await asyncio.to_thread(profile_verify.audit, store, request_audit(request), provider, result)
    return result
