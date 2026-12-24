"""Shared HTTP boundary for Extrio command-line and MCP clients."""
import os
import re
import tempfile
import uuid
from pathlib import Path

import httpx


class ClientError(Exception):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def segment(value):
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.:-]*", value):
        raise ClientError("VALIDATION_FAILED: invalid resource ID")
    return value


class ApiClient:
    def __init__(self, base_url=None, token=None, *, session=None, transport=None):
        base = (base_url or os.getenv("EXTRIO_API_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")
        self.base = base.removesuffix("/api/v1")
        self.token = token if token is not None else os.getenv("EXTRIO_API_TOKEN")
        self.session = session
        self.transport = transport

    async def request(self, path, *, method="GET", params=None, body=None, key=None, dry_run=False, raw=False, output=None):
        route = path if path in ("/healthz", "/readyz") else "/api/v1" + path
        headers = {}
        if method != "GET":
            headers["Idempotency-Key"] = key or uuid.uuid4().hex
            if dry_run:
                return {"method": method, "path": route, "body": body, "headers": headers}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        cookies = {"extrio_session": self.session} if self.session and not self.token else {}
        query = {k: v for k, v in (params or {}).items() if v is not None}
        async with httpx.AsyncClient(transport=self.transport, cookies=cookies, timeout=30) as client:
            async with client.stream(method, self.base + route, headers=headers, params=query, json=body) as response:
                if output is not None and response.is_success:
                    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
                        staged = Path(scratch) / "download"
                        with staged.open("wb") as stream:
                            staged.chmod(0o600)
                            async for chunk in response.aiter_bytes():
                                stream.write(chunk)
                        staged.replace(output)
                    return None
                await response.aread()
        if path == "/readyz" and response.status_code == 503:
            return {"ready": False}
        if not response.is_success:
            try:
                error = response.json()
            except ValueError:
                error = {}
            raise ClientError(
                f"HTTP {response.status_code} {error.get('code', 'API_ERROR')}: {error.get('message', 'Request failed')}",
                status_code=response.status_code,
            )
        return response.content if raw else response.json()
