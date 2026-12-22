import copy
import json
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit

import pytest

import extrio.app as app_module
from extrio.collection_fields import DEFAULT_COLLECTION_FIELDS, build_collection_version_contract, project_source_contract
from extrio.explorer import SourceExplorer, SourceSample, _sample_issues
from extrio.harvest import build_candidate_from_plan, discover_records_from_spec, make_item
from extrio.model_gateway import (
    ActiveModel,
    ModelCompileError,
    ModelRuleCompiler,
    normalize_discovery_plan,
    normalize_rule_plan,
    official_tender_plan,
)
from extrio.official_documents import OfficialDocuments, resolved_title_matches
from extrio.runtime import CrawleeRuntime
from extrio.store import Store


def field(key="title", **changes):
    return {
        "key": key,
        "label": key,
        "description": "",
        "type": "string",
        "required": True,
        "identity": True,
        "fingerprint": True,
        **changes,
    }


def version(fields=None):
    return {
        **build_collection_version_contract(fields or [field()]),
        "id": "colver_test_v1",
        "collectionId": "collection_test",
        "versionNumber": 1,
    }


def frozen_tender(entry, fields):
    collector = {
        "id": "collector_test", "name": "采购", "intent": "采购", "sourceHost": urlsplit(entry).hostname,
        "sourceUrl": entry, "collectionId": "collection_test", "expectedFields": fields,
        "collectionVersion": "colver_test_v1", "frozenCollectionVersion": version(fields),
    }
    discovery = normalize_discovery_plan({
        "mode": "list_detail", "transport": "http",
        "list": {"itemsSelector": "css:li", "fields": {"listTitle": {"selector": "css:a::text"},
                  "detailUrl": {"selector": "css:a::attr(href)"}}, "pagination": {"type": "none"}},
    })
    return collector, discovery


def test_frozen_tender_uses_official_json_and_allows_absent_optional_values():
    fields = DEFAULT_COLLECTION_FIELDS[:5]
    collector, discovery = frozen_tender("https://ztb.xmu.edu.cn/cghw/index.chtml", fields)
    assert official_tender_plan(discovery, fields[:-1]) is None
    plan = official_tender_plan(discovery, fields)
    plan["detail"].update(resolution="official_notice_v1", transport="http")
    listing = '<li><a href="/cghw/42.chtml">采购公告</a></li>'
    url = "https://ztb.xmu.edu.cn/cghw/42.chtml"
    envelope = {"title": "采购公告", "publishedAt": "2026-12-01", "resolution": {"profile": "official_notice_v1"},
                "content": "采购人：厦门大学，预算金额：人民币 57.5万元"}
    rule = build_candidate_from_plan(collector, app_module.contracts, plan, listing, [(url, json.dumps(envelope))])
    records, _ = discover_records_from_spec(listing, collector["sourceUrl"], rule["gatherSpec"]["collect"]["list"])
    assert records[0]["title"] == "采购公告"
    for body, budget in [(envelope["content"], "57.5万元"), ("采购人：厦门大学", None),
                         ("采购人：厦门大学 采购预算金额 （人民币） 71 万元 最高限价 69.58 万元", "71 万元")]:
        item = make_item({**collector, "candidate": rule}, {"id": "run_test", "ruleVersion": "candidate"},
                         url, json.dumps({**envelope, "content": body}), 1, source_record=records[0])
        assert item["decision"] == "accepted"
        assert item["extractedData"] == {"title": "采购公告", "publishedAt": "2026-12-01", "sourceUrl": url,
                                         "budget": budget, "buyer": "厦门大学"}
        assert not _sample_issues(rule, [item], check_optional=False)
        if budget is None:
            assert _sample_issues(rule, [item])[0]["field"] == "budget"


@pytest.mark.parametrize("matching", [True, False])
async def test_frozen_eps_uses_list_title_proof_without_refetching_html(tmp_path, monkeypatch, matching):
    fields = DEFAULT_COLLECTION_FIELDS[:5]
    entry = "https://www.gdebidding.com/cgxx/index.jhtml"
    collector, discovery = frozen_tender(entry, fields)
    plan = official_tender_plan(discovery, fields)
    plan["detail"].update(resolution="official_notice_v1", transport="http")
    url = "https://eps.gdebidding.com/gg/cmsGGDetailjj?guid=90d51d70-d49e-4c9b-b0f0-075f1fd903a7"
    label = "Project(包件01)成交结果公告"
    title = "Project 成交结果公告"
    listing = f'<li><a href="{url}">{label}</a></li>'
    proof = {"profile": "official_notice_v1", "kind": "eps_public_template_render", "renderedTitle": title,
             "identityListTitles": [label if matching else "Other Project"]}
    envelope = {"title": title, "publishedAt": "2026-10-19", "content": "Public body " * 20, "resolution": proof}
    sample = json.dumps(envelope)
    rule = build_candidate_from_plan(collector, app_module.contracts, plan, listing, [(url, sample)])
    records, _ = discover_records_from_spec(listing, entry, rule["gatherSpec"]["collect"]["list"])
    assert "listTitle" not in records[0] and records[0]["title"] == label
    assert not resolved_title_matches(url, envelope, {**records[0], "listTitle": ""})
    runtime = CrawleeRuntime(tmp_path)
    fetch = AsyncMock(return_value={entry: listing})
    monkeypatch.setattr(runtime, "_fetch_many", fetch)
    monkeypatch.setattr(OfficialDocuments, "resolve", AsyncMock(return_value=sample))
    result = await runtime.run({**collector, "candidate": rule}, {"id": "run_eps", "ruleVersion": "v1"}, AsyncMock())
    fetch.assert_awaited_once()
    assert result.items[0]["decision"] == ("accepted" if matching else "rejected")
    assert result.items[0]["extractedData"]["title"] == title


