"""Publish the bundled advisory fixture as a runnable, versioned local source."""

from extrio import demo
from extrio.collection_fields import project_source_contract
from extrio.collector_lifecycle import definition_command
from extrio.harvest import build_candidate
from extrio.integrity import calculate_rule_digest, digest_value
from extrio.routes.publishing import publish_reviewed
from extrio.store import DEFAULT_COLLECTION_POLICY

COLLECTION = "collection_quickstart_advisories"
NAME = "软件发布日志与安全通告"
INTENT = "采集软件发布日志与安全通告的标题、发布方、发布日期、CVSS 评分、详情链接和正文。"


def seed_advisories(api):
    url = f"http://127.0.0.1:{api.settings.port}/demo/advisories"
    audit = {"actorId": "system_quickstart", "requestId": "quickstart_demo", "tenantId": api.settings.tenant_id}
    with api.store.command() as db:
        if db.source_exists(url):
            return
        # Retain the collection, history and immutable signatures on port changes.
        source = next(
            (
                s
                for s in db.list_collectors()
                if s["collectionId"] == COLLECTION and s["sourceHost"] == "127.0.0.1" and s["sourceUrl"].endswith("/demo/advisories")
            ),
            None,
        )
        if source:
            if source["lifecycle"] != "active" or source.get("accessProfileRef"):
                return
            body = {"managementRevision": source["managementRevision"], "sourceUrl": url, "intent": source["intent"]}
            definition_command(
                db,
                source["id"],
                body,
                f"quickstart-port-{source['managementRevision']}",
                audit,
                {"sourceUrl": url, "sourceHost": "127.0.0.1", "intent": source["intent"]},
            )
            source = db.get_collector(source["id"])
        else:
            source = db.create_collector(
                NAME + "演示源",
                INTENT,
                url,
                "127.0.0.1",
                collection_id=COLLECTION,
                collection_name=NAME,
                collection_version="advisories",
                initial_policy={**DEFAULT_COLLECTION_POLICY, "initialWindowDays": 3650},
            )

        code = demo.NOTICES[0][0]
        candidate = build_candidate(source, api.contracts, demo.advisory_list(), [(f"{url}/{code}", demo.advisory_detail(code))])
        source.update(candidate=candidate, status="ready_review")
        spec = candidate["gatherSpec"]
        spec["templateRef"]["templateId"] = "template_release_advisory"
        spec["compiler"]["overrideRefs"] = []
        for sink in spec["output"]["sinks"]:
            sink["sinkId"] = "sink_advisory_" + sink["type"]
        collection = db.get_collection(COLLECTION)
        frozen = collection.get("activeVersion")
        if not frozen:
            fields = project_source_contract(source, None)["fields"]
            fields.append(
                {
                    "key": "detailUrl",
                    "label": "详情链接",
                    "type": "url",
                    "required": True,
                    "identity": True,
                    "fingerprint": False,
                    "description": "",
                }
            )
            collection = db.change_collection(COLLECTION, collection["revision"], {"fieldDraft": {"fields": fields}})
            frozen = db.publish_collection_version(COLLECTION, collection["revision"], audit["actorId"])
        source["collectionVersion"] = frozen["id"]
        spec["collectionVersionRef"].update(collectionVersionId=frozen["id"], version=str(frozen["versionNumber"]))
        for key in ("normalizedItemSchema", "identityFields", "fingerprintFields", "outputContractDigest"):
            spec["contract"][key] = frozen[key]
        spec["integrity"]["ruleDigest"] = calculate_rule_digest(spec)
        candidate["digest"] = digest_value(spec)
        db.save_collector(source, db.conn)
        decisions = {f["key"]: "risk_accepted" if f["warning"] else "approved" for f in candidate["fields"]}
        publish_reviewed(db, source, decisions, audit)
