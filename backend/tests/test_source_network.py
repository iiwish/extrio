import asyncio
import gzip
import socket
import ssl
import time
from pathlib import Path

import httpx
import pytest

from extrio.source_network import FetchBudget, SourceNetwork, SourceNetworkError


def tls_connect_error(reason):
    cause = ssl.SSLError(1, reason)
    cause.reason = reason
    error = httpx.ConnectError("TLS handshake failed")
    error.__cause__ = cause
    return error


@pytest.mark.asyncio
@pytest.mark.parametrize("minimum", [ssl.TLSVersion.MINIMUM_SUPPORTED, ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3])
async def test_bad_ecpoint_retries_once_with_verified_tls_and_same_pinned_target(public_dns, monkeypatch, minimum):
    clients = []
    requests = []
    original_client = httpx.AsyncClient
    original_context = httpx.create_ssl_context

    def ssl_context(**kwargs):
        context = original_context(**kwargs)
        context.minimum_version = minimum
        return context

    def client(**kwargs):
        clients.append(kwargs)
        return original_client(**kwargs)

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            raise tls_connect_error("BAD_ECPOINT")
        return httpx.Response(200, text="notice")

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(httpx, "create_ssl_context", ssl_context)
    network = SourceNetwork({"example.test", "other.test"}, transport=httpx.MockTransport(respond))
    assert (await network.fetch("https://example.test/list")).body == b"notice"
    assert len(clients) == len(requests) == 2
    assert clients[0].get("verify", True) is True
    context = clients[1]["verify"]
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.minimum_version >= max(minimum, ssl.TLSVersion.TLSv1_2)
    assert context.cert_store_stats()["x509_ca"] > 0
    for options, request in zip(clients, requests, strict=True):
        assert options["trust_env"] is False
        assert options["follow_redirects"] is False
        assert request.url == httpx.URL("https://93.184.216.34/list")
        assert request.headers["host"] == "example.test"
        assert request.extensions["sni_hostname"] == "example.test"
    await network.fetch("https://example.test/next")
    assert len(clients) == 2
    assert clients[1]["verify"] is context
    await network.fetch("https://other.test/")
    assert clients[-1]["verify"] is True
    fresh_network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    await fresh_network.fetch("https://example.test/")
    assert clients[-1]["verify"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["CERTIFICATE_VERIFY_FAILED", "WRONG_VERSION_NUMBER", "connection refused"])
async def test_other_connection_errors_do_not_trigger_tls_compatibility(reason, public_dns):
    calls = []

    def respond(request):
        calls.append(request)
        raise tls_connect_error(reason)

    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    with pytest.raises(SourceNetworkError, match="source_connection_failed"):
        await network.fetch("https://example.test/")
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("second_reason", ["BAD_ECPOINT", "CERTIFICATE_VERIFY_FAILED"])
async def test_tls_compatibility_failure_is_bounded(public_dns, second_reason):
    calls = []

    def respond(request):
        calls.append(request)
        raise tls_connect_error("BAD_ECPOINT" if len(calls) == 1 else second_reason)

    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    with pytest.raises(SourceNetworkError, match="source_connection_failed"):
        await network.fetch("https://example.test/")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_tls_compatibility_retry_keeps_request_timeout(public_dns):
    calls = []

    async def respond(request):
        calls.append(request)
        if len(calls) == 1:
            raise tls_connect_error("BAD_ECPOINT")
        await asyncio.sleep(0.2)
        return httpx.Response(200)

    network = SourceNetwork({"example.test"}, request_timeout=0.05, transport=httpx.MockTransport(respond))
    with pytest.raises(SourceNetworkError, match="source_request_timed_out"):
        await network.fetch("https://example.test/")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_declared_redirect_limit_and_request_timeout(public_dns):
    calls = []
    network = SourceNetwork(
        {"example.test"},
        max_redirects=0,
        transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(302, headers={"location": "/next"})),
    )
    with pytest.raises(SourceNetworkError, match="redirect_limit_exceeded"):
        await network.fetch("https://example.test/start")
    assert len(calls) == 1

    async def slow(_request):
        await asyncio.sleep(0.2)
        return httpx.Response(200)

    network = SourceNetwork({"example.test"}, request_timeout=0.01, transport=httpx.MockTransport(slow))
    with pytest.raises(SourceNetworkError, match="source_request_timed_out"):
        await network.fetch("https://example.test/start")