@pytest.mark.parametrize("issue", ["SAMPLE_REJECTED", "IDENTITY_COLLISION"])
async def test_official_validation_fails_once_with_original_issue(tmp_path, monkeypatch, issue):
    fields = copy.deepcopy(DEFAULT_COLLECTION_FIELDS[:5])
    # Two distinct URLs with the same title collide under a title-only identity.
    fields[-1]["identity"] = False
    entry = "https://ztb.xmu.edu.cn/cghw/index.chtml"
    collector, discovery = frozen_tender(entry, fields)
    listing = ''.join(f'<li><a href="/cghw/{n}.chtml">采购公告</a></li>' for n in (1, 2))
    proof = {"profile": "official_notice_v1"}
    if issue == "SAMPLE_REJECTED":
        proof["error"] = "publisher_list_detail_identity_mismatch"
    sample = json.dumps({"title": "采购公告", "publishedAt": "2026-10-19", "resolution": proof})
    monkeypatch.setattr("extrio.explorer.RestrictedBrowser", MagicMock())
    monkeypatch.setattr("extrio.explorer._fetch_source_sample", AsyncMock(return_value=SourceSample(listing, entry)))
    monkeypatch.setattr(OfficialDocuments, "resolve", AsyncMock(return_value=sample))
    compiler = ModelRuleCompiler(app_module.store, app_module.credential_cipher)
    monkeypatch.setattr(compiler, "_model", lambda: ActiveModel("test", "https://example.org", "example", ""))
    monkeypatch.setattr(compiler, "discover", AsyncMock(return_value=discovery))
    compile_plan = AsyncMock(wraps=compiler.compile)
    monkeypatch.setattr(compiler, "compile", compile_plan)
    explorer = SourceExplorer(app_module.contracts, tmp_path, compiler)
    diagnostics = AsyncMock()
    with pytest.raises(ModelCompileError) as error:
        await explorer.explore(collector, "op_fixed", AsyncMock(), diagnostic=diagnostics)
    compile_plan.assert_awaited_once()
    assert error.value.issues[0]["code"] == issue
    failure = diagnostics.await_args.args[0]
    assert failure["validation"][0]["code"] == issue
    assert not failure["validated"] and failure["budget"]["stopReason"] == "MODEL_COMPILE_FAILED"
    if issue == "SAMPLE_REJECTED":
        assert proof["error"] in str(error.value)


def candidate(frozen=None):
    collector = {
        "id": "collector_test",
        "name": "Test",
        "intent": "Title",
        "sourceHost": "example.com",
        "sourceUrl": "https://example.com/a",
        "collectionId": "collection_test",
        "collectionVersion": "colver_test_v1",
        "frozenCollectionVersion": frozen or version(),
    }
    raw = {
        "mode": "single",
        "transport": "http",
        "list": {
            "responseType": "html",
            "itemsSelector": "css:body",
            "pagination": {"type": "none"},
            "fields": {"title": {"selector": "css:h1::text", "required": False}, "extra": {"selector": "css:p::text", "required": True}},
        },
        "identityFields": ["extra"],
        "fingerprintFields": ["extra"],
        "rationale": "test",
    }
    plan = normalize_rule_plan(raw, normalize_discovery_plan(raw))
    result = build_candidate_from_plan(collector, app_module.contracts, plan, "<h1>A</h1><p>B</p>", [])
    return {**collector, "candidate": result}


def test_compiler_cannot_override_frozen_schema_or_identity():
    collector = candidate()
    spec = collector["candidate"]["gatherSpec"]
    assert spec["collectionVersionRef"] == {"collectionId": "collection_test", "collectionVersionId": "colver_test_v1", "version": "1"}
    for key in ("normalizedItemSchema", "identityFields", "fingerprintFields", "outputContractDigest"):
        assert spec["contract"][key] == version()[key]
    assert spec["collect"]["list"]["fields"]["title"]["required"] is True
    assert {f["key"] for f in collector["candidate"]["fields"]} == {"title"}
    item = make_item(collector, {"id": "run_test", "ruleVersion": "rule_test"}, collector["sourceUrl"], "<h1>A</h1><p>B</p>", 1)
    assert item["extractedData"] == {"title": "A"}
    assert item["decision"] == "accepted"


