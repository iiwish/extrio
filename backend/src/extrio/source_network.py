"""Guarded source egress shared by HTTP crawling and restricted Chromium."""

import asyncio
import ipaddress
import logging
import random
import re
import socket
import ssl
import weakref
import zlib
from collections.abc import Callable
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
from bs4 import BeautifulSoup
from socksio.exceptions import SOCKSError

from extrio.access_profiles import CredentialProvider, origin
from extrio.egress import Egress, origin_context, tunnel_context
from extrio.network_controls import NetworkError, address_blocked
from extrio.source_requests import SAFE_HEADERS, Post

# HTTPX and httpcore can log URLs, reason phrases and raw echoed response
# headers before application code sees a response. Limit suppression to this task.
_private_hop = ContextVar("private_source_hop", default=False)
for _logger in ("httpx", "httpcore.http11", "httpcore.http2", "httpcore.connection", "httpcore.socks", "httpcore.proxy"):
    logging.getLogger(_logger).addFilter(lambda _record: not _private_hop.get())


class SourceNetworkError(RuntimeError):
    code = "SOURCE_NETWORK_REJECTED"
    retryable = False


def _access_challenge(body: bytes) -> bool:
    sample = body[:65536].lower()
    if b"<title>captcha" in sample or b"g-recaptcha" in sample:
        return True
    prompt = "请输入验证码"
    if prompt.encode() not in sample:
        return False
    # Dormant templates alone must not trip the host gate. Keep visible prompts and form attributes.
    soup = BeautifulSoup(sample.decode("utf-8", "replace"), "html.parser")
    for tag in reversed(soup.select("script, style, template, [hidden], [style]")):
        if tag.name in ("script", "style", "template") or tag.has_attr("hidden") or re.search(
            r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", tag.get("style", "")
        ):
            tag.decompose()
    return prompt in str(soup)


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


def _tls_failure(exc: BaseException, reason=None) -> bool:
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ssl.SSLError) and (reason is None or getattr(exc, "reason", None) == reason):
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


ADAPTIVE_INTERVAL_LIMIT = 15.0
ADAPTIVE_RETENTION_SECONDS = 300
RECOVERY_SUCCESSES = 5
SLOW_RESPONSE_SECONDS = 3.0


def _jitter():
    # Never shorten the configured minimum start-to-start interval.
    return random.uniform(0, 0.25)


class _HostGate:
    """Pace normal traffic on the Worker loop. bounded_recovery persists 429 cooldowns across processes."""

    def __init__(self):
        self.policies: weakref.WeakKeyDictionary[SourceNetwork, tuple[float, int]] = weakref.WeakKeyDictionary()
        self.in_flight = 0
        self.last_start: float | None = None
        self.not_before = 0.0
        self.jitter = 0.0
        self.adaptive_interval = 0.0
        self.successes = 0
        self.changed = asyncio.Event()
        self.cooldown: asyncio.TimerHandle | None = None
        self.backoff = 30
        self.retention: asyncio.TimerHandle | None = None

    def retain(self, seconds):
        # Weak indexes must not forget pacing when short Runs close back-to-back.
        loop = asyncio.get_running_loop()
        if self.retention:
            if self.retention.when() >= loop.time() + seconds:
                return
            self.retention.cancel()
        self.retention = loop.call_later(seconds, self._forget, context=Context())

    def _forget(self):
        self.retention = None
        self.backoff = 30
        self.adaptive_interval = 0.0
        self.successes = 0

    def blocked(self, hint):
        seconds = hint or self.backoff
        self.backoff = min(3600, self.backoff * 2)
        self.defer(seconds)
        self.retain(min(seconds, 3600) + ADAPTIVE_RETENTION_SECONDS)
        return seconds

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

    def interval(self):
        baseline = max(spacing for spacing, _ in self.policies.values())
        return max(baseline, self.adaptive_interval)

    def observe(self, status, elapsed, hint):
        if not self.policies:
            return
        if elapsed > SLOW_RESPONSE_SECONDS or status == 503 or (status == 429 and hint is not None and hint <= ADAPTIVE_INTERVAL_LIMIT):
            self.adaptive_interval = min(ADAPTIVE_INTERVAL_LIMIT, self.interval() * 2)
            self.successes = 0
        elif 200 <= status < 300 and self.adaptive_interval:
            self.successes += 1
            if self.successes == RECOVERY_SUCCESSES:
                baseline = max(spacing for spacing, _ in self.policies.values())
                self.adaptive_interval -= max(0.1, baseline / 2)
                if self.adaptive_interval <= baseline:
                    self.adaptive_interval = 0.0
                self.successes = 0
        else:
            self.successes = 0
        if status == 503 and hint:
            # A retryable outage sets a lower bound on starts, even across Runs.
            self.not_before = max(self.not_before, monotonic() + hint)
            self.retain(min(hint, 3600) + ADAPTIVE_RETENTION_SECONDS)
        elif self.adaptive_interval:
            self.retain(ADAPTIVE_RETENTION_SECONDS)
        self.changed.set()

    def ready_at(self, network):
        if network not in self.policies:
            raise SourceNetworkError("source_network_closed")
        if self.cooldown:
            remaining = self.cooldown.when() - asyncio.get_running_loop().time()
            if remaining > 0:
                network.retry_after = max(network.retry_after or 0, ceil(remaining))
                raise SourceNetworkError("source_rate_limited")
        if self.in_flight >= min(limit for _, limit in self.policies.values()):
            return float("inf")
        paced = 0 if self.last_start is None else self.last_start + self.interval() * (1 + self.jitter)
        return max(paced, self.not_before)


