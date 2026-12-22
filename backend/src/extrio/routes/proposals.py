from fastapi import APIRouter, Header, Query, Request

from extrio import proposals
from extrio.routes import dependencies as deps
from extrio.routes.common import platform_error, request_audit, require_idempotency
from extrio.routes.publishing import publish_reviewed
from extrio.store import (
    IdempotencyConflict,
)

router = APIRouter()


@router.post("/api/v1/proposals", status_code=201)
def create_proposal(request: Request, spec: proposals.Proposal, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if idempotency_key is not None and (error := require_idempotency(request, idempotency_key)):
        return error
    try:
        return proposals.create(deps.services.store, spec, request.state.auth_user, request_audit(request), idempotency_key)
    except IdempotencyConflict:
        return platform_error(request, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key 已被不同请求占用", 409)


@router.get("/api/v1/proposals")
def list_proposals(
    request: Request, status: proposals.Status | None = None, page: int = Query(1, ge=1, le=1000000), limit: int = Query(50, ge=1, le=100)
):
    return proposals.read(deps.services.store, request.state.auth_user, status=status, page=page, limit=limit)


@router.get("/api/v1/proposals/{proposal_id}")
def get_proposal(proposal_id: str, request: Request):
    return proposals.read(deps.services.store, request.state.auth_user, key=proposal_id)


@router.post("/api/v1/proposals/{proposal_id}/approve")
def approve_proposal(proposal_id: str, request: Request, spec: proposals.Decision | None = None):
    return proposals.decide(
        deps.services.store, proposal_id, True, spec.note if spec else "", request.state.auth_user, request_audit(request), publish_reviewed
    )


@router.post("/api/v1/proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: str, request: Request, spec: proposals.Decision):
    return proposals.decide(
        deps.services.store, proposal_id, False, spec.note, request.state.auth_user, request_audit(request), publish_reviewed
    )