def test_single_page_review_sample_matches_actual_extraction():
    collector = candidate()
    item = make_item(collector, {"id": "run_sample", "ruleVersion": "rule_sample"}, collector["sourceUrl"], "<h1>A</h1><p>B</p>", 1)
    title = collector["candidate"]["fields"][0]
    assert title["sample"] == item["extractedData"]["title"] == "A"
    assert title["confidence"] == 0.98


@pytest.mark.parametrize("kind", ["string", "number", "integer", "boolean", "date", "datetime", "url", "html", "object", "array"])
@pytest.mark.parametrize("published", [False, True])
def test_frozen_source_projection_preserves_semantic_type(kind, published):
    frozen = version([field(type=kind)])
    collector = candidate(frozen)
    rule = collector["candidate"] if published else None
    if published:
        collector = {**collector, "activeRuleVersion": "rule_frozen"}
    projected = project_source_contract(collector, rule)
    assert projected["fields"][0]["type"] == kind


def test_frozen_required_field_missing_from_model_is_compile_error():
    with pytest.raises(ValueError, match="missing"):
        candidate(version([field("notOnPage")]))


def test_runtime_rejects_values_outside_frozen_field_type():
    collector = candidate(version([field(type="number")]))
    # Simulate malformed execution output without changing the frozen schema.
    collector["candidate"]["gatherSpec"]["collect"]["list"]["fields"]["title"]["valueType"] = "string"
    item = make_item(collector, {"id": "run_test", "ruleVersion": "rule_test"}, collector["sourceUrl"], "<h1>not a number</h1><p>B</p>", 1)
    assert item["decision"] == "rejected"
    assert "合同" in item["rejectionReason"]


def test_bound_version_resolution_never_reads_latest_or_draft(tmp_path):
    store = Store(tmp_path / "frozen.db")
    store.initialize()
    collector = store.create_collector("Old", "Old", "https://example.com/a", "example.com")
    collection = store.get_collection(collector["collectionId"])
    store.collection_command(
        "PATCH", collection["id"], {"revision": collection["revision"], "fieldDraft": {"fields": [field()]}}, "draft-key", audit=None
    )
    latest = store.publish_collection_version(collection["id"], collection["revision"] + 1, "test")
    assert store.collector_compilation_context(collector).get("frozenCollectionVersion") is None
    bound = {**collector, "collectionVersion": latest["id"]}
    assert store.collector_compilation_context(bound)["expectedFields"] == latest["fields"]
    with pytest.raises(ValueError, match="VERSION_NOT_FOUND"):
        store.collector_compilation_context({**bound, "collectionVersion": "colver_missing"})
    other = copy.deepcopy(bound)
    other["collectionId"] = "another_collection"
    with pytest.raises(ValueError, match="VERSION_NOT_FOUND"):
        store.collector_compilation_context(other)


@pytest.mark.parametrize("fields", [[field(identity=False)], [field(fingerprint=False)], [field(f"key{i}") for i in range(17)]])
def test_publish_rejects_unexecutable_contract(fields):
    with pytest.raises(ValueError):
        build_collection_version_contract(fields)


def test_contract_digest_covers_identity_and_fingerprint_semantics():
    fields = [field(), field("code", identity=False, fingerprint=False)]
    base = version(fields)
    changed = version([field(identity=False), field("code", fingerprint=False)])
    assert base["normalizedItemSchema"] == changed["normalizedItemSchema"]
    assert base["outputContractDigest"] != changed["outputContractDigest"]


@pytest.mark.parametrize("value_type", ["number", "integer", "boolean", "date", "datetime", "url", "object", "array"])
def test_missing_optional_typed_output_is_null_not_a_rejected_item(value_type):
    collector = candidate(version([field(), field("extra", type=value_type, required=False, identity=False)]))
    item = make_item(collector, {"id": "run_test", "ruleVersion": "rule_test"}, collector["sourceUrl"], "<h1>A</h1>", 1)
    assert item["decision"] == "accepted"
    assert item["extractedData"]["extra"] is None


def test_repair_preserves_frozen_contract_digest_and_version_ref():
    from extrio.explorer import _apply_repair_contract

    old = candidate()["candidate"]["gatherSpec"]
    repaired = copy.deepcopy(candidate()["candidate"])
    repaired["gatherSpec"]["collectionVersionRef"]["collectionVersionId"] = "colver_wrong"
    _apply_repair_contract(repaired, old)
    assert repaired["gatherSpec"]["contract"] == old["contract"]
    assert repaired["gatherSpec"]["collectionVersionRef"] == old["collectionVersionRef"]
