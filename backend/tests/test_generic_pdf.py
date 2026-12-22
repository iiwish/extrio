import asyncio
import io
import logging
from unittest.mock import AsyncMock

import httpx
import pytest
from pypdf import PdfWriter
from test_collection_versions import client as client
from test_collector_lifecycle import validate_schema
from test_official_documents import pdf_bytes
from test_runtime import runtime_spec

from extrio import app, pdf_extraction, runtime
from extrio.config import Settings
from extrio.source_clients import BrowserSnapshotConfig, RestrictedBrowser
from extrio.source_network import SourceNetwork, SourceResponse

KEY = "ocr-canary-123456"
ENDPOINT = "https://ocr.example.org/read"
TEXT = "OCR text returned by the trusted test service."


def settings(**kwargs):
    return Settings(_env_file=None, ocr_endpoint=ENDPOINT, ocr_api_key=KEY, **kwargs)


def mock_service(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


async def test_pdf_subprocess_has_only_parser_environment(monkeypatch):
    for name in ("EXTRIO_OCR_API_KEY", "EXTRIO_DATABASE_URL", "EXTRIO_CREDENTIAL_ENCRYPTION_KEY", "OTHER_SERVICE_TOKEN"):
        monkeypatch.setenv(name, KEY)
    launch = asyncio.create_subprocess_exec
    environments = []

    async def capture(*args, **kwargs):
        env = kwargs.get("env")
        environments.append(set(env) if env is not None else None)
        return await launch(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    assert "full public procurement" in (await pdf_extraction.text_layer(pdf_bytes()))["text"]
    assert environments
    for names in environments:
        assert names is not None
        assert names <= {"PATH", "PYTHONPATH", "PYTHONIOENCODING", "LANG", "LC_ALL", "TMPDIR"}


async def collect(tmp_path, monkeypatch, data, *, single=False, configured=False):
    entry = "https://example.org/download" if single else "https://example.org/notices"
    spec = runtime_spec(entry, mode="single" if single else "list_detail")
    spec["sourceContext"]["allowedHosts"] = ["example.org"]
    stage = spec["collect"]["list" if single else "detail"]
    stage["fields"] = {"content": {"selector": "css:article::text", "required": True}}
    if not single:
        stage["fields"]["title"] = {"selector": "css:h1::text", "required": True}
    collector = dict(id="collector_pdf", sourceHost="example.org", collectionVersion="v1", name="PDF", candidate={"gatherSpec": spec})

    async def fetch(self, url, **kwargs):
        if url.endswith("robots.txt"):
            return SourceResponse(url, 404, {}, b"")
        if url == entry and not single:
            return SourceResponse(url, 200, {}, b'<ul class="notice-list"><li><a class="notice-title" href="/Doc.PDF?v=2">'
                                  b'Annual Report</a><time datetime="2026-08-30"></time></li></ul>')
        return SourceResponse(url, 200, {"content-type": "Application/PDF; charset=binary" if single else "application/octet-stream"}, data)

    config = settings() if configured else Settings(ocr_endpoint="")
    monkeypatch.setattr(runtime, "get_settings", lambda: config)
    monkeypatch.setattr(SourceNetwork, "fetch", fetch)
    result = await runtime.CrawleeRuntime(tmp_path).run(collector, {"id": "run_pdf", "ruleVersion": "v1"}, AsyncMock())
    assert len(result.items) == 1
    return result.items[0]


@pytest.mark.parametrize("single", [True, False])
async def test_pdf_mime_and_detail_extension(tmp_path, monkeypatch, single):
    data = pdf_bytes()
    mock_service(monkeypatch, lambda request: pytest.fail("text layer must not reach OCR"))
    item = await collect(tmp_path, monkeypatch, data, single=single, configured=True)
    assert item["decision"] == "accepted" and "full public procurement" in item["content"]
    assert item["extractedData"]["content"] == item["content"]
    assert item["title"] == ("未提取标题" if single else "Annual Report")
    assert (tmp_path / "run_pdf" / "attempt_1" / "document-001-1.pdf").read_bytes() == data


async def test_browser_pdf_bypasses_dom(monkeypatch):
    url = "https://example.org/download"
    data = pdf_bytes()
    async with SourceNetwork({"example.org"}) as network:
        monkeypatch.setattr(network, "check_robots", AsyncMock())
        monkeypatch.setattr(network, "fetch", AsyncMock(return_value=SourceResponse(url, 200, {"content-type": "application/pdf"}, data)))
        result = await RestrictedBrowser(network).arun(url, BrowserSnapshotConfig(capture_pdf=True))
        assert result.pdf == data and result.html == ""


async def test_reject_scan_without_ocr_and_never_send_invalid_documents(tmp_path, monkeypatch):
    item = await collect(tmp_path, monkeypatch, pdf_bytes(scanned=True))
    assert item["decision"] == "rejected" and item["rejectionReason"] == "scanned_pdf_ocr_unavailable"
    assert item["content"] == item["extractedData"]["content"] == ""
    mock_service(monkeypatch, lambda request: pytest.fail("must never reach OCR"))
    writer = PdfWriter()
    for _ in range(41):
        writer.add_blank_page(width=10, height=10)
    stream = io.BytesIO()
    writer.write(stream)
    for data, code in [(b"%PDF-" + b"x" * 5_000_000, "invalid_or_oversized_pdf"),
                       (b"Not a PDF", "invalid_or_oversized_pdf"), (stream.getvalue(), "encrypted_or_over_page_limit")]:
        result = await pdf_extraction.extract_pdf(data, settings())
        assert result.error == code and not result.text


async def test_ocr_http_in_runtime(tmp_path, monkeypatch, caplog):
    data = pdf_bytes(scanned=True)
    caplog.set_level(logging.DEBUG)

    def respond(request):
        assert request.method == "POST" and request.url == ENDPOINT and request.content == data
        assert request.headers["authorization"] == "Bearer " + KEY and request.headers["content-type"] == "application/pdf"
        return httpx.Response(200, text=TEXT)

    mock_service(monkeypatch, respond)
    item = await collect(tmp_path, monkeypatch, data, configured=True)
    assert item["decision"] == "accepted" and item["content"] == TEXT
    assert KEY not in str(item) + caplog.text


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
async def test_ocr_wire_logs_hide_endpoint_and_echoed_authorization(caplog, level):
    caplog.set_level(level)
    path = "/private-ocr-path-canary"
    requests = []

    async def service(reader, writer):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            requests.append(headers)
            if headers.startswith(b"POST "):
                await reader.readexactly(len(b"%PDF-scan"))
            # httpcore logs raw response headers at DEBUG, including reflected credentials.
            echo = next((h for h in headers.splitlines() if h.lower().startswith(b"authorization:")), b"X-Public: ok")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n" + echo
                         + b"\r\nConnection: close\r\n\r\n" + TEXT.encode())
            await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(service, "127.0.0.1", 0) as server:
        base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        config = settings()
        config.ocr_endpoint = base + path
        result = await pdf_extraction._ocr(b"%PDF-scan", config)
        assert result.text == TEXT
        assert requests[0].startswith(f"POST {path} ".encode()) and f"Bearer {KEY}".encode() in requests[0]
        # A following public request must still be logged in the same task.
        async with httpx.AsyncClient(trust_env=False) as client:
            await client.get(base + "/public")
    assert "/public" in caplog.text
    if level == logging.DEBUG:
        assert "X-Public" in caplog.text
    assert path not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize("mode", ["timeout", "redirect", "error", "oversize", "wrong_mime", "empty", "reflected", "compressed"])
async def test_ocr_failure_is_closed_and_redacted(mode, monkeypatch, caplog):
    calls = []

    async def respond(request):
        calls.append(str(request.url))
        if mode == "timeout":
            await asyncio.sleep(1)
        return {
            "redirect": httpx.Response(307, headers={"Location": "https://other.example/test"}),
            "error": httpx.Response(503, text=KEY),
            "oversize": httpx.Response(200, text="x" * 1_000_001),
            "wrong_mime": httpx.Response(200, json={"text": TEXT}),
            "empty": httpx.Response(200, text="  "),
            "reflected": httpx.Response(200, text=TEXT + KEY),
            "compressed": httpx.Response(200, text=TEXT, headers={"content-encoding": "unsupported"}),
        }[mode]

    mock_service(monkeypatch, respond)
    config = settings(ocr_timeout_seconds=.05 if mode == "timeout" else 30)
    scan = AsyncMock(side_effect=ValueError("pdf_image_or_incomplete_text_layer_requires_review"))
    monkeypatch.setattr(pdf_extraction, "text_layer", scan)
    result = await pdf_extraction.extract_pdf(b"%PDF-scan", config)
    assert calls == [ENDPOINT]
    assert result.error == "ocr_service_failed" and result.text == ""
    assert KEY not in str(result) + caplog.text


def test_runtime_ocr_status_and_validation(client, monkeypatch):
    for url in ["", "file:///tmp/doc", "http://", "https://a:b@ocr.example.org", ENDPOINT + "?key=" + KEY, ENDPOINT]:
        config = settings()
        config.ocr_endpoint = url
        monkeypatch.setattr(app, "settings", app.settings.model_copy(update={
            "ocr_endpoint": url, "ocr_api_key": config.ocr_api_key,
        }))
        response = client.get("/api/v1/runtime")
        validate_schema("RuntimeDiagnostics", response.json())
        assert response.json()["ocr"] == {"configured": bool(url), "enabled": url == ENDPOINT}
        assert "ocr.example.org" not in response.text and KEY not in response.text + repr(config)


async def test_failed_ocr_rejects_item_and_preserves_required_fields(tmp_path, monkeypatch):
    mock_service(monkeypatch, lambda request: httpx.Response(502, text=KEY))
    item = await collect(tmp_path, monkeypatch, pdf_bytes(scanned=True), configured=True)
    assert item["decision"] == "rejected" and item["rejectionReason"] == "ocr_service_failed"
    assert not item["content"] and KEY not in str(item)
    assert not item["observationHistory"]


def test_pdf_does_not_bypass_required_field_quality_gate():
    spec = runtime_spec("https://example.org/download", mode="single")
    item = runtime.make_item(
        {"id": "collector_pdf", "name": "PDF", "sourceHost": "example.org", "collectionVersion": "v1", "candidate": {"gatherSpec": spec}},
        {"id": "run_pdf", "ruleVersion": "v1"}, "https://example.org/download", "", 1, pdf=pdf_extraction.PdfContent(TEXT),
    )
    assert item["decision"] == "rejected" and item["content"] == TEXT
