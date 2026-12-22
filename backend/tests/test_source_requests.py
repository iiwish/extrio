import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl

import httpx
import pytest
from jsonschema import Draft202012Validator, ValidationError
from test_integrity import ROOT, collector
from test_runtime import runtime_spec
from test_source_network import public_dns as public_dns
from test_source_samples import FIXTURES

from extrio.contracts import ContractBundle
from extrio.harvest import build_gather_spec
from extrio.integrity import IntegrityError, LocalEd25519Signer, build_rule_attestation, calculate_rule_digest, verify_rule_attestation
from extrio.runtime import CrawleeRuntime
from extrio.source_network import SourceNetwork, SourceNetworkError
from extrio.source_requests import FORM, JSON, prepare, validate_requests

POST = {"method": "POST", "contentType": JSON, "body": {"category": "采购"}}
VARIANTS = [{"id": key, "label": key, "body": {"region": key}, "queryParams": {"area": key}} for key in ("a", "b")]
URL = "https://example.test/list?existing=ok"


@pytest.fixture(scope="module")
def contracts():
    return ContractBundle(ROOT / "docs/contracts")


@pytest.mark.parametrize("header", ["Authorization", "cookie", "HOST", "Proxy-Authorization", "Content-Length",
                                    "Transfer-Encoding", "X-Unknown", "Content-Type"])
def test_unsafe_headers(contracts, header):
    spec = contracts.gather_template()
    spec["collect"]["list"]["request"] = {**POST, "headers": {header: "unsafe"}}
    with pytest.raises(ValidationError):
        contracts.validate_gather_spec(spec)
    with pytest.raises(ValueError):
        validate_requests(spec)


@pytest.mark.parametrize("headers", [{"Accept\n": "text/html"}, {"Accept": "text/html\n"}])
def test_trailing_newline_in_header_rejected_by_schema_and_runtime(contracts, headers):
    spec = contracts.gather_template()
    spec["collect"]["list"]["request"] = {**POST, "headers": headers}
    with pytest.raises(ValidationError):
        Draft202012Validator(contracts.gather_schema).validate(spec)
    with pytest.raises(ValueError, match="invalid_source_request"):
        validate_requests(spec)


@pytest.mark.parametrize("request_data", [
    {"method": "GET", "body": {}}, {"contentType": FORM}, {"headers": {"Accept": "ok\r\nHost: other"}},
    {"headers": {"Referer": "https://user:secret@example.test/path"}}, {"queryParams": {"q": "中" * 1000}},
    {**POST, "body": {"field": "中" * 22000}}, {**POST, "body": {"nested": [{"apiKey": "private"}]}},
    {**POST, "body": "raw"}, {**POST, "contentType": FORM, "body": {"a": [1]}},
    {**POST, "contentType": "multipart/form-data"}, {**POST, "bodyTemplate": "raw"},
])
def test_invalid_request(contracts, request_data):
    spec = contracts.gather_template()
    spec["collect"]["list"]["request"] = request_data
    with pytest.raises(ValidationError):
        contracts.validate_gather_spec(spec)


def test_variant_union_limits_and_query_paging():
    spec = runtime_spec(URL, mode="list_detail")
    stage = spec["collect"]["list"]
    stage["request"] = {**POST, "body": {"a": "x" * 40000}}
    for variants in (VARIANTS * 6, VARIANTS * 2, [{"id": "x", "label": "y", "body": {"b": "x" * 40000}}],
                     [{"id": "x", "label": "y", "clickSelectors": ["#region"]}]):
        stage["filterVariants"] = variants
        with pytest.raises(ValueError):
            validate_requests(spec)
    query = prepare({"pagination": {"pageParam": "offset", "startPage": 0, "step": 20}}, index=2, pagination={"type": "page"})
    assert query.url(URL + "&offset=1") == URL + "&offset=40"