@pytest.mark.asyncio
async def test_declared_request_rate_and_concurrency_are_upper_bounds(public_dns):
    active = maximum = 0
    starts = []

    async def respond(_request):
        nonlocal active, maximum
        starts.append(time.monotonic())
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0.04)
        active -= 1
        return httpx.Response(200)

    network = SourceNetwork({"example.test"}, max_concurrency=1, requests_per_second=10, transport=httpx.MockTransport(respond))
    await asyncio.gather(*(network.fetch(f"https://example.test/{index}") for index in range(3)))
    assert maximum == 1
    assert all(b - a >= 0.09 for a, b in zip(starts, starts[1:], strict=False))


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 443))])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://169.254.169.254/", "https://other.test/", "file:///etc/passwd", "https://u:p@example.test/"]
)
async def test_forbidden_targets_never_reach_transport(url, public_dns):
    sent = []
    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(lambda r: sent.append(r)))
    with pytest.raises(SourceNetworkError):
        await network.fetch(url)
    assert sent == []


@pytest.mark.asyncio
async def test_dns_private_or_mixed_answer_is_rejected(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", (ip, 443)) for ip in ["93.184.216.34", "10.0.0.1"]])
    network = SourceNetwork({"example.test"})
    with pytest.raises(SourceNetworkError, match="network_address_blocked"):
        await network.fetch("https://example.test/")


@pytest.mark.asyncio
async def test_validated_address_is_pinned_with_original_host_and_tls_name(public_dns):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(200, text="hello")

    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    result = await network.fetch("https://example.test/a")
    assert result.body == b"hello"
    assert sent[0].url.host == "93.184.216.34"
    assert sent[0].headers["host"] == "example.test"
    assert sent[0].extensions["sni_hostname"] == "example.test"


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["https://other.test/", "http://example.test/downgrade", "http://169.254.169.254/latest"])
async def test_redirect_rechecks_boundary_before_second_request(location, public_dns):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(302, headers={"location": location})

    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    with pytest.raises(SourceNetworkError):
        await network.fetch("https://example.test/")
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_total_decoded_bytes_count_across_pages(public_dns):
    network = SourceNetwork(
        {"example.test"},
        budget=FetchBudget(max_total_bytes=7),
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"1234")),
    )
    await network.fetch("https://example.test/a")
    with pytest.raises(SourceNetworkError, match="total_bytes_exceeded"):
        await network.fetch("https://example.test/b")


@pytest.mark.asyncio
async def test_robots_disallow_is_enforced_with_same_guard(public_dns):
    network = SourceNetwork(
        {"example.test"}, transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="User-agent: *\nDisallow: /private"))
    )
    with pytest.raises(SourceNetworkError, match="robots_disallowed"):
        await network.check_robots("https://example.test/private")


@pytest.mark.asyncio
async def test_redirect_to_robots_disallowed_path_is_not_fetched(public_dns):
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        return httpx.Response(302, headers={"location": "/private"})

    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    with pytest.raises(SourceNetworkError, match="robots_disallowed"):
        await network.fetch("https://example.test/public", respect_robots=True)
    assert "/private" not in paths


@pytest.mark.asyncio
async def test_loopback_requires_explicit_development_opt_in():
    network = SourceNetwork(
        {"127.0.0.1"}, allow_localhost=True, transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="fixture"))
    )
    assert (await network.fetch("http://127.0.0.1:8080/")).body == b"fixture"


@pytest.mark.asyncio
async def test_public_http_can_be_disabled(public_dns):
    network = SourceNetwork({"example.test"}, allow_http=False)
    with pytest.raises(SourceNetworkError, match="https_required"):
        await network.fetch("http://example.test/")


@pytest.mark.asyncio
async def test_gzip_response_is_decoded_with_bounded_output(public_dns):
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield gzip.compress(b"notice" * 2000)

    def respond(_request):
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=Body())

    network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
    assert (await network.fetch("https://example.test/")).body == b"notice" * 2000
    network = SourceNetwork({"example.test"}, budget=FetchBudget(max_page_bytes=100), transport=httpx.MockTransport(respond))
    with pytest.raises(SourceNetworkError, match="page_bytes_exceeded"):
        await network.fetch("https://example.test/")


