"""Tests for the Extrio MCP server (no live LLM or browser required).

The tool functions are exercised through the in-memory MCP client session
(``create_connected_server_and_client_session``) against a temporary store,
plus a direct ASGI test for the bearer-token middleware. The tests follow the
repository convention of swapping ``extrio.app.store`` for a temporary store.
"""

from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

import extrio.mcp_server as mcp_server
from extrio import app as control_plane
from extrio.agent_tokens import SCOPES, TokenRequest, issue
from extrio.harvest import build_candidate
from extrio.mcp_server import BearerTokenMiddleware
from extrio.store import Store

REVIEW_DECISIONS = {"title": "approved", "buyer": "approved", "publishedAt": "approved", "budget": "risk_accepted"}

# asyncio_mode=auto covers these, but the explicit marker also survives a
# strict-mode config flap (observed when the shared suite config changes).
pytestmark = pytest.mark.asyncio


@pytest.fixture
def store(tmp_path: Path, monkeypatch):
    original = control_plane.store
    store = Store(tmp_path / "mcp.db")
    store.initialize()
    admin = store.create_first_auth_user(username="admin", display_name="Admin", password_hash="fixture")
    audit = {"actorId": admin["id"], "tenantId": "default", "requestId": "test_mcp"}
    token = issue(store, TokenRequest(name="MCP", role="engineer", scopes=sorted(SCOPES)), audit)
    monkeypatch.setenv("EXTRIO_API_TOKEN", token["token"])
    monkeypatch.setattr(control_plane.settings, "auth_enabled", True)
    control_plane.store = store
    try:
        yield store
    finally:
        control_plane.store = original


def seed_item(run_id: str, collector_id: str, *, observed_at: str, entity_key: str, decision: str = "accepted") -> dict[str, Any]:
    accepted = decision == "accepted"
    return {
        "id": f"item_{run_id}_{entity_key}",
        "collectorId": collector_id,
        "collectorName": "Tender Source",
        "sourceHost": "example.com",
        "listTitle": "Notice",
        "title": "Notice",
        "buyer": "Buyer",
        "region": "北京",
        "publishedAt": "2026-08-30",
        "budget": "100",
        "content": "Body",
        "sourceUrl": f"https://example.com/detail/{entity_key}",
        "decision": decision,
        "changeType": "new" if accepted else None,
        "rejectionReason": None if accepted else "必填字段 title 未通过非空质量门",
        "entityKey": entity_key,
        "revision": 1 if accepted else None,
        "observedAt": observed_at,
        "changeSummary": [],
        "observationHistory": (
            [{"id": f"obs_{entity_key}", "runId": run_id, "observedAt": observed_at, "outcome": "accepted"}] if accepted else []
        ),
        "lineage": {
            "sourceRevision": "source_revision_1",
            "collectionVersion": "tender_notice_v4",
            "ruleVersion": "rule_v1",
            "runId": run_id,
            "observationId": f"obs_{entity_key}" if accepted else None,
            "artifactId": f"artifact_{run_id}_{entity_key}",
        },
        "extractedData": {"title": "Notice", "buyer": "Buyer"},
    }


def seed_published_collector(store: Store) -> dict[str, Any]:
    """Create a collector and publish its rule through the real API path."""

    collector = store.create_collector("Tender Source", "Collect tender notices", "https://example.com/list", "example.com")
    list_html = '<ul class="notice-list"><li><a class="notice-title" href="/detail/1">A</a></li></ul>'
    detail_html = (
        '<h1 class="notice-title">A</h1><div class="meta"><span data-field="buyer">B</span>'
        '<time datetime="2026-08-31T00:00:00Z"></time></div>'
    )
    collector.update(
        status="ready_review",
        candidate=build_candidate(collector, control_plane.contracts, list_html, [("https://example.com/detail/1", detail_html)]),
    )
    store.save_collector(collector)
    published = control_plane.persist_published_rule(
        collector,
        rule_version_id=control_plane.next_rule_version_id(collector["id"], 1),
        review_decisions=REVIEW_DECISIONS,
        request_id="req_mcp_test",
        actor_id="tester",
    )
    return published


def seed_run_with_items(store: Store, collector: dict[str, Any], run_id: str = "run_seed_0001") -> str:
    items = [
        seed_item(run_id, collector["id"], observed_at="2026-08-31 09:00", entity_key="entity_b"),
        seed_item(run_id, collector["id"], observed_at="2026-08-31 08:00", entity_key="entity_a"),
        seed_item(run_id, collector["id"], observed_at="2026-08-31 07:00", entity_key="entity_r", decision="rejected"),
    ]
    store.save_run(
        {
            "id": run_id,
            "collectorId": collector["id"],
            "collectorName": collector["name"],
            "status": "succeeded",
            "acceptedCount": 2,
            "rejectedCount": 1,
            "paginationStopReason": "no_next_page",
            "integrityStatus": "verified",
            "ruleVersion": collector.get("activeRuleVersion") or "candidate",
            "items": items,
        }
    )
    store.save_items(run_id, items)
    collector.update(latestRunId=run_id)
    store.save_collector(collector)
    return run_id


