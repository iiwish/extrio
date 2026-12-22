from fastapi import APIRouter, Request

from extrio import analytics
from extrio.routes import dependencies as deps
from extrio.routes.common import check_owner, platform_error

router = APIRouter()


@router.post("/api/v1/analytics/query")
def query_analytics(request: Request, spec: analytics.Query):
    check_owner(request, spec.collectionId)
    try:
        return analytics.query(deps.services.store, spec)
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


@router.post("/api/v1/analytics/rebuild")
def rebuild_analytics(request: Request, spec: analytics.Rebuild | None = None):
    try:
        return analytics.rebuild(deps.services.store, spec.collectionId if spec else None)
    except KeyError:
        return platform_error(request, "COLLECTION_NOT_FOUND", "Collection not found", 404)


@router.get("/api/v1/analytics/status")
def analytics_status():
    return analytics.status(deps.services.store)
