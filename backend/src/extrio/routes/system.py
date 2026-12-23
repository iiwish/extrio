from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from extrio import authz, operational_reads
from extrio.metrics import METRICS_CONTENT_TYPE, render_metrics
from extrio.pdf_extraction import ocr_status
from extrio.routes import dependencies as deps
from extrio.runtime_health import runtime_status

router = APIRouter()


@router.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
def demo_robots():
    return "User-agent: *\nAllow: /demo/\nDisallow: /\n"


@router.get("/healthz", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok", "contract": "extrio.control-plane.v1"}


@router.get("/readyz", include_in_schema=False)
def readiness(request: Request):
    try:
        state = runtime_status(deps.services.store, request.app.state.deployment_digest, deps.services.settings)
    except Exception:
        return JSONResponse({"ready": False}, status_code=503)
    return JSONResponse({"ready": state["ready"]}, status_code=200 if state["ready"] else 503)


@router.get("/api/v1/runtime")
def runtime_diagnostics(request: Request):
    result = runtime_status(deps.services.store, request.app.state.deployment_digest, deps.services.settings)
    result["ocr"] = ocr_status(deps.services.settings)
    if not authz.authorize(request.state.auth_user, "network.read").allowed:
        result.pop("slots")
        result.pop("proxyHealth")
    return result


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Prometheus scrape endpoint; public only when explicitly enabled."""

    if not deps.services.settings.metrics_enabled:
        return Response(status_code=404)
    return Response(render_metrics(deps.services.store), media_type=METRICS_CONTENT_TYPE)


@router.get("/gather-spec.schema.json", include_in_schema=False)
def gather_spec_schema() -> JSONResponse:
    return JSONResponse(deps.services.contracts.gather_schema)


@router.get("/api/v1/data-freshness")
def get_data_freshness(
    request: Request, collection_id: str | None = Query(None, alias="collectionId", min_length=1, max_length=128),
    page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200),
):
    return operational_reads.freshness(deps.services.store, request.state.allowed_ids, collection_id, page, limit)


@router.get("/api/v1/operational-diagnostics")
def get_operational_diagnostics(
    request: Request, collection_id: str | None = Query(None, alias="collectionId", min_length=1, max_length=128),
    window_hours: int = Query(24, alias="windowHours", ge=1, le=168),
):
    return operational_reads.diagnostics(deps.services.store, request.state.allowed_ids, collection_id, window_hours)