async def call_tool(session, name: str, arguments: dict[str, Any] | None = None):
    return await session.call_tool(name, arguments or {})


async def test_mcp_surfaces_lifecycle_and_frozen_history_attribution(store):
    from extrio.collector_lifecycle import lifecycle_command, lifecycle_plan

    source = seed_published_collector(store)
    seed_run_with_items(store, source)
    original_collection = source["collectionId"]
    plan = lifecycle_plan(store, source["id"])
    lifecycle_command(store, source["id"], {"action": "archive", "planDigest": plan["planDigest"]}, "archive-mcp",
                      {"tenantId": "default", "actorId": "tester", "requestId": "mcp-lifecycle"})
    async with create_connected_server_and_client_session(server()) as session:
        summary = result_payload(await call_tool(session, "list_collectors"))["collectors"][0]
        assert summary["lifecycle"] == "archived"
        assert summary["lastRun"]["collectionAttribution"]["collectionId"] == original_collection
        detail = result_payload(await call_tool(session, "get_collector", {"collector_id": source["id"]}))
        assert detail["lifecycle"] == "archived"
        assert detail["recentRuns"][0]["collectionAttribution"]["collectionId"] == original_collection
        item = result_payload(await call_tool(session, "query_items", {"collector_id": source["id"]}))["items"][0]
        assert item["collectionAttribution"]["collectionId"] == original_collection
        assert "COLLECTOR_ARCHIVED" in error_text(await call_tool(session, "trigger_run", {"collector_id": source["id"]}))


def server(**kwargs):
    return mcp_server.build_server(transport=httpx.ASGITransport(app=control_plane.app), **kwargs)


def agent(store, scopes, collections=None):
    audit = {"actorId": store.list_users()[0]["id"], "tenantId": "default", "requestId": "test_mcp"}
    return issue(store, TokenRequest(name="MCP", role="engineer", scopes=scopes, allowedCollectionIds=collections), audit)


def result_payload(result) -> dict[str, Any]:
    assert not result.isError, result.content
    return result.structuredContent


def error_text(result) -> str:
    assert result.isError, result.content
    return str(result.content[0].text)


async def test_governed_tool_catalog(store: Store) -> None:
    async with create_connected_server_and_client_session(server()) as session:
        tools = await session.list_tools()
        assert len(tools.tools) == 31
        assert {tool.name for tool in tools.tools} == {
            "whoami", "get_collection", "list_runs", "get_ai_run", "get_operation", "get_delivery",
            "list_collectors", "get_data_freshness", "get_operational_diagnostics",
            "get_collector",
            "query_items",
            "get_item",
            "trigger_run", "reprocess_rejected",
            "create_collection",
            "get_run", "list_collections", "get_collection_schema", "dataset_summary", "get_run_evidence",
            "list_ai_runs", "list_deliveries", "query_analytics_sql", "create_collector", "update_collection_draft",
            "trigger_explore", "trigger_repair", "cancel_run", "create_proposal", "list_proposals", "get_proposal",
        }
        by_name = {tool.name: tool for tool in tools.tools}
        assert "human review" in by_name["create_collection"].description
        assert "no LLM" in by_name["trigger_run"].description
        limit = by_name["list_runs"].inputSchema["properties"]["limit"]
        assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 200, 20)


async def test_whoami_only_returns_agent_metadata(store, monkeypatch):
    from extrio import agent_tokens

    token = agent(store, ["data:read"], ["collection_one"])
    authenticate = agent_tokens.authenticate

    def with_private_fields(store, bearer):
        principal = authenticate(store, bearer)
        if principal:
            principal.update(token=bearer, password="private-password", internalKey="internal-key")
        return principal

    monkeypatch.setattr(agent_tokens, "authenticate", with_private_fields)
    async with create_connected_server_and_client_session(server(token=token["token"])) as session:
        result = await call_tool(session, "whoami")
        assert result_payload(result) == {
            "id": token["id"], "agentTokenId": token["id"], "actorType": "agent", "ownerType": "user",
            "role": "engineer", "scopes": ["data:read"], "allowedCollectionIds": ["collection_one"],
        }
        for private in (token["tokenPrefix"], "private-password", "internal-key"):
            assert private not in str(result)
    async with create_connected_server_and_client_session(server(token="ext_invalid")) as session:
        assert "401" in error_text(await call_tool(session, "whoami"))


