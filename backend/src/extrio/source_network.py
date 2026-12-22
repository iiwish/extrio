"""Guarded source egress shared by HTTP crawling and restricted Chromium."""

import asyncio
import ipaddress
import logging
import socket
import ssl
import weakref
import zlib
from contextlib import asynccontextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from extrio.access_profiles import CredentialProvider, origin

# HTTPX and httpcore can log URLs, reason phrases and raw echoed response
# headers before application code sees a response. Limit suppression to this task.
_private_hop = ContextVar("private_source_hop", default=False)
for _logger in ("httpx", "httpcore.http11", "httpcore.http2", "httpcore.connection"):
    logging.getLogger(_logger).addFilter(lambda _record: not _private_hop.get())


class SourceNetworkError(RuntimeError):
    code = "SOURCE_NETWORK_REJECTED"
    retryable = False


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return min(int(value), 315360000) if len(value) <= 10 else 315360000
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            return None
        return min(315360000, max(0, ceil((parsed - (now or datetime.now(UTC))).total_seconds())))
    except (TypeError, ValueError, OverflowError):
        return None


def _bad_ecpoint(exc: BaseException) -> bool:
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ssl.SSLError) and getattr(exc, "reason", None) == "BAD_ECPOINT":
            return True
        exc = exc.__cause__ or exc.__context__
    return False


@dataclass
class FetchBudget:
    max_total_bytes: int = 50_000_000
    max_page_bytes: int = 5_000_000
    max_seconds: float = 180
    total_bytes: int = 0
    max_requests: int | None = None


@dataclass
class SourceResponse:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes
    trusted_chain: bool = True

    def require_success(self) -> "SourceResponse":
        if self.status in {401, 403}:
            raise SourceNetworkError("authentication_or_access_required")
        if not 200 <= self.status < 300:
            raise SourceNetworkError(f"http_status_{self.status}")
        return self


class _HostGate:
    """Pace normal traffic on the Worker loop. bounded_recovery persists 429 cooldowns across processes."""

    def __init__(self):
        self.policies: weakref.WeakKeyDictionary[SourceNetwork, tuple[float, int]] = weakref.WeakKeyDictionary()
        self.in_flight = 0
        self.last_start: float | None = None
        self.changed = asyncio.Event()
        self.cooldown: asyncio.TimerHandle | None = None

    def defer(self, seconds: int) -> None:
        # The scheduled callback keeps this weakly indexed gate alive even
        # after the last Run closes, for at most an hour per hint.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(seconds, 3600.0)
        if self.cooldown is not None:
            if self.cooldown.when() >= deadline:
                return
            self.cooldown.cancel()
        self.cooldown = loop.call_at(deadline, self._expire, context=Context())
        self.changed.set()

    def _expire(self) -> None:
        self.cooldown = None
        self.changed.set()

    async def acquire(self, network: "SourceNetwork") -> None:
        # Recheck caps and actual start times after each wake. Delayed tasks
        # must not start in a burst, or reserve future slots on cancellation.
        while True:
            if network not in self.policies:
                raise SourceNetworkError("source_network_closed")
            if self.cooldown is not None:
                remaining = self.cooldown.when() - asyncio.get_running_loop().time()
                if remaining > 0:
                    network.retry_after = max(network.retry_after or 0, ceil(remaining))
                    raise SourceNetworkError("source_rate_limited")
            self.changed.clear()
            if self.in_flight >= min(limit for _, limit in self.policies.values()):
                await self.changed.wait()
                continue
            start = network.next_request_at
            if self.last_start is not None:
                start = max(start, self.last_start + max(spacing for spacing, _ in self.policies.values()))
            now = monotonic()
            if start <= now:
                self.last_start = now
                network.next_request_at = now + network.spacing
                self.in_flight += 1
                return
            try:
                async with asyncio.timeout(start - now):
                    await self.changed.wait()
            except TimeoutError:
                pass


# Each Worker runs one event loop. Never share asyncio waiters across loops.
_host_gates: weakref.WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], _HostGate] = weakref.WeakValueDictionary()


