import os
import re
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from extrio.credentials import validate_stored_credentials
from extrio.model_budget import ModelLimits
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, platform_error, read_contract_body, replay, require_idempotency
from extrio.store import (
    Store,
)

router = APIRouter()


ALLOWED_MODEL_PROVIDERS = {"openai", "deepseek", "qwen", "custom"}
MODEL_PROVIDER_NAMES = {"openai": "OpenAI", "deepseek": "DeepSeek", "qwen": "阿里云百炼", "custom": "OpenAI 兼容服务"}


def model_setting_view(value: dict[str, Any] | None = None) -> dict[str, Any]:
    configured = value or {
        "provider": deps.services.settings.model_provider,
        "baseUrl": deps.services.settings.model_base_url,
        "model": deps.services.settings.model_name,
        "secretRef": deps.services.settings.model_secret_ref,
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


def provider_credentials(db: Store) -> dict[str, str]:
    stored = db.get_platform_setting("model-provider-credentials") or {}
    credentials = stored.get("credentials", {})
    return credentials if isinstance(credentials, dict) else {}


def model_configuration_view(value: dict[str, Any] | None = None, *, db: Store | None = None) -> dict[str, Any]:
    db = db or deps.services.store
    configured = value
    if configured is None:
        legacy = db.get_platform_setting("model")
        provider = legacy or {
            "provider": deps.services.settings.model_provider,
            "baseUrl": deps.services.settings.model_base_url,
            "model": deps.services.settings.model_name,
            "secretRef": deps.services.settings.model_secret_ref,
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

    encrypted_credentials = provider_credentials(db)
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
                "credentialConfigured": deps.services.credential_cipher.can_decrypt(encrypted_credentials.get(str(provider.get("id", ""))))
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


@router.get("/api/v1/settings/model")
def get_model_setting():
    configured = deps.services.store.get_platform_setting("model-configurations")
    return (
        legacy_model_setting_from_configuration(configured)
        if configured
        else model_setting_view(deps.services.store.get_platform_setting("model"))
    )


@router.put("/api/v1/settings/model")
def update_model_setting(request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required={"provider", "baseUrl", "model", "secretRef"})
    if body_error:
        return body_error
    scope = "PUT:/settings/model"
    with deps.services.store.command() as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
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
        db.lock_model_settings()
        # An encrypted provider key would take precedence over the requested environment reference.
        credentials = provider_credentials(db)
        if "provider_legacy" in credentials:
            del credentials["provider_legacy"]
            db.save_platform_setting("model-provider-credentials", {"credentials": credentials})
        saved = db.save_platform_setting(
            "model",
            {"provider": provider, "baseUrl": base_url, "model": model, "secretRef": secret_ref},
        )
        db.save_platform_setting(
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
        db.record(scope, idempotency_key, body, 200, value)
        return value


@router.get("/api/v1/settings/models")
def get_model_configuration():
    return model_configuration_view(deps.services.store.get_platform_setting("model-configurations"))


@router.put("/api/v1/settings/models")
def update_model_configuration(
    request: Request,
    raw_body: RequestBody,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required={"providers", "models", "defaultModelId"})
    if body_error:
        return body_error
    scope = "PUT:/settings/models"
    with deps.services.store.command() as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        normalized, validation_error = validate_model_configuration(body, request)
        if validation_error:
            return validation_error
        db.lock_model_settings()
        existing_credentials = provider_credentials(db)
        try:
            validate_stored_credentials(db, deps.services.credential_cipher, db.conn)
        except (ValueError, OSError):
            return platform_error(request, "KEY_MATERIAL_UNAVAILABLE", "凭据密钥不可用，请管理员恢复原密钥", 503)
        existing_configuration = db.get_platform_setting("model-configurations") or {}
        legacy_secret_refs = {
            str(provider.get("id")): str(provider.get("secretRef"))
            for provider in existing_configuration.get("providers", [])
            if provider.get("secretRef")
        }
        if not existing_configuration and deps.services.settings.model_secret_ref:
            legacy_secret_refs["provider_default"] = deps.services.settings.model_secret_ref
        next_credentials: dict[str, str] = {}
        normalized_providers = []
        for provider in normalized["providers"]:
            api_key = provider.pop("apiKey", None)
            provider_id = provider["id"]
            if api_key:
                next_credentials[provider_id] = deps.services.credential_cipher.encrypt(api_key)
            elif provider_id in existing_credentials:
                next_credentials[provider_id] = existing_credentials[provider_id]
            elif provider_id in legacy_secret_refs:
                provider["secretRef"] = legacy_secret_refs[provider_id]
            normalized_providers.append(provider)
        normalized["providers"] = normalized_providers
        db.save_platform_setting("model-provider-credentials", {"credentials": next_credentials})
        saved = db.save_platform_setting("model-configurations", normalized)
        value = model_configuration_view(saved, db=db)
        db.record(scope, idempotency_key, body, 200, value)
        return value


@router.get("/api/v1/settings/platform")
def get_platform_settings():
    detail = deps.services.store.get_platform_setting_value_detail("allowAnonymousHttp")
    if detail is None:
        return {"allowAnonymousHttp": deps.services.store.effective_allow_http_public(), "updatedBy": None, "updatedAt": None}
    return {
        "allowAnonymousHttp": str(detail["value"]).strip().lower() == "true",
        "updatedBy": detail["updatedBy"],
        "updatedAt": detail["updatedAt"],
    }


@router.put("/api/v1/settings/platform")
def update_platform_settings(request: Request, raw_body: RequestBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    body, body_error = read_contract_body(request, raw_body, required={"allowAnonymousHttp"})
    if body_error:
        return body_error
    scope = "PUT:/settings/platform"
    with deps.services.store.command() as db:
        if found := replay(scope, idempotency_key, body, request, db=db):
            return found
        flag = body.get("allowAnonymousHttp")
        if not isinstance(flag, bool):
            return platform_error(request, "VALIDATION_FAILED", "allowAnonymousHttp 必须是布尔值", 422, pointer="/allowAnonymousHttp")
        saved = db.set_platform_setting_value(
            "allowAnonymousHttp",
            "true" if flag else "false",
            updated_by=request.state.auth_user["id"] if request.state.auth_user else "system",
        )
        value = {
            "allowAnonymousHttp": saved["value"] == "true",
            "updatedBy": saved["updatedBy"],
            "updatedAt": saved["updatedAt"],
        }
        db.record(scope, idempotency_key, body, 200, value)
        return value