async def test_scoped_collection_revision_draft_and_source_creation(store):
    from extrio.collection_fields import DEFAULT_COLLECTION_FIELDS

    collection = store.create_collection("Notices", "Collect notices")
    cid = collection["id"]
    draft = store.change_collection(cid, collection["revision"], {"fieldDraft": {"fields": DEFAULT_COLLECTION_FIELDS}})
    version = store.publish_collection_version(cid, draft["revision"], "reviewer")
    token = agent(store, ["read:all", "collections:write", "collectors:write"], [cid])
    async with create_connected_server_and_client_session(server(token=token["token"])) as session:
        args = {"collection_id": cid}
        before = result_payload(await call_tool(session, "get_collection", args))
        assert before["activeVersionId"] == version["id"]
        assert before["activeVersion"]["fields"] == version["fields"]
        fields = before["fieldDraft"]["fields"]
        fields[0]["label"] = "Draft title"
        edit = {**args, "revision": before["revision"], "field_draft": {"fields": fields}}
        updated = result_payload(await call_tool(session, "update_collection_draft", edit))
        assert updated["revision"] == before["revision"] + 1
        assert "COLLECTION_CONFLICT" in error_text(await call_tool(session, "update_collection_draft", edit))
        source = {"name": "New site", "intent": "Collect notices", "source_url": "https://news.example.com/list"}
        assert "403" in error_text(await call_tool(session, "create_collector", source))
        created = result_payload(await call_tool(session, "create_collector", {**source, **args}))
        assert created["collectionId"] == cid
        after = result_payload(await call_tool(session, "get_collection", args))
        assert after["fieldDraft"] == edit["field_draft"]
        assert after["activeVersion"] == before["activeVersion"]
        assert [row["id"] for row in after["sources"]] == [created["id"]]
        assert len(store.list_collections()) == 1


async def test_list_runs_filters_and_pages_scoped_history(store):
    source = seed_published_collector(store)
    other = store.create_collector("Other", "Other", "https://outside.test", "outside.test", collection_id="outside")
    for rid, sid, status in (("a", source["id"], "succeeded"), ("b", source["id"], "succeeded"),
                             ("c", source["id"], "failed"), ("hidden", other["id"], "succeeded")):
        store.save_run({"id": rid, "collectorId": sid, "status": status, "items": [{"raw": "private"}]})
    token = agent(store, ["read:all"], [source["collectionId"]])
    async with create_connected_server_and_client_session(server(token=token["token"])) as session:
        all_runs = result_payload(await call_tool(session, "list_runs"))
        assert all_runs["total"] == 3 and all_runs["untrustedContentNotice"]
        assert all_runs["counts"] == {"all": 3, "attention": 1, "succeeded": 2}
        assert "private" not in str(all_runs)
        args = {"collector_id": source["id"], "status": "succeeded", "limit": 1}
        first = result_payload(await call_tool(session, "list_runs", args))
        second = result_payload(await call_tool(session, "list_runs", {**args, "cursor": first["page"]["nextCursor"]}))
        assert {page["items"][0]["id"] for page in (first, second)} == {"a", "b"}
        assert second["page"]["nextCursor"] is None
        failed = result_payload(await call_tool(session, "list_runs", {"status": "attention", "limit": 200}))
        assert [row["id"] for row in failed["items"]] == ["c"]
        assert result_payload(await call_tool(session, "list_runs", {"collector_id": other["id"]}))["total"] == 0
        for invalid in ({"limit": 0}, {"limit": 201}, {"cursor": "0"}, {"cursor": "2&status=all"}, {"status": "bogus"}):
            assert (await call_tool(session, "list_runs", invalid)).isError


async def test_scoped_ai_operation_delivery_and_replay_proposal(store, tmp_path):
    from test_delivery import make_delivery_chain

    _, _, source, _, delivery = make_delivery_chain(tmp_path, store_override=store)
    owner = source["collectionId"]
    scoped = agent(store, ["read:all", "ai:explore", "proposals:create"], [owner])
    async with create_connected_server_and_client_session(server(token=scoped["token"])) as session:
        op = result_payload(await call_tool(session, "trigger_explore", {"collector_id": source["id"]}))
        operation = result_payload(await call_tool(session, "get_operation", {"operation_id": op["id"]}))
        assert operation["status"] == "queued" and operation["progress"] == 0 and operation["pollAfterMs"] > 0
        ai = result_payload(await call_tool(session, "get_ai_run", {"ai_run_id": operation["aiRunId"]}))
        assert ai["operationId"] == op["id"] and ai["candidateFields"] is None
        detail = result_payload(await call_tool(session, "get_delivery", {"delivery_id": delivery["id"]}))
        assert detail["redeliveryCount"] == 0 and detail["attempts"] == []
        assert "s3cret" not in str(detail) and "secretEncrypted" not in detail
        proposal = result_payload(await call_tool(session, "create_proposal", {
            "target_type": "delivery", "target_id": detail["id"], "action": "replay_delivery",
            "expected_revision": detail["redeliveryCount"], "rationale": "Review replay", "payload": {}, "impact_summary": {},
        }))
        assert proposal["status"] == "pending" and store.get_delivery(delivery["id"])["redeliveryCount"] == 0

    calls = [
        ("get_collection", {"collection_id": owner}), ("get_operation", {"operation_id": op["id"]}),
        ("get_ai_run", {"ai_run_id": ai["id"]}), ("get_delivery", {"delivery_id": delivery["id"]}),
        ("create_collector", {"collection_id": owner, "name": "Other", "intent": "Collect", "source_url": "https://other.test"}),
    ]
    for token in (agent(store, ["data:read"]), agent(store, ["read:all", "collectors:write"], ["outside"])):
        async with create_connected_server_and_client_session(server(token=token["token"])) as session:
            for name, args in calls:
                assert "403" in error_text(await call_tool(session, name, args)), name
            if "read:all" not in token["scopes"]:
                assert "403" in error_text(await call_tool(session, "list_runs"))
            else:
                assert result_payload(await call_tool(session, "list_runs"))["items"] == []