def _recording_transport(starts, *, delay=0.0, active=None):
    async def respond(request):
        starts.append((request.headers["host"], time.monotonic()))
        if active is not None:
            active[request.headers["host"]] = active.get(request.headers["host"], 0) + 1
            active["max"] = max(active.get("max", 0), active[request.headers["host"]])
        await asyncio.sleep(delay)
        if active is not None:
            active[request.headers["host"]] -= 1
        return httpx.Response(200)

    return httpx.MockTransport(respond)


@pytest.mark.asyncio
async def test_concurrent_runs_share_the_strictest_rate_for_one_host(public_dns):
    starts = []
    transport = _recording_transport(starts)
    strict = SourceNetwork({"example.test"}, requests_per_second=5, transport=transport)
    relaxed = SourceNetwork({"example.test"}, requests_per_second=100, transport=transport)

    async def crawl(network, prefix):
        for index in range(4):
            await network.fetch(f"https://example.test/{prefix}/{index}")

    async with strict, relaxed:
        await asyncio.gather(crawl(strict, "a"), crawl(relaxed, "b"))
    times = sorted(at for _, at in starts)
    assert len(times) == 8
    # Spacing is reserved start-to-start; allow for client setup jitter.
    assert all(b - a >= 0.15 for a, b in zip(times, times[1:], strict=False))


@pytest.mark.asyncio
async def test_concurrent_runs_share_the_smallest_concurrency_for_one_host(public_dns):
    starts = []
    active = {}
    transport = _recording_transport(starts, delay=0.03, active=active)
    narrow = SourceNetwork({"example.test"}, max_concurrency=1, transport=transport)
    wide = SourceNetwork({"example.test"}, max_concurrency=4, transport=transport)
    # The narrow Run registers first so the wide Run's burst is capped.
    async with narrow, wide:
        await narrow.fetch("https://example.test/warmup")
        await asyncio.gather(*(wide.fetch(f"https://example.test/w/{i}") for i in range(4)), narrow.fetch("https://example.test/n"))
    assert active["max"] == 1


@pytest.mark.asyncio
async def test_host_gate_policy_is_released_when_a_run_closes(public_dns):
    starts = []
    transport = _recording_transport(starts)
    async with SourceNetwork({"example.test"}, requests_per_second=2, transport=transport) as strict:
        await strict.fetch("https://example.test/strict")
    relaxed = SourceNetwork({"example.test"}, transport=transport)
    began = time.monotonic()
    await asyncio.gather(*(relaxed.fetch(f"https://example.test/{index}") for index in range(3)))
    relaxed.close()
    # Include the previous start. Three more at 4 RPS take 0.75s vs 1.5s under the stale policy.
    assert 0.65 <= time.monotonic() - began < 1.2


@pytest.mark.asyncio
async def test_concurrent_runs_on_different_hosts_do_not_throttle_each_other(public_dns):
    starts = []
    transport = _recording_transport(starts)
    slow = SourceNetwork({"slow.test"}, requests_per_second=1, transport=transport)
    fast = SourceNetwork({"fast.test"}, transport=transport)

    async def crawl(network, host, count):
        for index in range(count):
            await network.fetch(f"https://{host}/{index}")

    async with slow, fast:
        began = time.monotonic()
        slow_task = asyncio.create_task(crawl(slow, "slow.test", 2))
        await crawl(fast, "fast.test", 3)
        fast_elapsed = time.monotonic() - began
        await slow_task
    assert 0.45 <= fast_elapsed < 0.9
    slow_times = [at for host, at in starts if host == "slow.test"]
    assert slow_times[1] - slow_times[0] >= 0.9


@pytest.mark.asyncio
async def test_unpaced_run_is_not_delayed_on_other_hosts_by_a_busy_host(public_dns):
    starts = []
    transport = _recording_transport(starts)
    strict = SourceNetwork({"busy.test"}, requests_per_second=1, transport=transport)
    mixed = SourceNetwork({"busy.test", "free.test"}, transport=transport)
    async with strict, mixed:
        await strict.fetch("https://busy.test/first")
        busy = asyncio.create_task(mixed.fetch("https://busy.test/second"))
        await asyncio.sleep(0)
        began = time.monotonic()
        await mixed.fetch("https://free.test/")
        assert time.monotonic() - began < 0.5
        await busy


