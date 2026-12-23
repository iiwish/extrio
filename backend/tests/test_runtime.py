import asyncio
import json
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from crawlee import service_locator

from extrio.config import Settings
from extrio.runtime import CrawleeRuntime, _network
from extrio.source_network import SourceNetwork


@pytest.fixture(autouse=True)
def allow_fixture_loopback(monkeypatch):
    monkeypatch.setattr("extrio.runtime.get_settings", lambda: Settings(allow_http_localhost=True))


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        content_type = 'text/html; charset=utf-8'
        if self.path.startswith('/json-list'):
            page = int(parse_qs(urlsplit(self.path).query).get('page', ['1'])[0])
            body = json.dumps({'rows': [{'id': page, 'title': 'A', 'date': '2026-08-30'}]})
            content_type = 'application/json; charset=utf-8'
        elif self.path.startswith("/window-list"):
            page = int(parse_qs(urlsplit(self.path).query).get("page", ["1"])[0])
            rows = {
                1: [("new-a", "2026-08-30"), ("new-b", "2026-08-29")],
                2: [("old-a", "2026-07-02"), ("old-b", "2026-07-01")],
                3: [("old-c", "2026-06-30"), ("old-d", "2026-06-29")],
            }[page]
            items = "".join(
                f'<li><a class="notice-title" href="/window-detail/{code}">{code}</a><time datetime="{published}">{published}</time></li>'
                for code, published in rows
            )
            next_link = f'<a class="pagination-next" href="/window-list?page={page + 1}">Next</a>' if page < 3 else ""
            body = f'<ul class="notice-list">{items}</ul>{next_link}'
        elif self.path.startswith("/window-detail/"):
            code = self.path.rsplit("/", 1)[-1]
            published = {"new-a": "2026-08-30", "new-b": "2026-08-29"}.get(code, "2026-07-01")
            body = (
                f'<h1 class="notice-title">{code}</h1><div class="meta"><span data-field="buyer">B</span>'
                f'<time datetime="{published}"></time></div><div class="notice-budget"><span class="amount">100</span></div>'
            )
        elif self.path.startswith("/static/index"):
            page = 2 if self.path.endswith("index_2.html") else 1
            next_link = (
                '<a class="pagination-next" href="###" onclick="location.href=encodeURI(\'index_2.html\');">Next</a>'
                if page == 1 else '<a class="pagination-next" aria-disabled="true" href="###">Next</a>'
            )
            body = (
                f'<ul class="notice-list"><li><a class="notice-title" href="/detail?i={page}">A</a>'
                '<time datetime="2026-08-30T00:00:00Z"></time></li></ul>' + next_link
            )
        elif self.path.startswith("/cross-list"):
            port = self.server.server_address[1]
            body = (
                '<ul class="notice-list"><li><a class="notice-title" href="/detail">A</a></li></ul>'
                f'<a class="pagination-next" href="http://localhost:{port}/cross-list?page=2">Next</a>'
            )
        elif self.path.startswith("/spec-list"):
            body = '<main><article class="entry"><a class="go" href="/spec-detail">A</a></article></main>'
        elif self.path.startswith("/page-list"):
            page = int(parse_qs(urlsplit(self.path).query).get("p", ["1"])[0])
            body = (
                f'<main><article class="entry"><a class="go" href="/page-detail/{page}">A{page}</a></article></main>'
                if page <= 2
                else "<main></main>"
            )
        elif self.path.startswith("/page-detail/"):
            page = self.path.rsplit("/", 1)[-1]
            body = (
                f'<h2 class="headline">Page {page}</h2><div class="purchaser">Buyer {page}</div>'
                '<time class="pubdate" datetime="2026-08-30T00:00:00Z"></time><span class="value">200</span>'
            )
        elif self.path.startswith("/spec-detail"):
            body = (
                '<h2 class="headline">Spec A</h2><div class="purchaser">Spec B</div>'
                '<time class="pubdate" datetime="2026-08-30T00:00:00Z"></time><span class="value">200</span>'
            )
        elif self.path.startswith("/list"):
            body = (
                '<ul class="notice-list"><li><a class="notice-title" href="/detail">A</a>'
                '<time datetime="2026-08-30T00:00:00Z"></time></li></ul>'
            )
        elif self.path.startswith("/shell"):
            body = '<iframe src="/detail"></iframe>'
        else:
            body = (
                '<h1 class="notice-title">A</h1><div class="meta"><span data-field="buyer">B</span>'
                '<span data-field="region">北京</span><time datetime="2026-08-30T00:00:00Z"></time></div>'
                '<p class="notice-budget"><span class="amount">100</span></p>'
            )
        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format: str, *args: object) -> None:
        return