async def test_ai_candidate_fields_require_visible_matching_source(store):
    source = seed_published_collector(store)
    token = agent(store, ["read:all"], [source["collectionId"]])
    digest = source["candidate"]["digest"]
    store.save_operation({"id": "op", "kind": "explore", "status": "succeeded", "pollAfterMs": 1000}, source["id"])
    store.save_ai_run({"id": "ai", "collectorId": source["id"], "status": "succeeded", "candidateRuleDigest": digest},
                      source["id"], "op")
    async with create_connected_server_and_client_session(server(token=token["token"])) as session:
        async def read_ai():
            return result_payload(await call_tool(session, "get_ai_run", {"ai_run_id": "ai"}))

        run = await read_ai()
        assert run["candidateRuleDigest"] == digest and run["untrustedContentNotice"]
        assert {field["key"] for field in run["candidateFields"]} == set(REVIEW_DECISIONS)
        assert all("sample" not in field and "selector" not in field for field in run["candidateFields"])
        store.save_collector({**source, "candidate": {**source["candidate"], "digest": "changed"}})
        assert (await read_ai())["candidateFields"] is None
        store.save_collector({**source, "collectionId": store.create_collection("Outside", "Hidden")["id"]})
        assert (await read_ai())["candidateFields"] is None


async def test_list_collectors_summaries(store: Store) -> None:
    collector = store.create_collector("Tender Source", "Collect tender notices", "https://example.com/list", "example.com")
    seed_run_with_items(store, collector)

    async with create_connected_server_and_client_session(server()) as session:
        result = await call_tool(session, "list_collectors")
    payload = result_payload(result)
    assert payload["count"] == 1
    summary = payload["collectors"][0]
    assert summary["id"] == collector["id"]
    assert summary["name"] == "Tender Source"
    assert summary["status"] == collector["status"]
    assert summary["sourceHost"] == "example.com"
    assert summary["scheduleEnabled"] is False
    assert summary["lastRun"]["id"] == "run_seed_0001"
    assert summary["lastRun"]["status"] == "succeeded"
    assert summary["lastRun"]["acceptedCount"] == 2
    assert summary["lastRun"]["startedAt"] is not None


async def test_query_items_pagination_and_filters(store: Store) -> None:
    collector = store.create_collector("Tender Source", "Collect tender notices", "https://example.com/list", "example.com")
    seed_run_with_items(store, collector)

    async with create_connected_server_and_client_session(server()) as session:
        page_one = result_payload(await call_tool(session, "query_items", {"collector_id": collector["id"], "limit": 2}))
        assert [item["entityKey"] for item in page_one["items"]] == ["entity_b", "entity_a"]
        assert page_one["items"][0]["extractedData"] == {"title": "Notice", "buyer": "Buyer"}
        assert page_one["nextCursor"] is not None

        page_two = result_payload(
            await call_tool(session, "query_items", {"collector_id": collector["id"], "limit": 2, "cursor": page_one["nextCursor"]})
        )
        assert [item["entityKey"] for item in page_two["items"]] == ["entity_r"]
        assert page_two["nextCursor"] is None

        rejected = result_payload(
            await call_tool(session, "query_items", {"collector_id": collector["id"], "decision": "rejected", "limit": 20})
        )
        assert [item["entityKey"] for item in rejected["items"]] == ["entity_r"]
        assert rejected["count"] == 1

        bad_decision = await call_tool(session, "query_items", {"decision": "approved"})
        assert "VALIDATION_FAILED" in error_text(bad_decision)

        bad_limit = await call_tool(session, "query_items", {"limit": 500})
        assert "VALIDATION_FAILED" in error_text(bad_limit)

        bad_cursor = await call_tool(session, "query_items", {"cursor": "not-a-cursor"})
        assert "INVALID_CURSOR" in error_text(bad_cursor)

        unknown_collector = await call_tool(session, "query_items", {"collector_id": "collector_missing"})
        assert "COLLECTOR_NOT_FOUND" in error_text(unknown_collector)


