import copy
import re
from typing import Any

from jsonschema import ValidationError as SchemaError

from extrio import access_profiles as profiles
from extrio import proposals
from extrio.collector_lifecycle import (
    require_active,
    source_execution_digest,
)
from extrio.integrity import (
    IntegrityError,
    build_rule_attestation,
    digest_value,
    immutable_rule_version,
)
from extrio.routes import dependencies as deps
from extrio.run_dispatch import RunDispatcher
from extrio.store import utc_now


def persist_published_rule(
    collector: dict[str, Any],
    *,
    rule_version_id: str,
    review_decisions: dict[str, str],
    request_id: str,
    actor_id: str,
    action: str = "rule.published",
    command_store=None,
    audit_details=None,
) -> dict[str, Any]:
    publishing_store = command_store or deps.services.store
    try:
        deps.services.contracts.validate_gather_spec(collector["candidate"]["gatherSpec"])
    except SchemaError:
        raise IntegrityError("candidate violates GatherSpec constraints") from None
    context = collector["candidate"]["gatherSpec"]["sourceContext"]
    if ref := context.get("accessProfileRef"):
        if collector.get("accessProfileRef", ref) != ref:
            raise IntegrityError("candidate access profile does not match collector")
        with publishing_store.connect() as conn:
            for entry in context["entrypoints"]:
                profiles.resolve(publishing_store, conn, ref, entry)
    elif collector.get("accessProfileRef"):
        raise IntegrityError("candidate missing bound access profile")
    deps.services.rule_signer.validate_registered_identity(publishing_store)
    rule_version = immutable_rule_version(
        collector_id=collector["id"],
        spec=collector["candidate"]["gatherSpec"],
        rule_version_id=rule_version_id,
        tenant_id=deps.services.settings.tenant_id,
    )
    signing_key = publishing_store.ensure_signing_key(
        deps.services.rule_signer.trust_record(tenant_id=deps.services.settings.tenant_id, revision=1)
    )
    if signing_key["status"] != "trusted":
        raise IntegrityError("configured signing key is not trusted for publishing")
    attestation = build_rule_attestation(
        spec=rule_version["gatherSpec"],
        rule_version_id=rule_version_id,
        review_decisions=review_decisions,
        signer=deps.services.rule_signer,
        contracts=deps.services.contracts,
        tenant_id=deps.services.settings.tenant_id,
        reviewer_subject_id=actor_id,
    )
    rule_version["ruleDigest"] = attestation["ruleDigest"]
    candidate = copy.deepcopy(collector["candidate"])
    candidate["gatherSpec"] = rule_version["gatherSpec"]
    candidate["digest"] = digest_value(rule_version["gatherSpec"])
    return publishing_store.publish_rule_bundle(
        collector_id=collector["id"],
        expected_source_digest=source_execution_digest(collector),
        rule_version=rule_version,
        attestation=attestation,
        collector_changes={
            "status": "published",
            "activeRuleVersion": rule_version_id,
            "reviewDecisions": review_decisions,
            "candidate": candidate,
            "updatedAt": utc_now(),
        },
        audit={
            "actorId": actor_id,
            "action": action,
            "requestId": request_id,
            "details": {**(audit_details or {}), "attestationId": attestation["attestationId"], "keyId": attestation["keyId"]},
        },
    )


def verified_run_integrity(collector, connection=None):
    return RunDispatcher(deps.services.store, deps.services.contracts, deps.services.settings.tenant_id).verified_run_integrity(
        collector, connection
    )


def next_rule_version_id(collector_id: str, version: int) -> str:
    token = collector_id.removeprefix("collector_")
    suffix = f"_v{version}"
    return f"rule_{token[: 128 - len('rule_') - len(suffix)]}{suffix}"


def publish_reviewed(command_store, collector, decisions, audit):
    require_active(collector)
    fields = (collector.get("candidate") or {}).get("fields", [])
    if not isinstance(decisions, dict) or set(decisions) != {field["key"] for field in fields}:
        raise proposals.Error("REVIEW_DECISION_INVALID")
    invalid = []
    for field in fields:
        decision = decisions.get(field["key"])
        valid = isinstance(decision, str) and decision in proposals.ALLOWED_REVIEW_DECISIONS
        valid = valid and (not field["required"] or decision == "approved")
        valid = valid and (not field["warning"] or decision in {"risk_accepted", "excluded"})
        if not valid:
            invalid.append(field["key"])
    if collector["status"] != "ready_review" or not fields or invalid:
        raise proposals.Error("REVIEW_DECISION_INVALID")
    versions = command_store.list_rule_versions_for_collector(collector["id"])
    current = max((int(match.group(1)) for version in versions if (match := re.search(r"_v(\d+)$", version["id"]))), default=0)
    return persist_published_rule(
        collector,
        rule_version_id=next_rule_version_id(collector["id"], current + 1),
        review_decisions=decisions,
        request_id=audit["requestId"],
        actor_id=audit["actorId"],
        command_store=command_store,
        audit_details=audit.get("details"),
    )