@contextmanager
def fixture_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


def runtime_spec(entrypoint: str, *, mode: str) -> dict:
    fields = {
        "title": {
            "selector": "css:h1.notice-title::text",
            "required": True,
            "multipleMatchPolicy": "error",
            "transforms": ["trim", "collapse_whitespace"],
        },
        "buyer": {
            "selector": 'css:.meta [data-field="buyer"]::text',
            "required": True,
            "multipleMatchPolicy": "error",
            "transforms": ["trim"],
        },
        "publishedAt": {
            "selector": "css:time[datetime]::attr(datetime)",
            "required": True,
            "multipleMatchPolicy": "error",
            "transforms": ["trim"],
        },
        "budget": {
            "selector": "css:.notice-budget .amount::text",
            "required": False,
            "multipleMatchPolicy": "first",
            "transforms": ["trim"],
        },
    }
    collect = {
        "list": {
            "itemsSelector": "css:.notice-list > li" if mode == "list_detail" else "css:body",
            "fields": (
                {
                    "listTitle": {
                        "selector": "css:a.notice-title::text",
                        "required": True,
                        "multipleMatchPolicy": "error",
                        "transforms": ["trim", "collapse_whitespace"],
                    },
                    "listPublishedAt": {
                        "selector": "css:time::attr(datetime)",
                        "required": True,
                        "multipleMatchPolicy": "error",
                        "transforms": ["trim"],
                    },
                    "detailUrl": {
                        "selector": "css:a.notice-title::attr(href)",
                        "required": True,
                        "multipleMatchPolicy": "error",
                        "transforms": ["trim", "absolute_url"],
                    }
                }
                if mode == "list_detail"
                else fields
            ),
            "pagination": (
                {"type": "next_link", "selector": "css:a.pagination-next", "maxPages": 2, "allowCrossHost": False}
                if mode == "list_detail"
                else {"type": "none"}
            ),
        },
        "budget": {"maxPages": 2, "maxItems": 100},
    }
    if mode == "list_detail":
        collect["detail"] = {"fields": fields}
    return {
        "sourceContext": {"entrypoints": [entrypoint], "allowedHosts": ["127.0.0.1"]},
        "collect": collect,
        "sourceRevisionRef": {"sourceRevisionId": "source_revision_1"},
    }