async def test_get_item_returns_full_record_and_errors_for_unknown(store: Store) -> None:
    collector = store.create_collector("Tender Source", "Collect tender notices", "https://example.com/list", "example.com")
    seed_run_with_items(store, collector)

    async with create_connected_server_and_client_session(server()) as session:
        item = result_payload(await call_tool(session, "get_item", {"item_id": "item_run_seed_0001_entity_b", "include_lineage": True}))
        assert item["id"] == "item_run_seed_0001_entity_b"
        assert item["extractedData"] == {"title": "Notice", "buyer": "Buyer"}
        assert item["lineage"]["runId"] == "run_seed_0001"
        assert item["observationHistory"][0]["outcome"] == "accepted"

        missing = await call_tool(session, "get_item", {"item_id": "item_missing"})
        assert "ITEM_NOT_FOUND" in error_text(missing)


async def test_create_collection_enqueues_governed_exploration(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    # v0.6 allows anonymous HTTP sources by default; pin the deny profile so the
    # HTTPS_REQUIRED rejection path of MCP creation stays covered.
    monkeypatch.setattr(control_plane.settings, "allow_http_public", False)
    async with create_connected_server_and_client_session(server()) as session:
        created = result_payload(
            await call_tool(
                session,
                "create_collection",
                {"name": "Gov Source", "intent": "Collect public tender notices", "entry_url": "https://example.gov.cn/list"},
            )
        )
        assert created["status"] == "exploring"
        assert created["operationId"]
        assert created["aiRunId"]
        assert "human review" in created["message"]
        assert "before any data is collected" in created["message"]

        duplicate = await call_tool(
            session,
            "create_collection",
            {"name": "Gov Source 2", "intent": "Collect", "entry_url": "https://example.gov.cn/list"},
        )
        assert "SOURCE_ALREADY_EXISTS" in error_text(duplicate)

        bad_scheme = await call_tool(
            session, "create_collection", {"name": "Gov", "intent": "Collect", "entry_url": "ftp://example.gov.cn/list"}
        )
        assert "INVALID_URL" in error_text(bad_scheme)

        plain_http = await call_tool(
            session, "create_collection", {"name": "Gov", "intent": "Collect", "entry_url": "http://example.gov.cn/list"}
        )
        assert "HTTPS_REQUIRED" in error_text(plain_http)

    collector = store.get_collector(created["collectorId"])
    assert collector["status"] == "exploring"
    assert collector["activeOperationId"] == created["operationId"]
    assert collector["sourceHost"] == "example.gov.cn"
    ai_runs = store.list_ai_runs(collector["id"])
    assert len(ai_runs) == 1
    assert ai_runs[0]["status"] == "queued"
    assert ai_runs[0]["reviewStatus"] == "not_ready"
    assert ai_runs[0]["initiatedBy"] == ai_runs[0]["agentTokenId"]
    job = store.claim_job(60)
    assert job and job["kind"] == "explore" and job["payload"]["aiRunId"] == created["aiRunId"]


async def test_trigger_run_uses_published_rule_path_and_respects_active_run(store: Store) -> None:
    draft = store.create_collector("Draft Source", "Collect", "https://draft.example.com/list", "draft.example.com")
    async with create_connected_server_and_client_session(server()) as session:
        not_published = await call_tool(session, "trigger_run", {"collector_id": draft["id"]})
        assert "RULE_NOT_PUBLISHED" in error_text(not_published)

        unknown = await call_tool(session, "trigger_run", {"collector_id": "collector_missing"})
        assert "COLLECTOR_NOT_FOUND" in error_text(unknown)

        collector = seed_published_collector(store)
        started = result_payload(await call_tool(session, "trigger_run", {"collector_id": collector["id"]}))
        assert started["runId"] and started["operationId"]
        assert "deterministic" in started["message"]

        active = await call_tool(session, "trigger_run", {"collector_id": collector["id"]})
        assert "RUN_ALREADY_ACTIVE" in error_text(active)

        run_summary = result_payload(await call_tool(session, "get_run", {"run_id": started["runId"]}))
        assert run_summary["status"] == "queued"
        assert run_summary["integrityStatus"] == "verified"
        assert run_summary["ruleVersion"] == collector["activeRuleVersion"]
        assert run_summary["executionMode"] == "initial"

        missing_run = await call_tool(session, "get_run", {"run_id": "run_missing"})
        assert "RUN_NOT_FOUND" in error_text(missing_run)

        detail = result_payload(await call_tool(session, "get_collector", {"collector_id": collector["id"]}))
        assert detail["sourceUrl"] == "https://example.com/list"
        assert detail["activeRule"]["ruleVersion"] == collector["activeRuleVersion"]
        assert {"title", "buyer", "publishedAt", "budget"} <= {field["key"] for field in detail["activeRule"]["fields"]}
        assert detail["recentRuns"][0]["id"] == started["runId"]
        assert detail["sinks"] == []

        missing_collector = await call_tool(session, "get_collector", {"collector_id": "collector_missing"})
        assert "COLLECTOR_NOT_FOUND" in error_text(missing_collector)

    run = store.get_run(started["runId"])
    operation = store.get_operation(started["operationId"])
    assert operation["agentTokenId"] == run["agentTokenId"] == run["initiatedBy"]
    assert operation["actorType"] == "agent"
    assert store.list_audit_events()[0]["agentTokenId"] == run["agentTokenId"]
    assert run["ruleAttestationId"]
    attestation = store.latest_rule_attestation(collector["activeRuleVersion"])
    assert attestation and run["ruleAttestationId"] == attestation["attestationId"]
    job = store.claim_job(60)
    assert job and job["payload"]["integrity"]["attestationId"] == attestation["attestationId"]
    assert job["payload"]["runId"] == started["runId"]


async def test_list_collectors_reports_active_rule_version(store: Store) -> None:
    seed_published_collector(store)
    async with create_connected_server_and_client_session(server()) as session:
        payload = result_payload(await call_tool(session, "list_collectors"))
    assert payload["count"] == 1
    summary = payload["collectors"][0]
    assert summary["activeRuleVersion"] and summary["activeRuleVersion"].endswith("_v1")
    assert summary["lastRun"] is None


class RecordingApp:
    def __init__(self) -> None:
        self.scopes: list[dict[str, Any]] = []

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        self.scopes.append(scope)


async def _drive_asgi(app: BearerTokenMiddleware, scope: dict[str, Any]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive, send)
    return messages


async def test_bearer_token_middleware_rejects_missing_or_wrong_token(store: Store) -> None:
    inner = RecordingApp()
    import os
    middleware = BearerTokenMiddleware(inner, transport=httpx.ASGITransport(app=control_plane.app))
    base_headers = [(b"host", b"127.0.0.1:8818")]

    messages = await _drive_asgi(middleware, {"type": "http", "method": "POST", "path": "/mcp", "headers": base_headers})
    assert inner.scopes == []
    assert messages[0]["status"] == 401
    assert (b"www-authenticate", b'Bearer realm="extrio-mcp"') in messages[0]["headers"]
    assert b"missing or invalid bearer token" in messages[1]["body"]

    wrong = await _drive_asgi(
        middleware, {"type": "http", "method": "POST", "path": "/mcp", "headers": [*base_headers, (b"authorization", b"Bearer ext_wrong")]}
    )
    assert wrong[0]["status"] == 401
    assert inner.scopes == []

    allowed = await _drive_asgi(
        middleware,
        {"type": "http", "method": "POST", "path": "/mcp",
         "headers": [*base_headers, (b"authorization", b"Bearer " + os.environ["EXTRIO_API_TOKEN"].encode())]},
    )
    assert allowed == []
    assert len(inner.scopes) == 1

    await middleware({"type": "lifespan", "asgi.receive": None, "asgi.send": None}, None, None)
    assert len(inner.scopes) == 2


async def test_new_observation_tools_and_scoped_caller(store):
    collector = seed_published_collector(store)
    run = seed_run_with_items(store, collector)
    collection = {"collection_id": collector["collectionId"]}
    source = {"collector_id": collector["id"]}
    async with create_connected_server_and_client_session(server()) as session:
        assert result_payload(await call_tool(session, "list_collections"))["items"]
        assert result_payload(await call_tool(session, "get_collection_schema", collection))["fields"]
        summary = result_payload(await call_tool(session, "dataset_summary", collection))
        assert summary["observationCount"] == 3
        assert summary["latestAcceptedEntityCount"] == 2
        assert summary["pendingQualityCount"] == 1
        assert summary["latestRun"]["id"] == run
        assert result_payload(await call_tool(session, "get_run_evidence", {"run_id": run}))["untrustedContentNotice"]
        assert "items" in result_payload(await call_tool(session, "list_ai_runs", source))
        assert "items" in result_payload(await call_tool(session, "list_deliveries", source))
        page = result_payload(await call_tool(session, "query_items", {"fields": ["buyer"], "view": "latest_accepted_entities"}))
        assert page["items"][0]["extractedData"] == {"buyer": "Buyer"}
        assert "lineage" not in page["items"][0] and page["untrustedContentNotice"]
    async with create_connected_server_and_client_session(server(token="ext_invalid")) as session:
        assert "401" in error_text(await call_tool(session, "list_collections"))


async def test_streamable_http_isolates_callers_and_checks_role_and_scope(store):
    import os

    admin = store.list_users()[0]
    audit = {"actorId": admin["id"], "tenantId": "default", "requestId": "test_mcp"}
    read = issue(store, TokenRequest(name="read", role="engineer", scopes=["data:read"]), audit)
    viewer = issue(store, TokenRequest(name="viewer", role="viewer", scopes=["runs:trigger"]), audit)
    mcp = server().streamable_http_app()
    middleware = BearerTokenMiddleware(mcp, transport=httpx.ASGITransport(app=control_plane.app))
    async with mcp.router.lifespan_context(mcp), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=middleware), base_url="http://127.0.0.1:8818"
    ) as remote:
        async def invoke(token):
            result = await remote.post("/mcp",
                                       headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
                                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": "trigger_run", "arguments": {"collector_id": "missing"}}})
            assert result.status_code == 200
            return result.json()["result"]["content"][0]["text"]

        assert "403" in await invoke(read["token"])
        assert "403" in await invoke(viewer["token"])
        assert "COLLECTOR_NOT_FOUND" in await invoke(os.environ["EXTRIO_API_TOKEN"])


async def test_invalid_authorization_rejected_before_client_construction(monkeypatch):
    def unexpected_client(*args, **kwargs):
        pytest.fail("malformed Authorization reached API client")

    monkeypatch.setattr(mcp_server, "ApiClient", unexpected_client)
    inner = RecordingApp()
    middleware = BearerTokenMiddleware(inner)
    valid = b"Bearer ext_" + b"a" * 16
    invalid = [valid[:-1], valid + b"a" * 113, valid + b" ", valid + b".", valid + b"\n", valid + b"\xff"]
    cases = [[(b"authorization", value)] for value in invalid]
    cases.append([(b"Authorization", valid), (b"authorization", valid)])
    for headers in cases:
        messages = await _drive_asgi(middleware, {"type": "http", "method": "POST", "path": "/mcp", "headers": headers})
        assert messages[0]["status"] == 401
    assert not inner.scopes


async def test_invalid_resource_id_is_tool_error(store):
    for value in ("", "..", "a/b", "x?y", "x#y"):
        with pytest.raises(mcp_server.ToolError, match="VALIDATION_FAILED"):
            mcp_server.segment(value)
    async with create_connected_server_and_client_session(server()) as s:
        for name, key in (("get_item", "item_id"), ("get_collection", "collection_id"), ("get_operation", "operation_id"),
                          ("get_ai_run", "ai_run_id"), ("get_delivery", "delivery_id"), ("list_runs", "collector_id"),
                          ("create_collector", "collection_id")):
            args = {"name": "Source", "intent": "Collect", "source_url": "https://example.com"} if name == "create_collector" else {}
            for value in ("../items", "a%2Fb", "x?y#z"):
                assert "VALIDATION_FAILED" in error_text(await call_tool(s, name, {**args, key: value}))


async def test_analytics_and_governed_commands(store):
    from extrio.analytics import rebuild
    from extrio.collection_fields import DEFAULT_COLLECTION_FIELDS

    async with create_connected_server_and_client_session(server()) as session:
        async def invoke(tool, **kwargs):
            return result_payload(await call_tool(session, tool, kwargs))

        requirement = await invoke("create_collection", name="Public notices", intent="Collect")
        assert requirement["receipt"]["action"] == "create_collection"
        source = await invoke("create_collector", name="Web", intent="Collect", source_url="https://news.example.com/list")
        assert source["receipt"]["auditEventId"]
        cid = source["collectionId"]
        draft = await invoke("update_collection_draft", collection_id=cid, revision=1, field_draft={"fields": DEFAULT_COLLECTION_FIELDS})
        assert draft["receipt"]["action"] == "update_collection_draft"
        rebuild(store, cid)
        assert (await invoke("query_analytics_sql", collection_id=cid, sql="select count(*) as n from observations"))["rows"] == [{"n": 0}]
        proposal = await invoke("create_proposal", target_type="collector", target_id=source["id"], expected_revision=0,
                                action="toggle_schedule", rationale="Review", payload={"enabled": True}, impact_summary={})
        assert (await invoke("get_proposal", proposal_id=proposal["id"]))["status"] == "pending"
        assert (await invoke("list_proposals"))["total"] == 1
        assert (await invoke("trigger_explore", collector_id=source["id"]))["receipt"]["auditEventId"]
        published = seed_published_collector(store)
        op = await invoke("trigger_run", collector_id=published["id"])
        assert op["receipt"]["auditEventId"]
        assert (await invoke("cancel_run", operation_id=op["operationId"]))["receipt"]["action"] == "cancel_run"
        terminal = await invoke("get_operation", operation_id=op["operationId"])
        assert terminal["status"] == "cancelled" and terminal["progress"] == 100
        repair = await invoke("trigger_repair", collector_id=published["id"])
        assert repair["receipt"]["action"] == "trigger_repair"
        assert (await invoke("get_ai_run", ai_run_id=repair["aiRunId"]))["operationId"] == repair["id"]


async def test_freshness_and_diagnostics_are_scoped_and_read_only(store):
    from extrio.store import utc_now

    source = seed_published_collector(store)
    owner = source["collectionId"]
    other = store.create_collection("Outside", "Hidden")
    hidden = store.create_collector("Hidden", "hidden", "https://outside.test", "outside.test", collection_id=other["id"])
    now = utc_now()
    for key, status, source_id, ended in (
        ("old", "succeeded", source["id"], "2001-01-01T00:00:00Z"),
        ("recent", "partially_succeeded", source["id"], now),
        ("failed", "failed", source["id"], now),
        ("hidden", "failed", hidden["id"], now),
    ):
        store.save_run(dict(id=key, collectorId=source_id, status=status, newItems=2, acceptedCount=4, finishedAtIso=ended,
                            errorCode="CANARY_SECRET", errorMessage="/internal/path", summary="Cookie: secret"))
    audit = {"actorId": store.list_users()[0]["id"], "tenantId": "default", "requestId": "test_mcp"}
    scoped = issue(store, TokenRequest(name="read", role="viewer", scopes=["read:all"], allowedCollectionIds=[owner]), audit)
    narrow = issue(store, TokenRequest(name="data", role="engineer", scopes=["data:read"]), audit)
    tools = ("get_data_freshness", "get_operational_diagnostics")
    async with create_connected_server_and_client_session(server(token=narrow["token"])) as session:
        for name in tools:
            assert "403" in error_text(await call_tool(session, name))
    async with create_connected_server_and_client_session(server(token=scoped["token"])) as session:
        for name in tools:
            assert "403" in error_text(await call_tool(session, name, {"collection_id": other["id"]}))
            assert "VALIDATION_FAILED" in error_text(await call_tool(session, name, {"collection_id": "../bad"}))
        assert "422" in error_text(await call_tool(session, tools[0], {"limit": 201}))
        assert "422" in error_text(await call_tool(session, tools[1], {"window_hours": 0}))
        fresh = result_payload(await call_tool(session, tools[0]))
        assert fresh["pagination"]["total"] == 1 and fresh["untrustedContentNotice"]
        row, = fresh["items"]
        assert row["collectorId"] == source["id"] and row["latestCollectedAt"] == now
        assert row["newItems24h"] == 2 and row["acceptedCount24h"] == 4
        assert not row["tripped"] and not row["overdue"]
        health = result_payload(await call_tool(session, tools[1]))
        assert health["abnormalSourceCount"] == 1 and health["trippedSourceCount"] == 0
        assert sum(item["failureCount"] for item in health["failureClusters"]) == 2
        for private in ("CANARY_SECRET", "/internal/path", "Cookie", hidden["id"], "outside.test"):
            assert private not in str([fresh, health])


@pytest.mark.parametrize("target", ["item_id", "collector_id"])
async def test_reprocess_rejected(store, target):
    source = seed_published_collector(store)
    run_id = seed_run_with_items(store, source)
    args = {"item_id": f"item_{run_id}_entity_r", "collector_id": source["id"]}
    audit = {"actorId": store.list_users()[0]["id"], "tenantId": "default", "requestId": "test_retry"}
    for role, scope in (("viewer", "runs:trigger"), ("engineer", "data:read")):
        token = issue(store, TokenRequest(name=role, role=role, scopes=[scope]), audit)
        async with create_connected_server_and_client_session(server(token=token["token"])) as session:
            assert "FORBIDDEN" in error_text(await call_tool(session, "reprocess_rejected", {target: args[target]}))
    async with create_connected_server_and_client_session(server()) as session:
        for invalid in ({}, args):
            assert "exactly one" in error_text(await call_tool(session, "reprocess_rejected", invalid))
        op = result_payload(await call_tool(session, "reprocess_rejected", {target: args[target]}))
        run = store.get_run(op["runId"])
        assert run["runPurpose"] == "retry_rejected" and run["operationId"] == op["operationId"]
        assert run["actorType"] == "agent"


async def test_retry_rejects_invalid_targets(store):
    draft = store.create_collector("Draft", "Collect notices", "https://example.com/draft", "example.com")
    source = seed_published_collector(store)
    run_id = seed_run_with_items(store, source)
    async with create_connected_server_and_client_session(server()) as session:
        async def rejected(item_id, code):
            assert code in error_text(await call_tool(session, "reprocess_rejected", {"item_id": item_id}))

        await rejected("missing", "ITEM_NOT_FOUND")
        await rejected(f"item_{run_id}_entity_a", "ITEM_NOT_REJECTED")
        item = seed_item(run_id, source["id"], observed_at="2026-08-31 10:00", entity_key="bad", decision="rejected")
        item["sourceUrl"] = "file:///bad"
        store.save_items(run_id, [item])
        await rejected(item["id"], "INVALID_SOURCE_URL")
        run_id = seed_run_with_items(store, draft, "run_draft")
        await rejected(f"item_{run_id}_entity_r", "RULE_NOT_PUBLISHED")