@pytest.mark.parametrize("kind", [JSON, FORM])
async def test_post_variant_paging_and_detail_dedup(kind, tmp_path, monkeypatch, public_dns):
    pages, details = [], []

    def respond(req):
        assert req.headers["host"] == "example.test" and req.url.host == "93.184.216.34"
        if req.url.path == "/robots.txt":
            assert req.method == "GET" and not req.content and "x-requested-with" not in req.headers
            return httpx.Response(404)
        assert req.method == "POST"
        if req.url.path == "/list":
            assert req.headers["content-type"] == kind and req.headers["x-requested-with"] == "XMLHttpRequest"
            params = json.loads(req.content) if kind == JSON else dict(parse_qsl(req.content.decode()))
            assert req.url.params["existing"] == "ok" and req.url.params["area"] == params["region"]
            assert params["category"] == "采购" and int(params["size"]) == 10
            offset = int(params["offset"])
            pages.append((params["region"], offset))
            target = "shared" if not offset else params["region"]
            return httpx.Response(200, text=f'<ul class="notice-list"><li><a class="notice-title" href="/{target}">A</a>'
                                  '<time datetime="2026-08-30"></time></li></ul>')
        assert "x-requested-with" not in req.headers and json.loads(req.content) == {"view": "full"}
        details.append(req.url.path)
        return httpx.Response(200, text=(FIXTURES / "single.html").read_text())

    monkeypatch.setattr("extrio.runtime.SourceNetwork", lambda *a, **kw: SourceNetwork(*a, **kw, transport=httpx.MockTransport(respond)))
    spec = runtime_spec(URL, mode="list_detail")
    spec["sourceContext"]["allowedHosts"] = ["example.test"]
    spec["collect"]["budget"]["maxPages"] = 4
    spec["collect"]["list"].update(
        request={**POST, "contentType": kind, "headers": {"X-Requested-With": "XMLHttpRequest"},
                 "pagination": {"pageParam": "offset", "step": 10, "startPage": 0, "pageSizeParam": "size", "pageSize": 10}},
        pagination={"type": "page", "maxPages": 2, "parameter": "p", "start": 1, "step": 1},
        filterVariants=VARIANTS,
    )
    spec["collect"]["detail"]["request"] = {**POST, "body": {"view": "full"}}
    before = copy.deepcopy(spec)
    source = {**collector(), "sourceHost": "example.test", "sourceUrl": URL, "candidate": {"gatherSpec": spec}}
    result = await CrawleeRuntime(tmp_path).run(source, {"id": "run_filters", "ruleVersion": "v1"}, AsyncMock())
    assert spec == before
    assert pages == [("a", 0), ("a", 10), ("b", 0), ("b", 10)]
    assert sorted(details) == ["/a", "/b", "/shared"] and len(result.items) == 3
    assert result.metrics["duplicateDetailUrls"] == 1 and result.source_requests == 8


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
async def test_post_redirect_boundary(public_dns, code):
    calls = []

    def respond(req):
        calls.append(req)
        if req.url.path == "/list":
            return httpx.Response(code, headers={"location": "https://other.test/next"})
        if req.url.path == "/same":
            return httpx.Response(code, headers={"location": "/next"})
        return httpx.Response(200)

    credentials = SimpleNamespace(check_hop=AsyncMock(), shape=SimpleNamespace(matches=lambda url: True),
                                  headers=lambda url: {"Authorization": "private"}, scrub=lambda b: b, probe=lambda *_: None)
    post = prepare(POST).post
    async with SourceNetwork({"example.test", "other.test"}, transport=httpx.MockTransport(respond), credentials=credentials) as network:
        with pytest.raises(SourceNetworkError, match="post_cross_origin_redirect"):
            await network.fetch(URL, post=post)
        assert len(calls) == 1 and calls[0].headers["authorization"] == "private"
        assert (await network.fetch(URL, post=post, follow_redirects=False)).status == code
        assert len(calls) == 2
        await network.fetch("https://example.test/same", post=post)
        assert len(calls) == 4 and {req.headers["host"] for req in calls} == {"example.test"}
        assert calls[-1].method == ("POST" if code in (307, 308) else "GET")
        assert calls[-1].content == (post.content if code in (307, 308) else b"")


def test_legacy_digest_and_signed_request_fields(contracts, tmp_path):
    frozen = contracts.gather_template()
    contracts.validate_gather_spec(frozen)
    assert calculate_rule_digest(frozen) == "sha256:5fcc4a56ae65ba44ea589001fadb25f05a64aa381cc15653b0ba7ce0dc49ca75"
    signer = LocalEd25519Signer(tmp_path / "key.pem", "signingkey_local_test")
    spec = build_gather_spec(collector(), contracts)
    spec["collect"]["list"].update(request=copy.deepcopy(POST), filterVariants=copy.deepcopy(VARIANTS))
    attestation = build_rule_attestation(spec=spec, rule_version_id="rule_v1", review_decisions={"title": "approved"},
                                         signer=signer, contracts=contracts)
    kwargs = dict(attestation=attestation, signing_key=signer.trust_record(tenant_id="tenant_demo", revision=1),
                  contracts=contracts, expected_rule_version_id="rule_v1", expected_tenant_id="tenant_demo")
    verify_rule_attestation(spec=spec, **kwargs)
    for field in ("request", "filterVariants"):
        changed = copy.deepcopy(spec)
        stage = changed["collect"]["list"]
        target = stage[field] if field == "request" else stage[field][0]
        target["body"]["region"] = "other"
        with pytest.raises(IntegrityError, match="rule digest"):
            verify_rule_attestation(spec=changed, **kwargs)


async def test_filter_resume_does_not_certify_unvisited_variants(tmp_path, monkeypatch):
    spec = runtime_spec(URL, mode="list_detail")
    spec["sourceContext"]["allowedHosts"] = ["example.test"]
    spec["collect"]["list"]["filterVariants"] = [{"id": k, "label": k, "queryParams": {"area": k}} for k in ("a", "b")]
    source = {**collector(), "sourceHost": "example.test", "sourceUrl": URL, "candidate": {"gatherSpec": spec},
              "collectionPolicy": {"id": "policy", "checkpointMode": "observed", "maxPages": 1}}
    runtime = CrawleeRuntime(tmp_path)
    areas = []

    async def fetch(urls, *_):
        if urls[0].startswith(URL):
            area = urls[0][-1]
            areas.append(area)
            return {urls[0]: f'<ul class="notice-list"><li><a class="notice-title" href="/{area}">A</a>'
                    '<time datetime="2026-08-30"></time></li><li><a class="notice-title" href="/old">B</a>'
                    '<time datetime="2020-01-01"></time></li></ul>'}
        return {url: (FIXTURES / "single.html").read_text() for url in urls}

    monkeypatch.setattr(runtime, "_fetch_many", fetch)
    run = {"id": "run1", "ruleVersion": "v1", "ruleDigest": "digest", "windowStart": "2026-08-01"}
    first = await runtime.run(source, run, AsyncMock())
    assert not first.coverage_complete and first.coverage_progress["variantIndex"] == 1
    assert first.coverage_progress["pageIndex"] == 0
    assert first.metrics["recordsOutsideWindow"] == 1 and first.pagination_stop_reason == "max_pages"
    second = await runtime.run(source, {**run, "id": "run2", "coverageProgressBefore": first.coverage_progress}, AsyncMock())
    assert second.coverage_complete and second.coverage_progress is None and areas == ["a", "b"]
    assert second.metrics["recordsOutsideWindow"] == 1 and second.watermark_candidate == "2026-08-30"