@pytest.mark.asyncio
async def test_concurrent_runtime_fetches_keep_private_request_queues(public_dns):
    from extrio.runtime import CrawleeRuntime, _network

    async def respond(request):
        # Staggered latency so concurrent crawls interleave their queue reads.
        await asyncio.sleep(0.01 + (sum(request.url.path.encode()) % 7) / 100)
        return httpx.Response(200, text=f"page {request.url.path}")

    async def fetch(prefix):
        network = SourceNetwork({"example.test"}, transport=httpx.MockTransport(respond))
        token = _network.set(network)
        mismatches = []
        try:
            for round_index in range(4):
                urls = [f"https://example.test/{prefix}/{round_index}"]
                pages = await CrawleeRuntime(Path("unused"))._fetch_many(urls)
                if set(pages) != set(urls):
                    mismatches.append((urls, sorted(pages)))
        finally:
            _network.reset(token)
            network.close()
        return mismatches

    results = await asyncio.gather(*(fetch(prefix) for prefix in "abcd"))
    assert results == [[], [], [], []]


@pytest.mark.asyncio
async def test_concurrent_runtime_crawls_share_host_pacing(public_dns):
    from extrio.runtime import CrawleeRuntime, _network

    starts = []
    transport = _recording_transport(starts)

    async def crawl(prefix, rps):
        network = SourceNetwork({"example.test"}, requests_per_second=rps, transport=transport)
        token = _network.set(network)
        try:
            await CrawleeRuntime(Path("unused"))._fetch_many([f"https://example.test/{prefix}/{index}" for index in range(3)])
        finally:
            _network.reset(token)
            network.close()

    await asyncio.gather(crawl("a", 5), crawl("b", 5))
    times = sorted(at for _, at in starts)
    assert len(times) >= 6
    assert all(b - a >= 0.15 for a, b in zip(times, times[1:], strict=False))


async def test_close_rejects_waiting_direct_clients_and_drains_cache_once():
    network = SourceNetwork({"example.test", "other.test"})
    cached = await network._client(None, "example.test", False)
    async with network._client_lock:
        waiters = [asyncio.create_task(network._client(None, name, False)) for name in ("example.test", "other.test")]
        await asyncio.sleep(0)
        closing = network.close()
        await asyncio.sleep(0)
        assert closing is network.close() and not closing.done()
        assert not cached.is_closed
    for waiter in waiters:
        with pytest.raises(SourceNetworkError, match="source_network_closed"):
            await waiter
    await asyncio.gather(network.aclose(), network.aclose())
    assert cached.is_closed and not network.clients


async def test_close_wakes_host_waiter_without_reopening_gate():
    network = SourceNetwork({"127.0.0.1"}, max_concurrency=1)

    async def wait_for_slot():
        async with network._host_turn("127.0.0.1"):
            pytest.fail("a closed network started another request")

    async with network._host_turn("127.0.0.1"):
        waiter = asyncio.create_task(wait_for_slot())
        await asyncio.sleep(0)
        assert not waiter.done()
        network.close()
        with pytest.raises(SourceNetworkError, match="source_network_closed"):
            await asyncio.wait_for(waiter, 1)
    with pytest.raises(SourceNetworkError, match="source_network_closed"):
        await wait_for_slot()


async def test_retry_after_survives_run_close_then_expires():
    requests = []

    def respond(request):
        requests.append(request.url.host)
        return httpx.Response(429, headers={"Retry-After": "1"}) if len(requests) == 1 else httpx.Response(200)

    def run():
        return SourceNetwork({"127.0.0.1", "127.0.0.2"}, allow_localhost=True, transport=httpx.MockTransport(respond))

    async with run() as first:
        with pytest.raises(SourceNetworkError, match="source_rate_limited"):
            await first.fetch("http://127.0.0.1/a")
    async with run() as second:
        with pytest.raises(SourceNetworkError, match="source_rate_limited"):
            await second.fetch("http://127.0.0.1/b")
        assert second.retry_after == 1 and second.requests_used == 0
        await second.fetch("http://127.0.0.2/doc")
        await asyncio.sleep(1.05)
        await second.fetch("http://127.0.0.1/c")
    assert requests == ["127.0.0.1", "127.0.0.2", "127.0.0.1"]


async def test_host_gate_caps_memory_cooldown_without_shortening_recovery_hint():
    transport = httpx.MockTransport(lambda _: httpx.Response(429, headers={"Retry-After": "86400"}))
    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, transport=transport) as network:
        with pytest.raises(SourceNetworkError, match="source_rate_limited"):
            await network.fetch("http://127.0.0.1/a")
        assert network.retry_after == 86400
        remaining = network.host_gates["127.0.0.1"].cooldown.when() - asyncio.get_running_loop().time()
        assert 3599 < remaining <= 3600