class SourceNetwork:
    def __init__(
        self,
        allowed_hosts: set[str],
        *,
        allow_localhost: bool = False,
        allow_http: bool = True,
        budget: FetchBudget | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_redirects: int = 5,
        request_timeout: float = 30,
        max_concurrency: int = 4,
        requests_per_second: float | None = None,
        max_attempts: int = 3,
        upgrade_fudan_original: bool = False,
        credentials: CredentialProvider | None = None,
    ):
        self.credentials = credentials
        self.allowed_hosts = {host.lower().rstrip(".") for host in allowed_hosts}
        self.allow_localhost = allow_localhost
        self.allow_http = allow_http
        self.budget = budget or FetchBudget()
        self.started = monotonic()
        self.transport = transport
        self.robots: dict[str, RobotFileParser] = {}
        self.final_urls: dict[str, str] = {}
        self.static_headers: dict[str, str] = {}
        self._tls_compatibility: dict[tuple[str, int | None], ssl.SSLContext] = {}
        self.max_redirects = max(0, min(max_redirects, 5))
        self.request_timeout = min(request_timeout, 30)
        self.max_attempts = max(1, min(max_attempts, 3))
        self.upgrade_fudan_original = upgrade_fudan_original
        self.redirect_evidence: list[dict] = []
        self.max_concurrency = max(1, min(max_concurrency, 4))
        self.slots = asyncio.Semaphore(self.max_concurrency)
        self.closed = False
        self.host_gates: dict[str, _HostGate] = {}
        self.spacing = 1 / requests_per_second if requests_per_second else 0
        self.next_request_at = 0.0
        self.requests_used = 0
        self.rate_limit_response: SourceResponse | None = None
        self.retry_after: int | None = None

    def close(self) -> None:
        self.closed = True
        for gate in self.host_gates.values():
            gate.policies.pop(self, None)
            gate.changed.set()
        self.host_gates.clear()

    async def __aenter__(self) -> "SourceNetwork":
        return self

    async def __aexit__(self, *_exc) -> None:
        self.close()

    @asynccontextmanager
    async def _host_turn(self, host: str):
        if self.closed:
            raise SourceNetworkError('source_network_closed')
        if host not in self.host_gates:
            key = (asyncio.get_running_loop(), host)
            gate = _host_gates.setdefault(key, _HostGate())
            gate.policies[self] = (self.spacing, self.max_concurrency)
            self.host_gates[host] = gate
        gate = self.host_gates[host]
        await gate.acquire(self)
        try:
            yield gate
        finally:
            gate.in_flight -= 1
            gate.changed.set()

    async def target(self, url: str) -> tuple[httpx.URL, str, str]:
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower().rstrip(".")
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError as exc:
            raise SourceNetworkError("invalid_url") from exc
        if self.credentials and parts.scheme != "https":
            raise SourceNetworkError("https_required")
        if parts.scheme not in {"https", "http"} or not host or parts.username is not None or "\\" in url or parts.port == 0:
            raise SourceNetworkError("invalid_url")
        if host not in self.allowed_hosts:
            raise SourceNetworkError("host_not_allowed")
        try:
            literal = ipaddress.ip_address(host)
            addresses = [str(literal)]
        except ValueError:
            try:
                records = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
            except OSError as exc:
                raise SourceNetworkError("dns_resolution_failed") from exc
            addresses = list(dict.fromkeys(record[4][0] for record in records))
        if not addresses:
            raise SourceNetworkError("dns_resolution_failed")
        for address in addresses:
            parsed = ipaddress.ip_address(address)
            if not parsed.is_global and not (self.allow_localhost and parsed.is_loopback):
                raise SourceNetworkError("network_address_blocked")
        if parts.scheme == "http" and not self.allow_http:
            if not (self.allow_localhost and all(ipaddress.ip_address(ip).is_loopback for ip in addresses)):
                raise SourceNetworkError("https_required")
        original = httpx.URL(url)
        return original.copy_with(host=addresses[0], fragment=None), original.netloc.decode(), host

    async def fetch(
        self, url: str, *, follow_redirects: bool = True, respect_robots: bool = False, robots: bool = False, anonymous: bool = False
    ) -> SourceResponse:
        remaining = self.budget.max_seconds - (monotonic() - self.started)
        if remaining <= 0:
            raise SourceNetworkError("duration_exceeded")
        try:
            async with asyncio.timeout(remaining):
                async with self.slots:
                    result = await self._fetch(
                        url, follow_redirects=follow_redirects, respect_robots=respect_robots, robots=robots, anonymous=anonymous
                    )
                self.final_urls[url] = result.url
                return result
        except TimeoutError as exc:
            raise SourceNetworkError("duration_exceeded") from exc
        except httpx.TimeoutException as exc:
            raise SourceNetworkError("source_request_timed_out") from exc
        except httpx.HTTPError as exc:
            raise SourceNetworkError("source_connection_failed") from exc

    async def _fetch(
        self, url: str, *, follow_redirects: bool, respect_robots: bool = False, robots: bool = False, anonymous: bool = False
    ) -> SourceResponse:
        trusted_chain = not (robots or anonymous)
        for _hop in range(self.max_redirects + 1):
            if self.rate_limit_response is not None:
                raise SourceNetworkError('source_rate_limited')
            if respect_robots:
                await self.check_robots(url, within_slot=True)
            pinned_url, host_header, tls_name = await self.target(url)
            async with self._host_turn(tls_name) as gate:
                if self.rate_limit_response is not None:
                    raise SourceNetworkError("source_rate_limited")
                try:
                    async with asyncio.timeout(self.request_timeout):
                        headers = {}
                        if self.credentials:
                            await self.credentials.check_hop()
                        if trusted_chain and (not self.credentials or self.credentials.shape.matches(url)):
                            headers = {k: v for k, v in self.static_headers.items() if k.lower() in {"accept", "accept-language"}}
                            if self.credentials:
                                headers.update(self.credentials.headers(url))
                        token = _private_hop.set(self.credentials is not None)
                        try:
                            result = await self._request(url, pinned_url, host_header, tls_name, headers, robots)
                        finally:
                            _private_hop.reset(token)
                except TimeoutError as exc:
                    raise SourceNetworkError("source_request_timed_out") from exc
            hint = retry_after_seconds(result.headers.get('retry-after'))
            if hint is not None:
                self.retry_after = max(self.retry_after or 0, hint)
            if result.status == 429:
                if hint:
                    gate.defer(hint)
                self.rate_limit_response = result
                raise SourceNetworkError('source_rate_limited')
            if result.status not in {301, 302, 303, 307, 308}:
                result.trusted_chain = trusted_chain
                return result
            location = result.headers.get("location")
            if not location:
                raise SourceNetworkError("redirect_missing_location")
            next_url = urljoin(url, location)
            if urlsplit(url).scheme == "https" and urlsplit(next_url).scheme != "https":
                from extrio.official_documents import ccgp_notice, https_original

                if (self.upgrade_fudan_original and urlsplit(url).hostname == "czzx.fudan.edu.cn"
                        and urlsplit(url).path.startswith("/_redirect") and ccgp_notice(next_url)):
                    upgraded = https_original(next_url)
                    self.redirect_evidence.append({"url": url, "status": result.status, "location": next_url, "upgradedTo": upgraded})
                    next_url = upgraded
                else:
                    raise SourceNetworkError("redirect_https_downgrade")
            trusted_chain = trusted_chain and origin(url) == origin(next_url)
            await self.target(next_url)
            if not follow_redirects:
                if self.max_redirects == 0:
                    raise SourceNetworkError("redirect_limit_exceeded")
                result.trusted_chain = trusted_chain
                result.headers["location"] = next_url
                return result
            url = next_url
        raise SourceNetworkError("redirect_limit_exceeded")

    async def _request(self, url, pinned_url, host_header, tls_name, headers, robots):
        peer = (tls_name, pinned_url.port)
        if pinned_url.scheme == "https" and peer in self._tls_compatibility:
            return await self._request_once(
                url, pinned_url, host_header, tls_name, headers, robots, verify=self._tls_compatibility[peer]
            )
        try:
            return await self._request_once(url, pinned_url, host_header, tls_name, headers, robots)
        except httpx.ConnectError as exc:
            if pinned_url.scheme != "https" or not _bad_ecpoint(exc):
                raise
        # Some legacy TLS peers mishandle OpenSSL's default group offer. Retry
        # only that handshake failure, retaining CA/hostname checks and pinning.
        context = httpx.create_ssl_context(verify=True, trust_env=False)
        context.minimum_version = max(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        context.set_ecdh_curve("prime256v1")
        result = await self._request_once(url, pinned_url, host_header, tls_name, headers, robots, verify=context)
        self._tls_compatibility[peer] = context
        return result

    async def _request_once(self, url, pinned_url, host_header, tls_name, headers, robots, *, verify=True):
        if self.rate_limit_response is not None:
            raise SourceNetworkError('source_rate_limited')
        if self.budget.max_requests is not None and self.requests_used >= self.budget.max_requests:
            raise SourceNetworkError('source_request_budget_exceeded')
        self.requests_used += 1
        # No ambient proxies, cookies, user headers, or credentials cross this boundary.
        async with httpx.AsyncClient(
            transport=self.transport, trust_env=False, follow_redirects=False, timeout=self.request_timeout, verify=verify
        ) as client:
            async with client.stream(
                "GET",
                pinned_url,
                headers={**headers, "Host": host_header, "User-Agent": "Extrio/1.0", "Accept-Encoding": "identity"},
                extensions={"sni_hostname": tls_name},
            ) as response:
                headers = dict(response.headers)
                headers.pop("set-cookie", None)
                if self.credentials:
                    if not robots:
                        location = headers.get("location") if response.status_code in {301, 302, 303, 307, 308} else None
                        self.credentials.probe(response.status_code, urljoin(url, location) if location else None)
                    headers = {k: self.credentials.scrub(v.encode()).decode() for k, v in headers.items()
                               if self.credentials.scrub(k.encode()) == k.encode()}
                encoding = headers.get("content-encoding", "identity").lower()
                if encoding not in {"", "identity", "gzip", "deflate"}:
                    raise SourceNetworkError("encoded_response_unsupported")
                decoder = (
                    zlib.decompressobj(31 if encoding == "gzip" else 15)
                    if encoding in {"gzip", "deflate"} and not response.is_stream_consumed
                    else None
                )
                chunks = []
                size = 0
                stream = (
                    response.aiter_bytes(chunk_size=64 * 1024) if response.is_stream_consumed else response.aiter_raw(chunk_size=64 * 1024)
                )
                async for raw in stream:
                    limit = max(1, min(self.budget.max_page_bytes - size, self.budget.max_total_bytes - self.budget.total_bytes) + 1)
                    try:
                        chunk = decoder.decompress(raw, limit) if decoder else raw
                    except zlib.error as exc:
                        raise SourceNetworkError("invalid_content_encoding") from exc
                    size += len(chunk)
                    self.budget.total_bytes += len(chunk)
                    if size > self.budget.max_page_bytes:
                        raise SourceNetworkError("page_bytes_exceeded")
                    if self.budget.total_bytes > self.budget.max_total_bytes:
                        raise SourceNetworkError("total_bytes_exceeded")
                    chunks.append(chunk)
                if decoder and (not decoder.eof or decoder.unused_data):
                    raise SourceNetworkError("invalid_content_encoding")
                body = b"".join(chunks)
                result = SourceResponse(url, response.status_code, headers, self.credentials.scrub(body) if self.credentials else body)
        return result

    async def check_robots(self, url: str, *, within_slot: bool = False) -> None:
        parts = urlsplit(url)
        origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        if origin not in self.robots:
            response = (
                await self._fetch(f"{origin}/robots.txt", follow_redirects=True, robots=True)
                if within_slot
                else await self.fetch(f"{origin}/robots.txt", robots=True)
            )
            parser = RobotFileParser()
            if response.status in {404, 410}:
                parser.parse([])
            elif response.status in {401, 403}:
                raise SourceNetworkError("robots_disallowed")
            else:
                response.require_success()
                parser.parse(response.body.decode("utf-8", errors="replace").splitlines())
            self.robots[origin] = parser
        if not self.robots[origin].can_fetch("Extrio", url):
            raise SourceNetworkError("robots_disallowed")
