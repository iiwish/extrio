"""Small mutation summaries, safe for agent and human clients."""

HINTS = {
    "trigger_run": "Request cancellation before completion. Committed observations remain.",
    "trigger_explore": "Discard the candidate before publishing.",
    "trigger_repair": "Discard the candidate before publishing.",
    "create_collector": "Archive the source after checking dependencies.",
    "create_collection": "Archive the collection after checking dependencies.",
    "update_collection_draft": "Restore the prior draft with the latest revision.",
    "toggle_schedule": "Submit a schedule proposal with the previous enabled value.",
    "create_proposal": "Ask a reviewer to reject this pending proposal.",
}


def summary(value):
    return {
        k: value[k]
        for k in (
            "id",
            "name",
            "revision",
            "managementRevision",
            "status",
            "cancelRequested",
            "activeRuleVersion",
            "collectionId",
            "intent",
            "deleted",
            "redeliveryCount",
            "schedule",
            "fieldDraft",
        )
        if k in value
    }


def receipt(action, kind, key, before, after, event):
    target = {"type": kind, "id": key}
    impacted = [target]
    for field, resource in (("collectionId", "collection"), ("activeRuleVersion", "rule_version"), ("operationId", "operation")):
        if after.get(field):
            impacted.append({"type": resource, "id": after[field]})
    return {
        "operation": action,
        "action": action,
        "target": target,
        "beforeSummary": summary(before or {}),
        "afterSummary": summary(after),
        "impactedResources": impacted,
        "reversible": action in HINTS,
        "undoHint": HINTS.get(action, "No automatic undo. Review the audit event before taking corrective action."),
        "auditEventId": event["id"],
    }
