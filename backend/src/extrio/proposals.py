"""One locked transaction for proposal validation, domain command, audit and decision."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from extrio import authz
from extrio.collection_workflows import lock_collector
from extrio.collector_lifecycle import definition_command, lifecycle_command, lifecycle_plan
from extrio.integrity import IntegrityError
from extrio.receipts import receipt, summary
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE, payload_hash, utc_now

ALLOWED_REVIEW_DECISIONS = frozenset({"approved", "risk_accepted", "excluded"})
JSON_BYTE_LIMIT = 65536
Action = Literal["publish_rule", "delete_collector", "delete_collection", "toggle_schedule", "update_collector_intent", "replay_delivery"]
Status = Literal["pending", "approved", "rejected", "expired", "executed", "failed"]


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    action: Action
    targetType: Literal["collector", "collection", "delivery"]
    targetId: str = Field(min_length=1, max_length=200)
    expectedRevision: int = Field(ge=0, le=2147483647)
    payload: dict = Field(default_factory=dict)
    payloadDigest: str | None = None
    impactSummary: dict = Field(default_factory=dict)
    rationale: str = Field(min_length=1, max_length=2000)
    expiresInSeconds: int = Field(default=86400, ge=1, le=604800)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    note: str = Field(default="", max_length=2000)


class Error(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status


def locked_target(store, kind, key, action):
    conn = store.conn
    # Keep derived review inputs out of the legacy full-state hash and audit digest.
    extras = {}
    if kind == "collection":
        store._lock_collection(conn, key)
        value = store.get_collection(key, conn)
        revision = value["revision"]
    elif kind == "delivery":
        suffix = " FOR UPDATE" if store.dialect.name == "postgresql" else ""
        row = conn.execute("SELECT * FROM deliveries WHERE id=?" + suffix, (key,)).fetchone()
        if not row:
            raise Error("TARGET_NOT_FOUND", 404)
        value = store._delivery_view(row)
        revision = value["redeliveryCount"]
    else:
        lock_collector(store, conn, key)
        value = store.get_collector(key, conn)
        revision = value.get("managementRevision", 0)
        if action in ("toggle_schedule", "update_collector_intent", "delete_collector") and not value.get("schedule"):
            row = conn.execute("SELECT data FROM collector_schedules WHERE collector_id=?", (key,)).fetchone()
            if row:
                extras["schedule"] = store._decode(row)
        if action == "delete_collector":
            extras["plan"] = lifecycle_plan(store, key, conn)
            extras["sinkIds"] = [
                row["id"] for row in conn.execute("SELECT id FROM sinks WHERE collector_id=? ORDER BY id", (key,)).fetchall()
            ]
    return value, revision, extras


def target_digest(action: Action, target: dict, extras: dict) -> str:
    """Bind approvals to reviewed inputs, independent of collection activity."""
    schedule = target.get("schedule") or extras.get("schedule") or {}
    if action == "toggle_schedule":
        snapshot = {key: target.get(key) for key in ("status", "activeRuleVersion", "activeCollectionPolicyId")}
        snapshot["schedule"] = {key: schedule.get(key) for key in ("id", "revision", *DEFAULT_COLLECTOR_SCHEDULE)}
    elif action == "publish_rule":
        snapshot = {key: target.get(key) for key in (
            "candidate", "reviewDecisions", "status", "activeRuleVersion", "collectionId",
            "collectionVersion", "pendingCollectionVersion", "collectionMigration",
        )}
    elif action in ("update_collector_intent", "delete_collector"):
        snapshot = {key: target.get(key) for key in (
            "name", "sourceUrl", "collectionId", "status", "activeRuleVersion", "collectionVersion", "pendingCollectionVersion",
        )}
        snapshot["scheduleEnabled"] = schedule.get("enabled")
        if action == "update_collector_intent":
            snapshot.update({key: target.get(key) for key in ("intent", "sourceHost", "candidate")})
        else:
            snapshot.update(lifecycle=target.get("lifecycle"), hasHistory=bool(extras["plan"]["hasHistory"]), sinkIds=extras["sinkIds"])
    else:
        # Collection deletion and delivery replay still require the full reviewed state.
        snapshot = target
    return "v2:" + payload_hash({"id": target["id"], "action": action, "snapshot": snapshot})


def matches_target(action: Action, target: dict, extras: dict, stored: str) -> bool:
    # Unversioned pending proposals contain only the original full-state hash.
    # They can be approved only when that exact reviewed state still exists.
    return stored == (target_digest(action, target, extras) if stored.startswith("v2:") else payload_hash(target))


def validate(spec):
    for value in (spec.payload, spec.impactSummary):
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (ValueError, RecursionError) as exc:
            raise Error("INVALID_PROPOSAL", 422) from exc
        if len(encoded) > JSON_BYTE_LIMIT:
            raise Error("PROPOSAL_TOO_LARGE", 422)
    kind = {"delete_collection": "collection", "replay_delivery": "delivery"}.get(spec.action, "collector")
    p = spec.payload
    expected = {"toggle_schedule": {"enabled"}, "publish_rule": {"reviewDecisions"}, "update_collector_intent": {"intent"}}
    if spec.targetType != kind or set(p) != expected.get(spec.action, set()):
        raise Error("INVALID_PROPOSAL", 422)
    if "enabled" in p and type(p["enabled"]) is not bool:
        raise Error("INVALID_PROPOSAL", 422)
    if "intent" in p and (not isinstance(p["intent"], str) or not 1 <= len(p["intent"].strip()) <= 10000):
        raise Error("INVALID_PROPOSAL", 422)
    if "reviewDecisions" in p and (
        not isinstance(p["reviewDecisions"], dict)
        or any(not isinstance(v, str) or v not in ALLOWED_REVIEW_DECISIONS for v in p["reviewDecisions"].values())
    ):
        raise Error("INVALID_PROPOSAL", 422)
    if spec.payloadDigest is not None and spec.payloadDigest != payload_hash(p):
        raise Error("PAYLOAD_DIGEST_MISMATCH")


def view(store, row, *, now=None):
    if row is None:
        raise Error("PROPOSAL_NOT_FOUND", 404)
    return {
        "id": row["id"],
        "action": row["action"],
        "targetType": row["target_type"],
        "targetId": row["target_id"],
        "expectedRevision": row["expected_revision"],
        "payloadDigest": row["payload_digest"],
        "status": "expired" if row["status"] == "pending" and row["expires_at"] <= (now or utc_now()) else row["status"],
        "payload": store.dialect.decode_json(row["payload_json"]),
        "impactSummary": store.dialect.decode_json(row["impact_summary_json"]),
        "rationale": row["rationale"],
        "webReviewPath": row["web_review_path"],
        "expiresAt": row["expires_at"],
        "createdAt": row["created_at"],
        "proposedBy": {"type": row["proposed_by_actor_type"], "id": row["proposed_by_id"], "name": row["proposed_by_name"]},
        "decidedByUserId": row["decided_by_user_id"],
        "decisionNote": row["decision_note"],
        "decidedAt": row["decided_at"],
        "executedAt": row["executed_at"],
        "receipt": store.dialect.decode_json(row["receipt_json"]) if row["receipt_json"] else None,
    }


def fetch(store, conn, key):
    return view(store, conn.execute("SELECT * FROM agent_proposals WHERE id=?", (key,)).fetchone())


def read(store, actor, key=None, status=None, page=1, limit=50):
    with store.connect() as conn:
        now = utc_now()
        own = actor.get("agentTokenId") and "read:all" not in actor["scopes"]
        if key:
            row = conn.execute("SELECT * FROM agent_proposals WHERE id=?", (key,)).fetchone()
            result = view(store, row)
            if not authz.authorize(actor, "proposal.read", {"collectionId": row["collection_id"]}).allowed:
                raise Error("FORBIDDEN", 403)
            if own and result["proposedBy"]["id"] != actor["id"]:
                raise Error("PROPOSAL_NOT_FOUND", 404)
            return result
        filters = []
        params = ()
        if ids := actor.get("allowedCollectionIds"):
            filters.append("collection_id IN (" + ",".join("?" for _ in ids) + ")")
            params += tuple(ids)
        if status == "pending":
            filters.append("status='pending' AND expires_at>?")
            params += (now,)
        elif status == "expired":
            filters.append("(status='expired' OR (status='pending' AND expires_at<=?))")
            params += (now,)
        elif status:
            filters.append("status=?")
            params += (status,)
        if own:
            filters.append("proposed_by_id=?")
            params += (actor["id"],)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        total = conn.execute("SELECT COUNT(*) AS n FROM agent_proposals" + where, params).fetchone()["n"]
        rows = conn.execute(
            "SELECT * FROM agent_proposals" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
            (*params, limit, (page - 1) * limit),
        )
        return {"items": [view(store, r, now=now) for r in rows], "total": total}


def create(store, spec, actor, audit, idempotency_key=None):
    validate(spec)
    key = "proposal_" + uuid.uuid4().hex
    encode = store.dialect.json_param
    expires = (datetime.now(UTC) + timedelta(seconds=spec.expiresInSeconds)).isoformat().replace("+00:00", "Z")
    with store.command() as scoped:
        conn = scoped.conn
        scope = actor["id"] + ":POST:/proposals"
        body = spec.model_dump(mode="json")
        if idempotency_key and (previous := scoped.idempotency_replay(scope, idempotency_key, body)):
            return fetch(store, conn, previous[1]["id"])
        try:
            target, rev, extras = locked_target(scoped, spec.targetType, spec.targetId, spec.action)
        except ValueError as exc:
            raise Error("TARGET_NOT_FOUND", 404) from exc
        if spec.targetType == "delivery":
            owner = scoped.delivery_owner(target["id"])
        elif spec.targetType == "collection":
            owner = spec.targetId
        else:
            owner = target.get("collectionId")
        if not authz.authorize(actor, "proposal.create", {"collectionId": owner}).allowed:
            raise Error("FORBIDDEN", 403)
        if rev != spec.expectedRevision:
            raise Error("REVISION_CONFLICT")
        before = {**summary(target), **extras}
        if spec.action == "publish_rule":
            candidate = target.get("candidate") or {}
            fields = candidate.get("fields", [])
            if set(spec.payload["reviewDecisions"]) != {field["key"] for field in fields}:
                raise Error("REVIEW_DECISION_INVALID", 422)
            before.update(fields=fields, candidateDigest=payload_hash(candidate))
        impact = {"before": before, "proposed": spec.impactSummary, "requiresAdmin": spec.action != "publish_rule"}
        proposer = {"type": actor.get("actorType", "user"), "id": actor["id"], "name": actor.get("displayName") or actor["id"]}
        event = store._append_audit_event(
            conn,
            tenant_id=audit["tenantId"],
            target_type="proposal",
            target_id=key,
            audit={
                **audit,
                "action": "proposal.created",
                "details": {"proposedBy": proposer, "action": spec.action, "targetId": spec.targetId},
            },
            before_digest=None,
            after_digest=payload_hash(spec.payload),
        )
        rec = receipt("create_proposal", "proposal", key, {}, {"id": key, "status": "pending"}, event)
        conn.execute(
            """INSERT INTO agent_proposals(id,target_type,target_id,action,expected_revision,target_digest,
        payload_json,payload_digest,impact_summary_json,rationale,status,proposed_by_actor_type,proposed_by_id,proposed_by_name,
        web_review_path,expires_at,created_at,receipt_json,collection_id) VALUES(?,?,?,?,?,?,?,?,?,?,'pending',?,?,?,?,?,?,?,?)""",
            (
                key,
                spec.targetType,
                spec.targetId,
                spec.action,
                rev,
                target_digest(spec.action, target, extras),
                encode(spec.payload),
                payload_hash(spec.payload),
                encode(impact),
                spec.rationale,
                proposer["type"],
                proposer["id"],
                proposer["name"],
                "/proposals/" + key,
                expires,
                utc_now(),
                encode(rec),
                owner,
            ),
        )
        if idempotency_key:
            scoped.record(scope, idempotency_key, body, 201, {"id": key})
        return fetch(store, conn, key)


def execute(store, p, target, extras, audit, publish):
    key, action, body = p["targetId"], p["action"], p["payload"]
    if action == "publish_rule":
        return publish(store, target, body["reviewDecisions"], audit)
    if action == "toggle_schedule":
        schedule = target.get("schedule") or extras.get("schedule") or {}
        values = {k: schedule.get(k, default) for k, default in DEFAULT_COLLECTOR_SCHEDULE.items()}
        return store.save_schedule(key, {**values, **body}, store.conn)
    if action == "delete_collection":
        store.delete_collection(key, p["expectedRevision"], store.conn)
        return {"id": key, "deleted": True}
    if action == "delete_collector":
        plan = extras["plan"]
        return lifecycle_command(store, key, {"action": "delete", "planDigest": plan["planDigest"]}, p["id"], audit)[1]
    if action == "update_collector_intent":
        normalized = {k: target[k] for k in ("name", "sourceUrl", "sourceHost")}
        normalized["intent"] = body["intent"].strip()
        return definition_command(store, key, {"managementRevision": p["expectedRevision"], **normalized}, p["id"], audit, normalized)[1]
    if action == "replay_delivery":
        return store.redeliver_delivery(key, audit=audit)
    raise Error("INVALID_PROPOSAL", 422)


def decide(store, key, approve, note, actor, audit, publish):
    action = "proposal.approve" if approve else "proposal.reject"
    if not authz.authorize(actor, action).allowed:
        raise Error("FORBIDDEN", 403)
    if not approve and not note:
        raise Error("DECISION_NOTE_REQUIRED", 422)
    with store.command() as scoped:
        conn = scoped.conn
        suffix = " FOR UPDATE" if store.dialect.name == "postgresql" else ""
        row = conn.execute("SELECT * FROM agent_proposals WHERE id=?" + suffix, (key,)).fetchone()
        p = view(store, row)
        # Recheck enabled status and role under lock in case the session changed while waiting.
        user = conn.execute(
            f"SELECT role FROM auth_users WHERE id=? AND enabled={store.dialect.bool_true()}" + suffix, (actor["id"],)
        ).fetchone()
        if not user or not authz.authorize({**actor, "role": user["role"]}, action, p).allowed:
            raise Error("FORBIDDEN", 403)
        if p["status"] != "pending" or p["expiresAt"] <= utc_now():
            raise Error("PROPOSAL_NOT_PENDING")
        if payload_hash(p["payload"]) != p["payloadDigest"]:
            raise Error("PAYLOAD_DIGEST_MISMATCH")
        details = {
            "proposalId": key,
            "proposedBy": p["proposedBy"],
            "payloadDigest": p["payloadDigest"],
            "approvedBy" if approve else "rejectedBy": actor["id"],
        }
        before, after = p, {"id": key, "status": "rejected"}
        kind, target_id, action = "proposal", key, "reject_proposal"
        if approve:
            kind, target_id, action = p["targetType"], p["targetId"], p["action"]
            try:
                before, revision, extras = locked_target(scoped, kind, target_id, action)
                if revision != p["expectedRevision"] or not matches_target(action, before, extras, row["target_digest"]):
                    raise Error("REVISION_CONFLICT")
                if p["expiresAt"] <= utc_now():
                    raise Error("PROPOSAL_NOT_PENDING")
                after = execute(scoped, p, before, extras, {**audit, "details": details}, publish)
            except (ValueError, KeyError, IntegrityError) as exc:
                raise Error("PROPOSAL_CONFLICT") from exc
        event = store._append_audit_event(
            conn,
            tenant_id=audit["tenantId"],
            target_type=kind,
            target_id=target_id,
            audit={**audit, "action": action, "details": details},
            before_digest=payload_hash(before),
            after_digest=payload_hash(after),
        )
        rec = receipt(action, kind, target_id, before, after, event)
        now = utc_now()
        conn.execute(
            """UPDATE agent_proposals SET status=?,decided_by_user_id=?,decision_note=?,decided_at=?,executed_at=?,
                      receipt_json=? WHERE id=?""",
            ("executed" if approve else "rejected", actor["id"], note, now, now if approve else None, store.dialect.json_param(rec), key),
        )
        return fetch(store, conn, key)