async def test_gate_jitter_and_adaptive_intervals_are_bounded_and_recover():
    samples = []
    async with SourceNetwork({"example.test"}, jitter=lambda: samples.append(True) or 0.2) as network:
        node = {"id": "route", "default_rps_per_egress": 2, "max_concurrency_per_egress": 4}
        async with network._host_turn("example.test", node):
            pass
        for gate, baseline in [(network.host_gates["example.test"], 0.25), (network.egress_gates[("example.test", "route")], 0.5)]:
            assert gate.ready_at(network) == pytest.approx(gate.last_start + baseline * 1.2, abs=1e-6)
            gate.observe(200, 3.1, None)
            assert gate.interval() == 2 * baseline
            for _ in range(4):
                gate.observe(200, 0.1, None)
            assert gate.interval() == 2 * baseline
            gate.observe(200, 0.1, None)
            assert gate.interval() == baseline * 1.5
            for _ in range(5):
                gate.observe(200, 0.1, None)
            assert gate.interval() == baseline
            for _ in range(20):
                gate.observe(503, 0.1, None)
            assert gate.interval() == 15
        assert len(samples) == 1


@pytest.mark.parametrize("hint", [15, 16])
async def test_503_deadline_survives_run_close_without_hard_cooldown(monkeypatch, hint):
    now = 100.0
    monkeypatch.setattr("extrio.source_network.monotonic", lambda: now)
    responses = iter([httpx.Response(503, headers={"Retry-After": str(hint)}), httpx.Response(200)])
    host = "127.0.0.1"
    url = f"http://{host}/"

    def network():
        return SourceNetwork({host}, allow_localhost=True, transport=httpx.MockTransport(lambda _: next(responses)))

    async with network() as first:
        assert (await first.fetch(url)).status == 503
        gate = first.host_gates[host]
        gate.observe(503, 0.1, 1)
        assert gate.ready_at(first) == now + hint and not gate.cooldown
    now += hint
    async with network() as second:
        assert (await second.fetch(url)).status == 200
        assert second.host_gates[host] is gate


async def test_adaptive_pacing_and_recovery_streak_survive_run_close_until_idle():
    host = "example.test"
    node = {"id": "route", "default_rps_per_egress": 4, "max_concurrency_per_egress": 4}
    async with SourceNetwork({host}, jitter=lambda: 0) as first:
        async with first._host_turn(host, node) as gates:
            for gate in gates:
                deadline = gate.retention.when()
                gate.observe(503, 0.1, None)
                assert gate.retention.when() > deadline
                for _ in range(4):
                    gate.observe(200, 0.1, None)
    async with SourceNetwork({host}, jitter=lambda: 0) as second:
        async with second._host_turn(host, node) as reused:
            assert reused == gates
            for gate in reused:
                assert gate.interval() == 0.5 and gate.successes == 4
                gate.observe(200, 0.1, None)
                assert gate.interval() == 0.375 and gate.successes == 0
                gate.observe(200, 0.1, None)
                gate.retention.cancel()
                gate._forget()
                assert gate.interval() == 0.25 and gate.successes == 0


async def test_slow_and_recoverable_responses_feed_host_gate(monkeypatch):
    from extrio import source_network

    now = [100.0]
    monkeypatch.setattr(source_network, "monotonic", lambda: now[0])
    statuses = iter([200, 503, 429, 200])

    def respond(_):
        status = next(statuses)
        now[0] += 3.1 if status == 200 else 0.1
        return httpx.Response(status, headers={"retry-after": "0"} if status == 429 else {})

    url = "http://127.0.0.1/"
    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, jitter=lambda: 0, transport=httpx.MockTransport(respond)) as net:
        assert (await net.fetch(url)).status == 200
        gate = net.host_gates["127.0.0.1"]
        assert gate.interval() == 0.5
        assert (await net.fetch(url)).status == 503
        assert gate.interval() == 1
        now[0] += 1
        with pytest.raises(SourceNetworkError, match="source_rate_limited"):
            await net.fetch(url)
        assert gate.interval() == 2 and net.requests_used == 3
        assert net.rate_limit_response.status == 429
        now[0] += 2
        assert (await net.fetch(url)).status == 200
