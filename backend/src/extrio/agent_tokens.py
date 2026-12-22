"""Scoped bearer principals. Only allow explicitly enumerated FastAPI routes."""
import logging
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from extrio.auth import ROLES, session_token_hash, validate_role
from extrio.store import IdempotencyConflict, Store, payload_hash, utc_now

logger = logging.getLogger(__name__)

DATA_PATHS = {
    "/items", "/items/export", "/items/{item_id}", "/collections", "/collections/{collection_id}/schema",
    "/collections/{collection_id}/summary",
}
READ_PATHS = DATA_PATHS | {
    "/collections/{collection_id}", "/collectors", "/collectors/{collector_id}", "/collectors/{collector_id}/sinks",
    "/collectors/{collector_id}/deliveries", "/runs", "/runs/{run_id}", "/runs/{run_id}/evidence",
    "/ai-runs", "/ai-runs/{ai_run_id}", "/operations/{operation_id}", "/deliveries/{delivery_id}",
}
WRITE_SCOPES = {
    "/proposals": "proposals:create",
    "/collectors/{collector_id}/repairs": "proposals:create",
    "/collections": "collections:write",
    "/collectors": "collectors:write",
    "/collectors/{collector_id}/runs": "runs:trigger",
    "/operations/{operation_id}/cancel": "runs:cancel",
    "/collectors/{collector_id}/explorations": "proposals:create",
}
SCOPES = {"analytics:query", "read:all", "data:read", *WRITE_SCOPES.values()}


def permitted(method, path, scopes):
    if method == "GET" and path in {"/healthz", "/readyz", "/api/v1/agent-identity"}:
        return True
    if not path.startswith("/api/v1/"):
        return False
    route = path.removeprefix("/api/v1")
    if method == "POST" and route == "/analytics/query":
        return bool({"analytics:query", "data:read"}.intersection(scopes))
    if method == "PATCH" and route == "/collections/{collection_id}":
        return "collections:write" in scopes
    if method == "GET" and route in {"/proposals", "/proposals/{proposal_id}"}:
        return bool({"read:all", "proposals:create"}.intersection(scopes))
    if method == "GET":
        return (route in DATA_PATHS and "data:read" in scopes) or (route in READ_PATHS and "read:all" in scopes)
    return method == "POST" and WRITE_SCOPES.get(route) in scopes


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    role: str
    scopes: list[str] = Field(min_length=1, max_length=len(SCOPES))
    expiresAt: AwareDatetime | None = None

    @field_validator("role")
    @classmethod
    def check_role(cls, role):
        return validate_role(role)

    @field_validator("scopes")
    @classmethod
    def check_scopes(cls, scopes):
        if not set(scopes) <= SCOPES or len(scopes) != len(set(scopes)):
            raise ValueError("invalid scopes")
        return scopes

    @field_validator("expiresAt")
    @classmethod
    def check_expiry(cls, expiry):
        if expiry is not None and expiry <= datetime.now(UTC):
            raise ValueError("expiry must be in the future")
        return expiry


def _issuer_active_sql(store):
    return f"u.enabled={store.dialect.bool_true()} AND u.role='administrator'"


def metadata(store, row, *, active_issuer=True):
    expires = row["expires_at"]
    expired = bool(expires and datetime.fromisoformat(expires) <= datetime.now(UTC))
    status = "active" if active_issuer else "issuer_inactive"
    if row["revoked_at"]:
        status = "revoked"
    elif expired:
        status = "expired"
    return {
        "id": row["id"], "name": row["name"], "tokenPrefix": row["token_prefix"], "role": row["role"],
        "scopes": store.dialect.decode_json(row["scopes_json"]), "createdByUserId": row["created_by_user_id"],
        "expiresAt": expires, "revokedAt": row["revoked_at"], "createdAt": row["created_at"], "lastUsedAt": row["last_used_at"],
        "status": status,
    }


def list_tokens(store: Store):
    with store.connect() as conn:
        rows = conn.execute(
            f"SELECT t.*, ({_issuer_active_sql(store)}) AS issuer_active FROM agent_tokens t "
            "LEFT JOIN auth_users u ON u.id=t.created_by_user_id ORDER BY t.created_at DESC"
        ).fetchall()
        return [metadata(store, row, active_issuer=row["issuer_active"]) for row in rows]


