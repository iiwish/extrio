"""Isolated PDF parser and optional operator-configured OCR service."""
import asyncio
import json
import os
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from extrio.extraction import bounded_article
from extrio.source_network import _private_hop


def is_pdf(url, content_type):
    return content_type.partition(";")[0].strip().lower() == "application/pdf" or urlsplit(url).path.lower().endswith(".pdf")


async def text_layer(data: bytes, *, allow_footer=False) -> dict:
    if len(data) > 5_000_000 or not data.startswith(b"%PDF-"):
        raise ValueError("invalid_or_oversized_pdf")
    # Untrusted documents are parsed without worker credentials or connection strings.
    env = {name: os.environ[name] for name in ("PATH", "PYTHONPATH", "LANG", "LC_ALL", "TMPDIR") if name in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "extrio.pdf_document", *(["--allow-known-footer"] if allow_footer else []),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env,
    )
    pending = asyncio.create_task(process.communicate(data))
    try:
        async with asyncio.timeout(25):
            while not pending.done():
                await asyncio.wait({pending}, timeout=0.25)
                if sys.platform == 'darwin' and not pending.done():
                    # Darwin does not enforce RLIMIT_AS. Bound resident memory
                    # independently while keeping CPU and wall-clock limits.
                    monitor = await asyncio.create_subprocess_exec(
                        '/bin/ps', '-o', 'rss=', '-p', str(process.pid), stdout=asyncio.subprocess.PIPE, env=env)
                    rss, _ = await monitor.communicate()
                    if rss.strip().isdigit() and int(rss) > 512_000:
                        raise ValueError('pdf_memory_limit_exceeded')
            stdout, _ = await pending
    except (TimeoutError, asyncio.CancelledError, ValueError) as exc:
        if process.returncode is None:
            process.kill()
        await process.wait()
        await pending
        if isinstance(exc, TimeoutError):
            raise ValueError('pdf_parser_timed_out') from exc
        raise
    try:
        result = json.loads(stdout)
    except ValueError as exc:
        raise ValueError("pdf_parser_failed") from exc
    if result.get("error"):
        raise ValueError(result["error"])
    return result


@dataclass(frozen=True)
class PdfContent:
    text: str = ""
    error: str | None = None


def ocr_status(settings):
    endpoint = settings.ocr_endpoint
    enabled = False
    if endpoint:
        try:
            url = httpx.URL(endpoint)
            enabled = bool(
                url.scheme in ("http", "https") and url.host and not url.userinfo
                and not url.fragment and not url.query and url.port != 0
                and not any(c.isspace() or c in "\\@?#" or ord(c) < 32 for c in endpoint)
            )
        except (ValueError, httpx.InvalidURL):
            pass
    return {"enabled": enabled, "configured": bool(endpoint)}


def _readable(text):
    return (len(text.strip()) >= 20 and text.count("\ufffd") <= len(text) * .01
            and sum(c.isalnum() for c in text) >= 8 and "\x00" not in text)


async def _ocr(data, settings):
    if not ocr_status(settings)["enabled"]:
        return PdfContent(error="scanned_pdf_ocr_unavailable")
    key = settings.ocr_api_key.get_secret_value() if settings.ocr_api_key else ""
    headers = {"Content-Type": "application/pdf", "Accept": "text/plain", "Accept-Encoding": "identity"}
    if key and (not key.isascii() or not key.isprintable()):
        return PdfContent(error="ocr_service_failed")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    timeout = settings.ocr_timeout_seconds
    token = _private_hop.set(True)
    try:
        async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            async with client.stream("POST", settings.ocr_endpoint, content=data, headers=headers) as response:
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if (response.status_code != 200 or mime != "text/plain"
                        or response.headers.get("content-encoding", "identity").lower() != "identity"):
                    return PdfContent(error="ocr_service_failed")
                result = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(result) + len(chunk) > 1_000_000:
                        return PdfContent(error="ocr_service_failed")
                    result.extend(chunk)
                text = result.decode("utf-8").strip()
                if _readable(text) and not (key and key in text):
                    return PdfContent(bounded_article(text))
    except (httpx.HTTPError, TimeoutError, ValueError, OSError):
        pass
    finally:
        _private_hop.reset(token)
    return PdfContent(error="ocr_service_failed")


async def extract_pdf(data, settings):
    try:
        result = await text_layer(data)
    except ValueError as exc:
        reason = str(exc)
        if reason != "pdf_image_or_incomplete_text_layer_requires_review":
            return PdfContent(error=reason if reason in {
                "invalid_or_oversized_pdf", "encrypted_or_over_page_limit", "pdf_text_too_large",
                "pdf_memory_limit_exceeded", "pdf_parser_timed_out",
            } else "pdf_parser_failed")
    else:
        if _readable(result["text"]):
            return PdfContent(bounded_article(result["text"]))
    return await _ocr(data, settings)
