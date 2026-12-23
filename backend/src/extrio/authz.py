"""Default-deny domain policies. Resource IDs must come from authoritative records."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from extrio.auth import ROLE_ADMINISTRATOR, ROLE_ENGINEER, ROLE_REVIEWER, ROLES

ADMIN = (ROLE_ADMINISTRATOR,)
ENGINEERS = (*ADMIN, ROLE_ENGINEER)
REVIEWERS = (*ADMIN, ROLE_REVIEWER)


@dataclass(frozen=True)
class Policy:
    roles: tuple[str, ...]
    # None excludes agents. An empty tuple permits any authenticated agent.
    agent_scopes: tuple[str, ...] | None = None
    step_up: bool = False


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str = ""


POLICIES = {
    "identity.read": Policy(ROLES, ()),
    "console.read": Policy(ROLES),
    "auth.session": Policy(ROLES),
    "auth.reauthenticate": Policy(ROLES),
    "user.read": Policy(ADMIN),
    "user.manage": Policy(ADMIN, step_up=True),
    "profile.read": Policy((*ENGINEERS, ROLE_REVIEWER)),
    "ops_alert.read": Policy(ENGINEERS),
    "ops_alert.manage": Policy(ADMIN),
    "profile.manage": Policy(ADMIN, step_up=True),
    "token.read": Policy(ADMIN),
    "token.revoke": Policy(ADMIN),
    "token.manage": Policy(ADMIN, step_up=True),
    "network.read": Policy(ENGINEERS),
    "network.manage": Policy(ADMIN),
    "settings.manage": Policy(ADMIN),
    "collection.read": Policy(ROLES, ("read:all", "data:read")),
    "collection.detail": Policy(ROLES, ("read:all",)),
    "collection.create": Policy(ENGINEERS, ("collections:write",)),
    "collection.edit": Policy(ENGINEERS, ("collections:write",)),
    "collection.manage": Policy(ENGINEERS),
    "collection.publish": Policy(REVIEWERS),
    "collector.read": Policy(ROLES, ("read:all",)),
    "collector.create": Policy(ENGINEERS, ("collectors:write",)),
    "collector.manage": Policy(ENGINEERS),
    "rule.publish": Policy(REVIEWERS),
    "ai.explore": Policy(ENGINEERS, ("ai:explore",)),
    "run.read": Policy(ROLES, ("read:all",)),
    "run.trigger": Policy(ENGINEERS, ("runs:trigger",)),
    "run.cancel": Policy(ENGINEERS, ("runs:cancel",)),
    "run.recover": Policy(ENGINEERS),
    "item.read": Policy(ROLES, ("read:all", "data:read")),
    "data.export": Policy(ROLES, ("data:export",)),
    "analytics.query": Policy(ROLES, ("analytics:query",)),
    "analytics.manage": Policy(ADMIN),
    "delivery.read": Policy(ROLES, ("read:all",)),
    "webhook.manage": Policy(ENGINEERS),
    "delivery_target.read": Policy(ENGINEERS),
    "delivery_target.manage": Policy(ADMIN, step_up=True),
    "sink.bind": Policy(ENGINEERS, step_up=True),
    "sink.operate": Policy(ADMIN),
    "sink.manage": Policy(ADMIN, step_up=True),
    "proposal.read": Policy(ROLES, ("read:all", "proposals:create")),
    "proposal.create": Policy(ENGINEERS, ("proposals:create",)),
    "proposal.approve": Policy(REVIEWERS),
    "proposal.reject": Policy(REVIEWERS),
}
SCOPES = {scope for policy in POLICIES.values() for scope in policy.agent_scopes or ()}


def authorize(principal, action, resource=None) -> Decision:
    policy = POLICIES.get(action)
    denied = Decision(False, "FORBIDDEN")
    if not principal or not principal.get("enabled", True):
        return Decision(False, "AUTH_REQUIRED")
    if policy is None or principal.get("role") not in policy.roles:
        return denied
    local = principal.get("id") == "user_local_development"
    if local and action.startswith(("profile.", "token.", "proposal.approve", "proposal.reject", "auth.")):
        return Decision(False, "AUTH_REQUIRED")
    if principal.get("agentTokenId") or principal.get("actorType") == "agent":
        scopes = policy.agent_scopes
        if scopes is None or (scopes and not set(scopes).intersection(principal.get("scopes", ()))):
            return denied
        allowed = principal.get("allowedCollectionIds")
        if allowed and (action == "collection.create" or (resource is not None and resource.get("collectionId") not in allowed)):
            return denied
        if resource and action == "run.cancel" and resource.get("kind") != "run":
            return denied
        if resource and action == "collection.edit" and "keys" in resource and resource["keys"] != {"revision", "fieldDraft"}:
            return denied
    if action == "proposal.approve" and resource and resource["action"] != "publish_rule" and principal["role"] not in ADMIN:
        return denied
    if policy.step_up and not local:
        try:
            age = datetime.now(UTC) - datetime.fromisoformat(principal.get("reauthenticatedAt"))
            if timedelta(0) <= age <= timedelta(minutes=15):
                return Decision(True)
        except (TypeError, ValueError):
            pass
        return Decision(False, "STEP_UP_REQUIRED")
    return Decision(True)


def sink_action(kind, *, edit=False, event=""):
    if kind == "webhook" and not event.startswith("run:"):
        return "webhook.manage"
    return "sink.manage" if edit else "sink.operate"


def history_owner(row):
    return ((row or {}).get("collectionAttribution") or {}).get("collectionId")


def visible_source(store, source, allowed_ids):
    """A reassigned collector can still point at the last run of its former owner."""
    if allowed_ids and source.get("hasReassignmentHistory") and source.get("latestRunId"):
        if history_owner(store.get_run(source["latestRunId"])) not in allowed_ids:
            return {**source, "latestRunId": None, "previewItems": []}
    return source


ROUTES = {
    # Browser session endpoints perform their own authentication. Agents are excluded.
    "GET /auth/state": "auth.session",
    "POST /auth/setup": "auth.session",
    "POST /auth/login": "auth.session",
    "POST /auth/logout": "auth.session",
    "GET /collection-templates": "console.read",
    "GET /collections/{collection_id}/field-suggestions": "console.read",
    "GET /collections/{collection_id}/versions": "console.read",
    "GET /collections/{collection_id}/versions/{version_id}": "console.read",
    "GET /collectors/{collector_id}/collection-migration": "console.read",
    "GET /collectors/{collector_id}/evidence-bundle": "console.read",
    "GET /collectors/{collector_id}/lifecycle": "console.read",
    "GET /collectors/{collector_id}/reassignment": "console.read",
    "GET /overview/summary": "console.read",
    "GET /overview": "console.read",
    "GET /recovery-batches/{batch_id}": "console.read",
    "GET /runs/{run_id}/recovery": "console.read",
    "GET /runtime": "console.read",
    "GET /settings/model": "console.read",
    "GET /settings/models": "console.read",
    "GET /settings/platform": "console.read",
    "GET /settings/network": "network.read",
    "PUT /settings/network": "network.manage",
    "GET /sites": "network.read",
    "GET /failure-clusters": "network.read",
    "POST /sites/{host}/pause-schedules": "collector.manage",
    "POST /sites/{host}/resume-schedules": "collector.manage",
    "POST /sites/{host}/schedule-policy": "collector.manage",
    "POST /sites/{host}/network-policy": "collector.manage",
    "GET /proxy-pools": "network.read",
    "POST /proxy-pools": "network.manage",
    "PATCH /proxy-pools/{pool_id}": "network.manage",
    "DELETE /proxy-pools/{pool_id}": "network.manage",
    "POST /proxy-pools/{pool_id}/endpoints": "network.manage",
    "PATCH /proxy-endpoints/{endpoint_id}": "network.manage",
    "DELETE /proxy-endpoints/{endpoint_id}": "network.manage",
    "POST /proxy-endpoints/{endpoint_id}/test": "network.manage",
    "GET /data-freshness": "run.read",
    "GET /operational-diagnostics": "run.read",
    "GET /ops-alerts": "ops_alert.read",
    "POST /ops-alerts": "ops_alert.manage",
    "PATCH /ops-alerts/{channel_id}": "ops_alert.manage",
    "DELETE /ops-alerts/{channel_id}": "ops_alert.manage",
    "POST /ops-alerts/{channel_id}/test": "ops_alert.manage",
    "POST /access-profiles/{profile_id}/verify": "profile.manage",
    "GET /access-profiles": "profile.read",
    "GET /access-profiles/{profile_id}": "profile.read",
    "POST /access-profiles": "profile.manage",
    "PUT /access-profiles": "profile.manage",
    "PUT /access-profiles/{profile_id}": "profile.manage",
    "POST /access-profiles/{profile_id}/rotate-secret": "profile.manage",
    "POST /access-profiles/{profile_id}/disable": "profile.manage",
    "GET /agent-identity": "identity.read",
    "GET /agent-tokens": "token.read",
    "POST /agent-tokens": "token.manage",
    "POST /agent-tokens/{token_id}/revoke": "token.revoke",
    "POST /agent-tokens/{token_id}/rotate": "token.manage",
    "GET /ai-runs": "run.read",
    "GET /ai-runs/{ai_run_id}": "run.read",
    "POST /analytics/query": "analytics.query",
    "POST /analytics/rebuild": "analytics.manage",
    "GET /analytics/status": "analytics.manage",
    "POST /auth/reauthenticate": "auth.reauthenticate",
    "GET /collections": "collection.read",
    "POST /collections": "collection.create",
    "GET /collections/{collection_id}": "collection.detail",
    "PATCH /collections/{collection_id}": "collection.edit",
    "DELETE /collections/{collection_id}": "collection.manage",
    "POST /collections/{collection_id}/apply-template": "collection.manage",
    "POST /collections/{collection_id}/field-suggestions": "collection.manage",
    "POST /collections/{collection_id}/field-suggestions/{suggestion_id}/apply": "collection.manage",
    "POST /collections/{collection_id}/publish-version": "collection.publish",
    "GET /collections/{collection_id}/schema": "collection.read",
    "GET /collections/{collection_id}/summary": "collection.read",
    "GET /collectors": "collector.read",
    "POST /collectors": "collector.create",
    "POST /intake-batches": "collector.manage",
    "GET /intake-batches": "collector.manage",
    "GET /intake-batches/{batch_id}": "collector.manage",
    "POST /intake-batches/{batch_id}/retry-failed": "collector.manage",
    "POST /collectors/batch": "collector.manage",
    "GET /collectors/{collector_id}": "collector.read",
    "PATCH /collectors/{collector_id}": "collector.manage",
    "PATCH /collectors/{collector_id}/candidate-rule": "collector.manage",
    "POST /collectors/{collector_id}/collection-migration": "collection.publish",
    "POST /collectors/{collector_id}/collection-migration/cancel": "collection.publish",
    "POST /collectors/{collector_id}/collection-policy": "collector.manage",
    "GET /collectors/{collector_id}/deliveries": "delivery.read",
    "POST /collectors/{collector_id}/explorations": "ai.explore",
    "POST /collectors/{collector_id}/lifecycle": "collector.manage",
    "POST /collectors/{collector_id}/publish": "rule.publish",
    "POST /collectors/{collector_id}/reassignment": "collector.manage",
    "POST /collectors/{collector_id}/repairs": "ai.explore",
    "POST /collectors/{collector_id}/reprocess-rejected": "run.trigger",
    "POST /items/{item_id}/retry": "run.trigger",
    "POST /collectors/{collector_id}/runs": "run.trigger",
    "PUT /collectors/{collector_id}/schedule": "collector.manage",
    "GET /delivery-targets": "delivery_target.read",
    "POST /delivery-targets": "delivery_target.manage",
    "PATCH /delivery-targets/{target_id}": "delivery_target.manage",
    "DELETE /delivery-targets/{target_id}": "delivery_target.manage",
    "POST /delivery-targets/{target_id}/test": "delivery_target.manage",
    "GET /collectors/{collector_id}/sinks": "delivery.read",
    "POST /collectors/{collector_id}/sinks": "webhook.manage",
    "PUT /collectors/{collector_id}/sinks/{sink_id}": "webhook.manage",
    "DELETE /collectors/{collector_id}/sinks/{sink_id}": "webhook.manage",
    "POST /collectors/{collector_id}/sinks/{sink_id}/test": "webhook.manage",
    "GET /deliveries/{delivery_id}": "delivery.read",
    "POST /deliveries/{delivery_id}/redeliver": "webhook.manage",
    "GET /items": "item.read",
    "GET /items/export": "data.export",
    "GET /items/{item_id}": "item.read",
    "GET /operations/{operation_id}": "run.read",
    "POST /operations/{operation_id}/cancel": "run.cancel",
    "POST /proposals": "proposal.create",
    "GET /proposals": "proposal.read",
    "GET /proposals/{proposal_id}": "proposal.read",
    "POST /proposals/{proposal_id}/approve": "proposal.approve",
    "POST /proposals/{proposal_id}/reject": "proposal.reject",
    "POST /recovery-batches/{batch_id}/cancel": "run.recover",
    "GET /runs": "run.read",
    "GET /runs/{run_id}": "run.read",
    "GET /runs/{run_id}/evidence": "run.read",
    "POST /runs/{run_id}/recovery": "run.recover",
    "PUT /settings/model": "settings.manage",
    "PUT /settings/models": "settings.manage",
    "PUT /settings/platform": "settings.manage",
    "GET /users": "user.read",
    "POST /users": "user.manage",
    "PATCH /users/{user_id}": "user.manage",
}
