from typing import Literal

from fastapi import APIRouter, Query, Request

from extrio import sites
from extrio.network_controls import ROUTING_KEYS
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, platform_error, read_contract_body, request_audit

router = APIRouter(prefix="/api/v1")


@router.get("/sites")
def list_sites(
    host: str = Query("", max_length=253),
    health: Literal["all", "healthy", "degraded", "failing", "idle"] = "all",
    window_hours: int = Query(24, alias="windowHours", ge=1, le=168),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
):
    return sites.list_sites(deps.services.store, host, health, window_hours, page, limit)


@router.get("/failure-clusters")
def list_failure_clusters(
    host: str = Query("", max_length=253),
    error_code: str = Query("", alias="errorCode", max_length=100),
    window_hours: int = Query(24, alias="windowHours", ge=1, le=168),
):
    return sites.failure_clusters(deps.services.store, host, error_code, window_hours)


def change(request, host, action, body=None):
    result = sites.change_site(deps.services.store, host, action, request_audit(request), body)
    return result or platform_error(request, "SITE_NOT_FOUND", "站点不存在或没有活跃来源", 404)


@router.post("/sites/{host}/pause-schedules")
def pause_schedules(request: Request, host: str):
    return change(request, host, "pause-schedules")


@router.post("/sites/{host}/resume-schedules")
def resume_schedules(request: Request, host: str):
    return change(request, host, "resume-schedules")


@router.post("/sites/{host}/network-policy")
def set_network_policy(request: Request, host: str, raw: RequestBody):
    body, error = read_contract_body(request, raw, required=set(), optional=ROUTING_KEYS)
    return error or change(request, host, "network-policy", body)


@router.post("/sites/{host}/schedule-policy")
def set_schedule_policy(request: Request, host: str, raw: RequestBody):
    body, error = read_contract_body(
        request, raw, required={"items", "cronExpression"}, optional={"timezone", "staggerMinutes", "preserveEnabled"}
    )
    try:
        return error or change(request, host, "schedule-policy", body)
    except sites.InvalidSchedulePolicy as exc:
        return platform_error(request, "VALIDATION_FAILED", str(exc), 422, pointer="/")