def issue(store: Store, spec: TokenRequest, audit: dict, key: str | None = None):
    secret = "ext_" + secrets.token_urlsafe(32)
    identity = "agent_" + uuid.uuid4().hex
    expiry = spec.expiresAt.astimezone(UTC).isoformat().replace("+00:00", "Z") if spec.expiresAt else None
    with store.transaction() as conn:
        if key:
            # Reserve the request atomically, never persist or replay the issuance response.
            reserved = conn.execute(
                "INSERT INTO idempotency(scope,key,request_hash,status_code,response,created_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(scope,key) DO NOTHING",
                ("agent_tokens:" + audit["actorId"], key, payload_hash(spec.model_dump(mode="json")), 201,
                 store.dialect.json_param({"id": identity}), utc_now()),
            )
            if not reserved.rowcount:
                raise IdempotencyConflict(key)
        conn.execute(
            "INSERT INTO agent_tokens(id,name,token_prefix,token_hash,role,scopes_json,created_by_user_id,expires_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (identity, spec.name, secret[:12], session_token_hash(secret), spec.role, store.dialect.json_param(spec.scopes),
             audit["actorId"], expiry, utc_now()),
        )
        value = metadata(store, conn.execute("SELECT * FROM agent_tokens WHERE id=?", (identity,)).fetchone())
        store._append_audit_event(conn, tenant_id=audit["tenantId"], target_type="agent_token", target_id=identity,
                                  audit={**audit, "action": "agent_token.created", "details": value}, before_digest=None, after_digest=None)
    return {**value, "token": secret}


def revoke(store: Store, identity: str, audit: dict):
    with store.transaction() as conn:
        changed = conn.execute("UPDATE agent_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (utc_now(), identity))
        if changed.rowcount:
            store._append_audit_event(conn, tenant_id=audit["tenantId"], target_type="agent_token", target_id=identity,
                                      audit={**audit, "action": "agent_token.revoked"}, before_digest=None, after_digest=None)
        row = conn.execute("SELECT * FROM agent_tokens WHERE id=?", (identity,)).fetchone()
        return metadata(store, row) if row else None


def authenticate(store: Store, token: str):
    with store.connect() as conn:
        row = conn.execute(
            "SELECT t.* FROM agent_tokens t JOIN auth_users u ON u.id=t.created_by_user_id "
            f"WHERE t.token_hash=? AND t.revoked_at IS NULL AND {_issuer_active_sql(store)}",
            (session_token_hash(token),),
        ).fetchone()
    if not row or row["role"] not in ROLES or metadata(store, row)["status"] != "active":
        return None
    now = datetime.now(UTC)
    threshold = now - timedelta(minutes=1)
    if not row["last_used_at"] or datetime.fromisoformat(row["last_used_at"]) < threshold:
        # Keep SQLite in autocommit mode. A normal SQLite transaction takes
        # BEGIN IMMEDIATE before we can reduce the connection's busy timeout.
        try:
            sqlite = store.dialect.name == "sqlite"
            with (store.connect() if sqlite else store.transaction()) as conn:
                if sqlite:
                    conn.execute("PRAGMA busy_timeout=0")
                else:
                    conn.execute("SET LOCAL lock_timeout = '50ms'")
                conn.execute("UPDATE agent_tokens SET last_used_at=? WHERE id=? AND revoked_at IS NULL "
                             "AND (last_used_at IS NULL OR last_used_at<?)",
                             (utc_now(), row["id"], threshold.isoformat().replace("+00:00", "Z")))
        except (sqlite3.DatabaseError, psycopg.DatabaseError) as exc:
            logger.warning("Agent last_used_at update failed for %s (%s)", row["id"], type(exc).__name__)
    return {"id": row["id"], "displayName": row["name"], "agentTokenId": row["id"], "actorType": "agent", "role": row["role"],
            "scopes": store.dialect.decode_json(row["scopes_json"])}