class HostTotalGate(_HostGate):
    """Aggregate cap across all direct and proxied runs for this host."""


class EgressHostGate(_HostGate):
    """Independent pacing and cooldown for one host and endpoint."""


_host_gates = weakref.WeakValueDictionary()
_egress_gates = weakref.WeakValueDictionary()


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
        redirect_upgrade_hook: Callable[[str, str], str | None] | None = None,
        credentials: CredentialProvider | None = None,
        egress: Egress | None = None,
        jitter: Callable[[], float] = _jitter,
    ):
        self.jitter = jitter
        self.egress = egress
        if egress:
            if credentials and (egress.mode == "pool" or any(node["mode"] != "static_pool" for node in egress.nodes)):
                raise SourceNetworkError("access_profile_requires_static_endpoint")
            max_concurrency = egress.override.get("maxConcurrency", max_concurrency)
            requests_per_second = egress.override.get("requestsPerSecond", requests_per_second)
        self.clients = {}
        self._client_lock = asyncio.Lock()
        self._closing = None
        self.egress_gates = {}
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
        self._tls_compatibility: set[tuple[str, int | None]] = set()
        self.max_redirects = max(0, min(max_redirects, 5))
        self.request_timeout = min(request_timeout, 30)
        self.max_attempts = max(1, min(max_attempts, 3))
        self.redirect_upgrade_hook = redirect_upgrade_hook
        self.redirect_evidence: list[dict] = []
        self.max_concurrency = max(1, min(max_concurrency, 32))
        self.slots = asyncio.Semaphore(self.max_concurrency)
        self.closed = False
        self.host_gates: dict[str, _HostGate] = {}
        self.spacing = 1 / requests_per_second if requests_per_second else 0
        self.next_request_at = 0.0
        self.requests_used = 0
        self.rate_limit_response: SourceResponse | None = None
        self._circuit_open = False
        self.retry_after: int | None = None

    def close(self):
        if self.closed:
            return self._closing
        self.closed = True
        for gate in (*self.host_gates.values(), *self.egress_gates.values()):
            gate.policies.pop(self, None)
            gate.changed.set()
        self.host_gates.clear()
        self.egress_gates.clear()
        if self.clients or self._client_lock.locked():
            self._closing = asyncio.create_task(self._close_clients())
        return self._closing

    async def _close_clients(self):
        async with self._client_lock:
            clients = list(self.clients.values())
            self.clients.clear()
        await asyncio.gather(*(client.aclose() for client in clients))

    async def aclose(self):
        if closing := self.close():
            await asyncio.shield(closing)

    async def __aenter__(self) -> "SourceNetwork":
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.aclose()

    @asynccontextmanager
    async def _host_turn(self, host: str, node=None):
        if self.closed:
            raise SourceNetworkError("source_network_closed")
        key = (asyncio.get_running_loop(), host)
        outer = self.host_gates[host] = _host_gates.setdefault(key, HostTotalGate())
        gates = [outer]
        if node:
            pair = (host, node["id"])
            inner = self.egress_gates[pair] = _egress_gates.setdefault((*key, node["id"]), EgressHostGate())
            inner.changed = outer.changed
            inner.policies[self] = (1 / node["default_rps_per_egress"], node["max_concurrency_per_egress"])
            gates.append(inner)
        # Reserve both gates atomically. Waiting on one must not consume the
        # other or let a group of delayed requests start together.
        while True:
            if self.closed:
                raise SourceNetworkError("source_network_closed")
            limits = self.egress.limits() if self.egress else None
            cap = self.egress.host_limits.get(host, {}) if self.egress else {}
            outer.policies[self] = (
                max(self.spacing, 1 / min(limits.defaultHostMaxRps if limits else 4, cap.get("requestsPerSecond", 32))),
                min(self.max_concurrency, limits.defaultHostMaxConcurrency if limits else 4, cap.get("maxConcurrency", 32)),
            )
            outer.changed.clear()
            start = max(self.next_request_at, *(gate.ready_at(self) for gate in gates))
            now = monotonic()
            if start <= now:
                jitter = min(0.25, max(0.0, self.jitter()))
                for gate in gates:
                    gate.jitter = jitter
                    gate.last_start = now
                    gate.in_flight += 1
                    gate.retain(gate.interval() * (1 + jitter))
                self.next_request_at = now + self.spacing
                break
            try:
                async with asyncio.timeout(None if start == float("inf") else start - now):
                    await outer.changed.wait()
            except TimeoutError:
                pass
        try:
            yield gates
        finally:
            for gate in gates:
                gate.in_flight -= 1
            outer.changed.set()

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
            local_fixture = self.allow_localhost and parsed.is_loopback and not (self.egress and self.egress.nodes)
            if address_blocked(parsed) and not local_fixture:
                raise SourceNetworkError("network_address_blocked")
        if parts.scheme == "http" and not self.allow_http:
            if not (self.allow_localhost and all(ipaddress.ip_address(ip).is_loopback for ip in addresses)):
                raise SourceNetworkError("https_required")
        original = httpx.URL(url)
        return original.copy_with(host=addresses[0], fragment=None), original.netloc.decode(), host

    async def verify_credentials(self, url: str) -> tuple[int, str | None]:
        """One authenticated GET, headers only. Never resolve or follow a redirect."""
        if not self.credentials or not self.credentials.shape.matches(url):
            raise SourceNetworkError("credential_scope_mismatch")
        node = self.egress.current if self.egress else None
        private = _private_hop.set(True)
        try:
            async with asyncio.timeout(self.request_timeout):
                pinned, host, tls_name = await self.target(url)
                async with self._host_turn(tls_name, node):
                    if node and not await asyncio.to_thread(self.egress.available, node):
                        raise SourceNetworkError("proxy_unavailable")
                    client = await self._client(node, tls_name, False)
                    await self.credentials.check_hop()
                    headers = self.credentials.headers(url)
                    if not headers:
                        raise SourceNetworkError("credential_scope_mismatch")
                    sni = node["host"] if node and node["scheme"] == "https" else tls_name
                    request = httpx.Request(
                        "GET", pinned, headers={**headers, "Host": host, "User-Agent": "Extrio/1.0"},
                        extensions={"sni_hostname": sni},
                    )
                    response = await client.send(request, stream=True)
                    try:
                        status = response.status_code
                        location = response.headers.get("location") if status in {301, 302, 303, 307, 308} else None
                        if location:
                            value = location.encode()
                            if node:
                                value = self.egress.scrub(node, value)
                            location = self.credentials.scrub(value).decode()
                        return status, location
                    finally:
                        await response.aclose()
        finally:
            _private_hop.reset(private)

    async def fetch(
        self, url: str, *, follow_redirects: bool = True, respect_robots: bool = False, robots: bool = False, anonymous: bool = False,
        post: Post | None = None,
    ) -> SourceResponse:
        remaining = self.budget.max_seconds - (monotonic() - self.started)
        if remaining <= 0:
            raise SourceNetworkError("duration_exceeded")
        try:
            async with asyncio.timeout(remaining):
                async with self.slots:
                    result = await self._fetch(
                        url, follow_redirects=follow_redirects, respect_robots=respect_robots, robots=robots, anonymous=anonymous, post=post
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
        self, url: str, *, follow_redirects: bool, respect_robots: bool = False, robots: bool = False, anonymous: bool = False,
        post: Post | None = None,
    ) -> SourceResponse:
        if post and (robots or anonymous):
            raise SourceNetworkError("invalid_source_request")
        trusted_chain = not (robots or anonymous)
        for _hop in range(self.max_redirects + 1):
            if self._circuit_open:
                raise SourceNetworkError("source_rate_limited")
            if respect_robots:
                await self.check_robots(url, within_slot=True)
            pinned_url, host_header, tls_name = await self.target(url)
            result = await self._hop(url, pinned_url, host_header, tls_name, trusted_chain, robots, post)
            if result.status not in {301, 302, 303, 307, 308}:
                result.trusted_chain = trusted_chain
                return result
            location = result.headers.get("location")
            if not location:
                raise SourceNetworkError("redirect_missing_location")
            next_url = urljoin(url, location)
            if urlsplit(url).scheme == "https" and urlsplit(next_url).scheme != "https":
                upgraded = self.redirect_upgrade_hook(url, next_url) if self.redirect_upgrade_hook else None
                if not upgraded or urlsplit(upgraded).scheme != "https":
                    raise SourceNetworkError("redirect_https_downgrade")
                self.redirect_evidence.append({"url": url, "status": result.status, "location": next_url, "upgradedTo": upgraded})
                next_url = upgraded
            trusted_chain = trusted_chain and origin(url) == origin(next_url)
            await self.target(next_url)
            if not follow_redirects:
                if self.max_redirects == 0:
                    raise SourceNetworkError("redirect_limit_exceeded")
                result.trusted_chain = trusted_chain
                result.headers["location"] = next_url
                return result
            if post:
                if not trusted_chain:
                    raise SourceNetworkError("post_cross_origin_redirect")
                if result.status in {301, 302, 303}:
                    post = None
            url = next_url
        raise SourceNetworkError("redirect_limit_exceeded")

    async def _hop(self, url, pinned_url, host_header, tls_name, trusted_chain, robots, post):
        route = self.egress
        candidates = [None]
        if route and route.nodes:
            candidates = sorted(route.nodes, key=lambda n: n is not route.current)
            candidates = [n for n in candidates if n["state"] in ("healthy", "degraded")][:3]
        for node in candidates:
            async with self._host_turn(tls_name, node) as gates:
                gate = gates[-1]
                if self._circuit_open:
                    raise SourceNetworkError("source_rate_limited")
                if node and not await asyncio.to_thread(route.available, node):
                    continue
                headers = {}
                if self.credentials:
                    await self.credentials.check_hop()
                if trusted_chain and (not self.credentials or self.credentials.shape.matches(url)):
                    headers = {k: v for k, v in self.static_headers.items() if k.lower() in SAFE_HEADERS}
                    if self.credentials:
                        injected = self.credentials.headers(url)
                        reserved = {name.lower().replace("_", "-") for name in injected}
                        if reserved.intersection({k.lower() for k in headers}) or (post and "content-type" in reserved):
                            raise SourceNetworkError("reserved_credential_header")
                        headers.update(injected)
                token = _private_hop.set(bool(self.credentials or node or post or headers or urlsplit(url).query))
                try:
                    async with asyncio.timeout(self.request_timeout):
                        started = monotonic()
                        result = await self._request(url, pinned_url, host_header, tls_name, headers, robots, node, post)
                        elapsed = monotonic() - started
                except TimeoutError:
                    raise SourceNetworkError("source_request_timed_out") from None
                except (httpx.ProxyError, httpx.ConnectTimeout, httpx.ConnectError, SOCKSError) as exc:
                    if not node:
                        raise
                    if isinstance(exc, httpx.ConnectError) and _tls_failure(exc):
                        raise SourceNetworkError("source_connection_failed") from None
                    await route.record(node, "PROXY_TRANSPORT_FAILED")
                    continue
                except (httpx.HTTPError, NetworkError):
                    if not node:
                        raise
                    raise SourceNetworkError("source_connection_failed") from None
                finally:
                    _private_hop.reset(token)
                hint = retry_after_seconds(result.headers.get("retry-after"))
                if hint is not None:
                    self.retry_after = max(self.retry_after or 0, hint)
                for current in gates:
                    current.observe(result.status, elapsed, hint)
                short_429 = result.status == 429 and hint is not None and hint <= ADAPTIVE_INTERVAL_LIMIT
                if short_429:
                    gate.defer(hint)
                if node:
                    await route.record(node)
                if short_429:
                    # Keep the response for evidence without permanently blocking this Run.
                    if not self._circuit_open:
                        self.rate_limit_response = result
                    raise SourceNetworkError("source_rate_limited")
                denied = (
                    result.status == 429
                    or (result.status == 403 and not robots)
                    or (result.status == 200 and _access_challenge(result.body))
                )
                if denied:
                    delay = gate.blocked(hint)
                    self.retry_after = max(self.retry_after or 0, delay)
                    if result.status == 403 and self.credentials:
                        self.credentials.probe(403)
                    if result.status in (429, 200):
                        self._circuit_open = True
                        self.rate_limit_response = result
                        raise SourceNetworkError("source_rate_limited")
                else:
                    gate.backoff = 30
                return result
        raise SourceNetworkError("proxy_transport_failed")

    async def _request(self, url, pinned_url, host_header, tls_name, headers, robots, node, post):
        peer = (tls_name, pinned_url.port)
        compatibility = pinned_url.scheme == "https" and peer in self._tls_compatibility
        options = dict(headers=headers, robots=robots, node=node)
        if post:
            options["post"] = post
        try:
            return await self._request_once(url, pinned_url, host_header, tls_name, compatibility=compatibility, **options)
        except httpx.ConnectError as exc:
            if compatibility or pinned_url.scheme != "https" or not _tls_failure(exc, "BAD_ECPOINT"):
                raise
        # Some legacy TLS peers mishandle OpenSSL's default group offer. Retry
        # only that handshake failure, retaining CA/hostname checks and pinning.
        result = await self._request_once(url, pinned_url, host_header, tls_name, compatibility=True, **options)
        self._tls_compatibility.add(peer)
        return result

    async def _client(self, node, tls_name, compatibility):
        # IP-pinned origins can share an address but not a TLS identity.
        key = (node["id"] if node else None, tls_name, compatibility)
        async with self._client_lock:
            if self.closed:
                raise SourceNetworkError("source_network_closed")
            if key not in self.clients:
                proxy = None
                if node:
                    proxy = await asyncio.to_thread(self.egress.proxy, node)
                    if self.closed:
                        raise SourceNetworkError("source_network_closed")
                if node and node["scheme"] in ("http", "https"):
                    verify = tunnel_context(tls_name, compatibility=compatibility)
                else:
                    verify = origin_context(compatibility=True) if compatibility else True
                self.clients[key] = httpx.AsyncClient(
                    transport=self.transport,
                    proxy=None if self.transport else proxy,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=self.request_timeout,
                    verify=verify,
                )
            return self.clients[key]

    async def _request_once(self, url, pinned_url, host_header, tls_name, *, headers, robots, node, compatibility, post=None):
        if self._circuit_open:
            raise SourceNetworkError("source_rate_limited")
        if self.budget.max_requests is not None and self.requests_used >= self.budget.max_requests:
            raise SourceNetworkError("source_request_budget_exceeded")
        self.requests_used += 1
        client = await self._client(node, tls_name, compatibility)
        # send(Request) bypasses the client's cookie jar on every request.
        sni = node["host"] if node and node["scheme"] == "https" else tls_name
        if post:
            headers = {**headers, "Content-Type": post.content_type}
        request = httpx.Request(
            "POST" if post else "GET",
            pinned_url,
            content=post.content if post else None,
            headers={**headers, "Host": host_header, "User-Agent": "Extrio/1.0", "Accept-Encoding": "identity"},
            extensions={"sni_hostname": sni},
        )
        response = await client.send(request, stream=True)
        try:
            client.cookies.clear()
            if node and response.status_code == 407:
                raise httpx.ProxyError("proxy_authentication_failed")
            headers = {k: v for k, v in response.headers.items() if k != "set-cookie" and not k.startswith("proxy-")}
            if node:
                scrub = self.egress.scrub
                headers = {k: scrub(node, v.encode()).decode() for k, v in headers.items() if scrub(node, k.encode()) == k.encode()}
            if self.credentials:
                if not robots and response.status_code != 403:
                    location = headers.get("location") if response.status_code in {301, 302, 303, 307, 308} else None
                    self.credentials.probe(response.status_code, urljoin(url, location) if location else None)
                headers = {
                    k: self.credentials.scrub(v.encode()).decode()
                    for k, v in headers.items()
                    if self.credentials.scrub(k.encode()) == k.encode()
                }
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
            stream = response.aiter_bytes(chunk_size=64 * 1024) if response.is_stream_consumed else response.aiter_raw(chunk_size=64 * 1024)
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
            if node:
                body = self.egress.scrub(node, body)
            result = SourceResponse(url, response.status_code, headers, self.credentials.scrub(body) if self.credentials else body)
        finally:
            await response.aclose()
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