@pytest.mark.asyncio
async def test_initial_window_stops_after_two_old_pages_and_skips_old_details(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        spec = runtime_spec(f"{origin}/window-list?page=1", mode="list_detail")
        spec["collect"]["list"]["pagination"]["maxPages"] = 10
        spec["collect"]["budget"]["maxPages"] = 10
        collector = {
            "id": "collector_window",
            "name": "Window",
            "sourceUrl": f"{origin}/window-list?page=1",
            "sourceHost": "127.0.0.1",
            "collectionVersion": "v1",
            "collectionPolicy": {
                "id": "policy_window_v1",
                "initialWindowDays": 30,
                "lookbackDays": 3,
                "consecutiveOlderPages": 2,
                "maxPages": 10,
                "maxItems": 100,
                "timezone": "Asia/Shanghai",
            },
            "candidate": {"mode": "list_detail", "gatherSpec": spec},
        }
        result = await CrawleeRuntime(tmp_path / "artifacts").run(
            collector,
            {
                "id": "run_window",
                "ruleVersion": "rule_v1",
                "executionMode": "initial",
                "windowStart": "2026-08-01",
                "checkpointBefore": None,
            },
            progress,
        )

    assert result.pagination_stop_reason == "time_window_reached"
    assert result.metrics["listPagesFetched"] == 3
    assert result.metrics["recordsOutsideWindow"] == 4
    assert result.metrics["detailPagesFetched"] == 2
    assert [item["title"] for item in result.items] == ["new-a", "new-b"]
    assert result.watermark_candidate == "2026-08-30"


@pytest.mark.asyncio
async def test_repeated_runs_do_not_reuse_crawlee_request_queue(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        collector = {
            "id": "collector_repeat",
            "name": "Repeat",
            "sourceUrl": f"{origin}/list",
            "sourceHost": "127.0.0.1",
            "collectionVersion": "v1",
            "candidate": {
                "mode": "list_detail",
                "pagination": {"type": "next_link", "maxPages": 2},
                "gatherSpec": runtime_spec(f"{origin}/list", mode="list_detail"),
            },
        }
        runtime = CrawleeRuntime(tmp_path / "artifacts")
        first = await runtime.run(collector, {"id": "run_first", "ruleVersion": "rule_v1"}, progress)
        second = await runtime.run(collector, {"id": "run_second", "ruleVersion": "rule_v1"}, progress)
    assert [item["decision"] for item in first.items] == ["accepted"]
    assert [item["decision"] for item in second.items] == ["accepted"]


@pytest.mark.asyncio
async def test_detail_can_use_declared_http_transport_after_browser_list(tmp_path, monkeypatch):
    url = 'https://example.com/list'
    spec = runtime_spec(url, mode='list_detail')
    spec['sourceContext']['allowedHosts'] = ['example.com']
    spec['sourceContext']['transport'] = 'browser'
    spec['collect']['detail']['transport'] = 'http'
    calls = []
    runtime = CrawleeRuntime(tmp_path)

    async def fetch(urls, transport='http', browser_policy=None):
        calls.append(transport)
        if urls == [url]:
            return {url: '<ul class="notice-list"><li><a class="notice-title" href="/detail">A</a>'
                    '<time datetime="2026-08-30"></time></li></ul>'}
        return {urls[0]: '<h1 class="notice-title">A</h1><div class="meta"><span data-field="buyer">B</span>'
                '<time datetime="2026-08-30"></time></div>'}

    async def progress(*_args):
        pass

    monkeypatch.setattr(runtime, '_fetch_many', fetch)
    collector = {'id': 'collector_mixed', 'name': 'Mixed', 'sourceHost': 'example.com', 'sourceUrl': url,
                 'collectionVersion': 'v1', 'candidate': {'mode': 'list_detail', 'gatherSpec': spec}}
    result = await runtime.run(collector, {'id': 'run_mixed', 'ruleVersion': 'rule_v1'}, progress)
    assert calls == ['browser', 'http']
    assert result.items[0]['decision'] == 'accepted'


@pytest.mark.asyncio
async def test_json_numeric_id_query_pagination_preserves_three_distinct_source_responses(tmp_path):
    async def progress(*_args):
        pass

    with fixture_server() as origin:
        url = origin + '/json-list?page=1'
        spec = runtime_spec(url, mode='list_detail')
        spec['collect']['list'].update(
            responseType='json', itemsSelector='jsonpath:$.rows[*]', fields={
                'listTitle': {'selector': 'jsonpath:$.title'},
                'listPublishedAt': {'selector': 'jsonpath:$.date'},
                'detailUrl': {'selector': 'jsonpath:$.id', 'transforms': [{'type': 'url_path', 'prefix': '/detail/'}]},
            }, pagination={'type': 'page', 'parameter': 'page', 'start': 1, 'step': 1, 'maxPages': 3, 'stopWhenNoItems': True},
        )
        spec['collect']['budget'] = {'maxPages': 3, 'maxItems': 50}
        collector = {'id': 'collector_json', 'name': 'JSON', 'sourceUrl': url, 'sourceHost': '127.0.0.1',
                     'collectionVersion': 'v1', 'candidate': {'mode': 'list_detail', 'gatherSpec': spec}}
        result = await CrawleeRuntime(tmp_path).run(collector, {'id': 'run_json', 'ruleVersion': 'rule_v1'}, progress)
    assert result.metrics['listPagesFetched'] == result.metrics['detailPagesFetched'] == 3
    assert len({item['sourceUrl'] for item in result.items}) == 3
    assert all(item['decision'] == 'accepted' for item in result.items)
    pages = sorted(tmp_path.rglob('list-*.html'))
    assert [json.loads(page.read_text())['rows'][0]['id'] for page in pages] == [1, 2, 3]


@pytest.mark.asyncio
async def test_static_onclick_pagination_fetches_two_pages(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        url = f"{origin}/static/index.html"
        spec = runtime_spec(url, mode="list_detail")
        spec["collect"]["budget"]["maxPages"] = 5
        spec["collect"]["list"]["pagination"]["maxPages"] = 5
        collector = {
            "id": "collector_static", "name": "Static", "sourceUrl": url,
            "sourceHost": "127.0.0.1", "collectionVersion": "v1",
            "candidate": {"mode": "list_detail", "gatherSpec": spec},
        }
        result = await CrawleeRuntime(tmp_path / "artifacts").run(
            collector, {"id": "run_static", "ruleVersion": "rule_v1"}, progress,
        )
    assert result.metrics["listPagesFetched"] == 2
    assert result.metrics["detailPagesFetched"] == 2
    assert [item["decision"] for item in result.items] == ["accepted", "accepted"]


@pytest.mark.asyncio
async def test_single_stage_fetches_entrypoint_directly(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        collector = {
            "id": "collector_single",
            "name": "Single",
            "sourceUrl": f"{origin}/shell",
            "sourceHost": "127.0.0.1",
            "collectionVersion": "v1",
            "candidate": {
                "mode": "single",
                "pagination": {"type": "none"},
                "gatherSpec": runtime_spec(f"{origin}/detail", mode="single"),
            },
        }
        result = await CrawleeRuntime(tmp_path / "artifacts").run(
            collector,
            {"id": "run_single", "ruleVersion": "rule_v1"},
            progress,
        )
    assert [item["decision"] for item in result.items] == ["accepted"]
    assert result.metrics["listPagesFetched"] == 0
    assert result.metrics["detailPagesFetched"] == 1
    assert result.pagination_stop_reason == "not_applicable"


@pytest.mark.asyncio
async def test_runtime_executes_published_gather_spec_selectors(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        spec = runtime_spec(f"{origin}/spec-list", mode="list_detail")
        spec["collect"]["list"]["itemsSelector"] = "css:article.entry"
        spec["collect"]["list"]["fields"]["detailUrl"]["selector"] = "css:a.go::attr(href)"
        fields = spec["collect"]["detail"]["fields"]
        fields["title"]["selector"] = "css:h2.headline::text"
        fields["buyer"]["selector"] = "css:.purchaser::text"
        fields["publishedAt"]["selector"] = "css:time.pubdate::attr(datetime)"
        fields["budget"]["selector"] = "css:.value::text"
        collector = {
            "id": "collector_spec",
            "name": "Spec",
            "sourceUrl": f"{origin}/spec-list",
            "sourceHost": "127.0.0.1",
            "collectionVersion": "v1",
            "candidate": {"mode": "list_detail", "gatherSpec": spec},
        }
        result = await CrawleeRuntime(tmp_path / "artifacts").run(
            collector,
            {"id": "run_spec", "ruleVersion": "rule_v1"},
            progress,
        )
    assert result.items[0]["title"] == "Spec A"
    assert result.items[0]["buyer"] == "Spec B"
    assert result.items[0]["budget"] == "200"


@pytest.mark.asyncio
async def test_runtime_blocks_cross_host_pagination_from_published_spec(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        collector = {
            "id": "collector_cross_host",
            "name": "Cross host",
            "sourceUrl": f"{origin}/cross-list",
            "sourceHost": "127.0.0.1",
            "collectionVersion": "v1",
            "candidate": {
                "mode": "list_detail",
                "gatherSpec": runtime_spec(f"{origin}/cross-list", mode="list_detail"),
            },
        }
        result = await CrawleeRuntime(tmp_path / "artifacts").run(
            collector,
            {"id": "run_cross_host", "ruleVersion": "rule_v1"},
            progress,
        )
    assert result.metrics["listPagesFetched"] == 1
    assert result.pagination_stop_reason == "cross_host_blocked"


@pytest.mark.asyncio
async def test_runtime_executes_page_query_pagination_from_published_spec(tmp_path: Path) -> None:
    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    with fixture_server() as origin:
        spec = runtime_spec(f"{origin}/page-list?p=1", mode="list_detail")
        spec["collect"]["list"]["itemsSelector"] = "css:article.entry"
        spec["collect"]["list"]["fields"]["detailUrl"]["selector"] = "css:a.go::attr(href)"
        spec["collect"]["list"]["pagination"] = {
            "type": "page",
            "parameter": "p",
            "location": "query",
            "start": 1,
            "step": 1,
            "maxPages": 5,
            "stopWhenNoItems": True,
        }
        spec["collect"]["budget"]["maxPages"] = 5
        fields = spec["collect"]["detail"]["fields"]
        fields["title"]["selector"] = "css:h2.headline::text"
        fields["buyer"]["selector"] = "css:.purchaser::text"
        fields["publishedAt"]["selector"] = "css:time.pubdate::attr(datetime)"
        fields["budget"]["selector"] = "css:.value::text"
        collector = {
            "id": "collector_page_query",
            "name": "Page query",
            "sourceUrl": f"{origin}/page-list?p=1",
            "sourceHost": "127.0.0.1",
            "collectionVersion": "v1",
            "candidate": {"mode": "list_detail", "gatherSpec": spec},
        }
        result = await CrawleeRuntime(tmp_path / "artifacts").run(
            collector,
            {"id": "run_page_query", "ruleVersion": "rule_v1"},
            progress,
        )

    assert result.metrics["listPagesFetched"] == 3
    assert result.pagination_stop_reason == "next_link_exhausted"
    assert [item["title"] for item in result.items] == ["Page 1", "Page 2"]


@pytest.mark.asyncio
async def test_runtime_reports_missing_detail_pages_as_incomplete(tmp_path: Path) -> None:
    class PartialRuntime(CrawleeRuntime):
        async def _fetch_many(self, urls, transport="http", browser_policy=None):
            if urls == ["https://example.com/list"]:
                return {
                    urls[0]: (
                        '<ul class="notice-list">'
                        '<li><a class="notice-title" href="/detail/a">A</a><time datetime="2026-08-30"></time></li>'
                        '<li><a class="notice-title" href="/detail/b">B</a><time datetime="2026-08-30"></time></li>'
                        "</ul>"
                    )
                }
            return {
                "https://example.com/detail/a": (
                    '<h1 class="notice-title">A</h1><div class="meta"><span data-field="buyer">Buyer</span>'
                    '<time datetime="2026-08-30"></time></div><p class="notice-budget"><span class="amount">100</span></p>'
                )
            }

    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    spec = runtime_spec("https://example.com/list", mode="list_detail")
    spec["sourceContext"]["allowedHosts"] = ["example.com"]
    collector = {
        "id": "collector_partial",
        "name": "Partial",
        "sourceUrl": "https://example.com/list",
        "sourceHost": "example.com",
        "collectionVersion": "v1",
        "candidate": {"mode": "list_detail", "gatherSpec": spec},
    }

    result = await PartialRuntime(tmp_path / "artifacts").run(
        collector,
        {"id": "run_partial", "ruleVersion": "rule_v1"},
        progress,
    )

    assert result.pagination_stop_reason == "detail_fetch_incomplete"
    assert result.metrics["detailUrlsDiscovered"] == 2
    assert result.metrics["detailPagesFetched"] == 1
    assert result.metrics["warningCount"] == 1
    assert [item["title"] for item in result.items] == ["A"]


@pytest.mark.asyncio
async def test_runtime_refetches_a_transient_list_detail_title_mismatch(tmp_path: Path) -> None:
    class TransientMismatchRuntime(CrawleeRuntime):
        detail_fetches = 0

        async def _fetch_many(self, urls, transport="http", browser_policy=None):
            if urls == ["https://example.com/list"]:
                return {
                    urls[0]: (
                        '<ul class="notice-list"><li><a class="notice-title" href="/detail/a">Expected A</a>'
                        '<time datetime="2026-08-30"></time></li></ul>'
                    )
                }
            self.detail_fetches += 1
            title = "Wrong cached page" if self.detail_fetches == 1 else "Expected A"
            return {
                "https://example.com/detail/a": (
                    f'<h1 class="notice-title">{title}</h1><div class="meta"><span data-field="buyer">Buyer</span>'
                    '<time datetime="2026-08-30"></time></div><p class="notice-budget"><span class="amount">100</span></p>'
                )
            }

    async def progress(_phase: str, _value: int, _metrics: dict[str, int]) -> None:
        return

    spec = runtime_spec("https://example.com/list", mode="list_detail")
    spec["sourceContext"]["allowedHosts"] = ["example.com"]
    collector = {
        "id": "collector_transient_mismatch",
        "name": "Transient mismatch",
        "sourceUrl": "https://example.com/list",
        "sourceHost": "example.com",
        "collectionVersion": "v1",
        "candidate": {"mode": "list_detail", "gatherSpec": spec},
    }
    runtime = TransientMismatchRuntime(tmp_path / "artifacts")

    result = await runtime.run(
        collector,
        {"id": "run_transient_mismatch", "ruleVersion": "rule_v1"},
        progress,
    )

    assert runtime.detail_fetches == 2
    assert result.items[0]["title"] == "Expected A"
    assert result.items[0]["decision"] == "accepted"


@pytest.mark.parametrize("cancel", [True, False])
async def test_fetch_preserves_signals_and_drains_cancelled_requests(tmp_path, cancel):
    started, drained = asyncio.Event(), asyncio.Event()

    async def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        started.set()
        try:
            if cancel:
                await asyncio.Event().wait()
            return httpx.Response(200, text="document")
        finally:
            drained.set()

    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.getsignal(sig) for sig in signals}
    for sig in signals:
        loop.add_signal_handler(sig, lambda: None)
    url = "http://127.0.0.1/doc"
    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, transport=httpx.MockTransport(respond)) as network:
        token = _network.set(network)
        try:
            task = asyncio.create_task(CrawleeRuntime(tmp_path)._fetch_many([url]))
            await asyncio.wait_for(started.wait(), 2)
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                assert await task == {url: "document"}
            assert drained.is_set()
        finally:
            _network.reset(token)
            registered = [loop.remove_signal_handler(sig) for sig in signals]
            for sig in signals:
                signal.signal(sig, previous[sig])
        assert all(registered)


async def test_short_503_waits_for_retry_after_then_retries_within_run(tmp_path):
    starts = []
    url = "http://127.0.0.1/list"

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        starts.append(asyncio.get_running_loop().time())
        if len(starts) == 1:
            return httpx.Response(503, headers={"Retry-After": "1"})
        return httpx.Response(200, text="ok")

    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, transport=httpx.MockTransport(respond), max_attempts=2) as network:
        token = _network.set(network)
        try:
            assert await CrawleeRuntime(tmp_path)._fetch_many([url]) == {url: "ok"}
        finally:
            _network.reset(token)
        assert len(starts) == 2 and starts[1] - starts[0] >= 1
        assert not network.host_gates["127.0.0.1"].cooldown and network.rate_limit_response is None


async def test_http_batches_do_not_grow_global_storage_or_skip_retries(tmp_path, monkeypatch):
    # Keep repeated failures within the test's Run budget while exercising all 12 batches.
    monkeypatch.setattr("extrio.source_network.ADAPTIVE_INTERVAL_LIMIT", 0.25)
    cache = service_locator.storage_instance_manager._cache

    def keys():
        return [
            {kind: {name: set(entries) for name, entries in names.items()} for kind, names in index.items()}
            for index in (cache.by_id, cache.by_alias, cache.by_name)
        ]

    calls = 0

    def respond(request):
        nonlocal calls
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls += 1
        return httpx.Response(503 if calls % 2 else 200, text="ok")

    before = keys()
    runtime = CrawleeRuntime(tmp_path)
    async with SourceNetwork({"127.0.0.1"}, allow_localhost=True, transport=httpx.MockTransport(respond), max_attempts=2) as network:
        token = _network.set(network)
        try:
            for i in range(12):
                url = f"http://127.0.0.1/{i}"
                assert await runtime._fetch_many([url]) == {url: "ok"}
        finally:
            _network.reset(token)
    assert calls == 24
    assert keys() == before
