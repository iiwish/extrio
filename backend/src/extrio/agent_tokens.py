"""Scoped bearer principals. Only allow explicitly enumerated FastAPI routes."""
import logging
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import psycopg
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from extrio.auth import ROLES, session_token_hash, validate_role
from extrio.authz import SCOPES
from extrio.store import IdempotencyConflict, Store, payload_hash, utc_now

logger = logging.getLogger(__name__)


class RotationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graceHours: int = Field(default=24, strict=True, ge=0, le=72)
    expiresInDays: int = Field(default=30, strict=True, ge=1, le=90)


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    role: str
    scopes: list[str] = Field(min_length=1, max_length=len(SCOPES))
    expiresAt: AwareDatetime | None = None
    expiresInDays: int = Field(default=30, strict=True, ge=1, le=90)
    ownerType: Literal["user", "service"] = "user"
    allowedCollectionIds: list[str] | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.expiresAt and "expiresInDays" in self.model_fields_set:
            raise ValueError("choose one expiry")
        ids = self.allowedCollectionIds or []
        if len(ids) != len(set(ids)) or any(not key or len(key) > 200 for key in ids):
            raise ValueError("invalid collection IDs")
        return self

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
        now = datetime.now(UTC)
        if expiry is not None and not now < expiry <= now + timedelta(days=90):
            raise ValueError("expiry must be within 90 days")
        return expiry


def _issuer_active_sql(store):
    return f"(t.owner_type='service' OR (u.enabled={store.dialect.bool_true()} AND u.role='administrator'))"


def metadata(store, row, *, active_issuer=True):
    expires = row["expires_at"]
    expired = bool(expires and datetime.fromisoformat(expires) <= datetime.now(UTC))
    grace = row["grace_until"]
    if row["replaced_by_token_id"] and (not grace or datetime.fromisoformat(grace) <= datetime.now(UTC)):
        expired = True
    status = "active" if active_issuer else "issuer_inactive"
    if row["revoked_at"]:
        status = "revoked"
    elif expired:
        status = "expired"
    return {
        "id": row["id"], "name": row["name"], "tokenPrefix": row["token_prefix"], "role": row["role"],
        "scopes": store.dialect.decode_json(row["scopes_json"]), "createdByUserId": row["created_by_user_id"],
        "expiresAt": expires, "revokedAt": row["revoked_at"], "createdAt": row["created_at"], "lastUsedAt": row["last_used_at"],
        "status": status, "ownerType": row["owner_type"],
        "allowedCollectionIds": store.dialect.decode_json(row["allowed_collection_ids_json"]) if row["allowed_collection_ids_json"] else [],
        "replacedByTokenId": row["replaced_by_token_id"], "graceUntil": grace,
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
    expiry = (spec.expiresAt or datetime.now(UTC) + timedelta(days=spec.expiresInDays)).astimezone(UTC).isoformat()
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
            "INSERT INTO agent_tokens(id,name,token_prefix,token_hash,role,scopes_json,created_by_user_id,expires_at,created_at,"
            "owner_type,allowed_collection_ids_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (identity, spec.name, secret[:12], session_token_hash(secret), spec.role, store.dialect.json_param(spec.scopes),
             audit["actorId"], expiry, utc_now(), spec.ownerType, store.dialect.json_param(spec.allowedCollectionIds or [])),
        )
        value = metadata(store, conn.execute("SELECT * FROM agent_tokens WHERE id=?", (identity,)).fetchone())
        store._append_audit_event(conn, tenant_id=audit["tenantId"], target_type="agent_token", target_id=identity,
                                  audit={**audit, "action": "agent_token.created", "details": value}, before_digest=None, after_digest=None)
    return {**value, "token": secret}


def rotate(store, identity, spec, audit):
    # Serialize competing rotations and revocations. The new row, both audit
    # events and the old token deadline commit together, without a replay cache.
    with store.command() as db:
        lock = " FOR UPDATE OF t" if store.dialect.name == "postgresql" else ""
        row = db.conn.execute(
            f"SELECT t.*, {_issuer_active_sql(store)} AS issuer_active FROM agent_tokens t "
            "LEFT JOIN auth_users u ON u.id=t.created_by_user_id WHERE t.id=?" + lock, (identity,),
        ).fetchone()
        if not row:
            return None
        old = metadata(store, row, active_issuer=row["issuer_active"])
        if old["status"] != "active" or old["replacedByTokenId"]:
            raise IdempotencyConflict(identity)
        replacement = issue(db, TokenRequest(
            name=old["name"], role=old["role"], scopes=old["scopes"], ownerType=old["ownerType"],
            allowedCollectionIds=old["allowedCollectionIds"], expiresInDays=spec.expiresInDays,
        ), audit)
        deadline = datetime.now(UTC) + timedelta(hours=spec.graceHours)
        if old["expiresAt"]:
            deadline = min(deadline, datetime.fromisoformat(old["expiresAt"]))
        grace = deadline.isoformat()
        db.conn.execute("UPDATE agent_tokens SET replaced_by_token_id=?, grace_until=? WHERE id=?",
                        (replacement["id"], grace, identity))
        store._append_audit_event(
            db.conn, tenant_id=audit["tenantId"], target_type="agent_token", target_id=identity,
            audit={**audit, "action": "agent_token.rotated", "details": {"replacedByTokenId": replacement["id"], "graceUntil": grace}},
            before_digest=None, after_digest=None,
        )
        return replacement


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
            "SELECT t.* FROM agent_tokens t LEFT JOIN auth_users u ON u.id=t.created_by_user_id "
            f"WHERE t.token_hash=? AND t.revoked_at IS NULL AND {_issuer_active_sql(store)}",
            (session_token_hash(token),),
        ).fetchone()
    if not row or row["role"] not in ROLES or (info := metadata(store, row))["status"] != "active":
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
            "scopes": info["scopes"], "ownerType": info["ownerType"], "allowedCollectionIds": info["allowedCollectionIds"]}
