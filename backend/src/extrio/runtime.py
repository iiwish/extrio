import asyncio
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import UnicodeDammit
from crawlee import Request

from extrio.adapters.profiles import validate_resolution
from extrio.adapters.registry import adapter_for, redirect_upgrade
from extrio.config import get_settings
from extrio.harvest import TITLE_MISMATCH_REASON, discover_records_from_spec, looks_like_dynamic_list_shell, make_item
from extrio.local_evidence import LocalEvidence
from extrio.pdf_extraction import extract_pdf, is_pdf
from extrio.source_clients import BrowserSnapshotConfig, RestrictedBrowser, SourceHttpClient
from extrio.source_network import FetchBudget, SourceNetwork, SourceNetworkError
from extrio.source_requests import Retrieval, prepare, validate_requests

ProgressCallback = Callable[[str, int, dict[str, int]], Awaitable[None]]
_network: ContextVar[SourceNetwork] = ContextVar("source_network")


@dataclass
class RunResult:
    items: list[dict[str, Any]]
    metrics: dict[str, int]
    pagination_stop_reason: str
    duration: str
    watermark_candidate: str | None = None
    evidence_digest: str | None = None
    artifact_mode: str = "sampled"
    coverage_progress: dict | None = None
    coverage_complete: bool = False
    source_requests: int = 0
    retry_after_seconds: int | None = None


def _as_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        if match := re.match(r'^(\d{4})\.(\d{2})\.(\d{2})\s+\d{2}:\d{2}:\d{2}\s*\|', value.strip()):
            return date(*map(int, match.groups()))
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except ValueError:
        return None


class CrawleeRuntime:
    def __init__(self, artifact_path: Path, *, allow_http: Callable[[], bool] | None = None):
        self.artifact_path = artifact_path
        self.allow_http = allow_http or (lambda: get_settings().allow_http_public)

    async def _fetch_many(
        self,
        urls: list[str],
        transport: str = "http",
        browser_policy: dict[str, Any] | None = None,
        retrieval: Retrieval | None = None,
    ) -> dict[str, str | bytes]:
        if transport == "browser":
            pages: dict[str, str | bytes] = {}
            policy = browser_policy or {}
            config = BrowserSnapshotConfig(
                capture_pdf=True,
                click_selectors=retrieval.clicks if retrieval else (),
                page_timeout=int(policy.get("pageLoadTimeoutMs", 30_000)),
                wait_until=str(policy.get("waitUntil", "domcontentloaded")),
                delay_before_return_html=max(0, int(policy.get("postLoadDelayMs", 3000))) / 1000,
            )
            async with RestrictedBrowser(_network.get()) as crawler:
                for requested_url in urls:
                    result = await crawler.arun(url=requested_url, config=config)
                    if getattr(result, "pdf", None) is None and looks_like_dynamic_list_shell(result.html):
                        result = await crawler.arun(url=requested_url, config=config)
                    pages[requested_url] = result.pdf if getattr(result, "pdf", None) is not None else result.html
            return pages
        pages = {}
        network = _network.get()
        http_client = SourceHttpClient(network)
        pending = iter(urls)

        # Only the Worker owns signals. A bounded set of consumers needs no
        # crawler lifecycle, request queue or process-wide storage registry.
        async def consume() -> None:
            for url in pending:
                request = Request.from_url(url)
                for attempt in range(network.max_attempts):
                    try:
                        result = await http_client.crawl(request, post=retrieval.post if retrieval else None)
                    except SourceNetworkError:
                        if request.no_retry or attempt + 1 == network.max_attempts:
                            raise
                    else:
                        # Preserve publisher markup as seen during onboarding.
                        body = await result.http_response.read()
                        if is_pdf(request.loaded_url or url, result.http_response.headers.get("content-type", "")):
                            pages[url] = body
                        else:
                            pages[url] = UnicodeDammit(body).unicode_markup or body.decode("utf-8", errors="replace")
                        break

        tasks = [asyncio.create_task(consume()) for _ in range(min(len(urls), network.max_concurrency))]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return pages

    async def _fetch_stage(self, urls, transport, policy, stage, *, variant=None, index=0):
        try:
            retrieval = prepare(stage.get("request", {}), variant, index, stage.get("pagination"))
            targets = {url: retrieval.url(url) for url in urls}
        except (ValueError, TypeError):
            raise SourceNetworkError("invalid_source_request") from None
        options = {"retrieval": retrieval} if retrieval.post or retrieval.clicks else {}
        network = _network.get()
        network.static_headers = stage.get("request", {}).get("headers", {})
        pages = await self._fetch_many(list(targets.values()), transport, policy, **options)
        for url, target in targets.items():
            network.final_urls[url] = network.final_urls.get(target, target)
        return {url: pages[target] for url, target in targets.items() if target in pages}

    @staticmethod
    def _page_url(entrypoint: str, pagination: dict[str, Any], page_index: int) -> str:
        parts = urlsplit(entrypoint)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query[str(pagination["parameter"])] = str(int(pagination["start"]) + page_index * int(pagination["step"]))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    async def run(
        self, collector: dict[str, Any], run: dict[str, Any], progress: ProgressCallback, *, credentials=None, egress=None
    ) -> RunResult:
        spec = collector["candidate"]["gatherSpec"]
        validate_resolution(spec)
        if bool(spec["sourceContext"].get("accessProfileRef")) != bool(credentials):
            raise SourceNetworkError("anonymous_get_only")
        try:
            validate_requests(spec)
        except (ValueError, TypeError):
            raise SourceNetworkError("invalid_source_request") from None
        budget = spec["collect"]["budget"]
        request_policy = spec["sourceContext"].get("requestPolicy", {})
        rate_limit = spec["sourceContext"].get("rateLimit", {})
        network = SourceNetwork(
            set(spec["sourceContext"]["allowedHosts"]),
            credentials=credentials, egress=egress,
            allow_localhost=get_settings().allow_http_localhost,
            allow_http=self.allow_http(),
            max_redirects=int(request_policy.get("maxRedirects", 5)),
            request_timeout=float(request_policy.get("timeoutMs", 30_000)) / 1000,
            max_concurrency=int(rate_limit.get("maxConcurrency", 4)),
            requests_per_second=rate_limit.get("rps"),
            max_attempts=int(spec["collect"].get("requestRetry", {}).get("maxAttempts", 3)),
            redirect_upgrade_hook=redirect_upgrade if spec['collect'].get('detail', {}).get('resolution') else None,
            budget=FetchBudget(
                max_page_bytes=min(int(request_policy.get("maxResponseBytes", 5_000_000)), 5_000_000),
                max_total_bytes=int(budget.get("maxTotalBytes", 50_000_000)),
                max_seconds=float(budget.get("maxDurationSeconds", 180)),
                max_requests=run.get('sourceRequestLimit'),
            ),
        )
        evidence = LocalEvidence(
            self.artifact_path, run["id"], int(spec.get("output", {}).get("rawRetentionDays", 30)), run.get("localEvidenceRef", "attempt_1")
        )
        token = _network.set(network)
        metrics = {key: 0 for key in ('listPagesFetched', 'detailUrlsDiscovered', 'detailPagesFetched',
            'recordsOutsideWindow', 'duplicateDetailUrls', 'newItems', 'updatedItems', 'unchangedItems', 'warningCount')}
        try:
            try:
                result = await self._run(collector, run, progress, evidence, metrics)
            except SourceNetworkError as exc:
                if str(exc) != 'source_rate_limited':
                    raise
                if network.rate_limit_response:
                    evidence.write('document-0-0.html', network.rate_limit_response.body)
                metrics['warningCount'] += 1
                result = RunResult([], metrics, 'source_rate_limited', f'{max(0.01, monotonic() - network.started):.1f}s',
                                   coverage_progress=run.get('coverageProgressBefore'))
            if credentials:
                credentials.check()
            result.source_requests = network.requests_used
            result.retry_after_seconds = network.retry_after
            result.evidence_digest = evidence.finish(complete=True)
            result.artifact_mode = evidence.mode
            return result
        except BaseException:
            evidence.finish(complete=False)
            raise
        finally:
            _network.reset(token)
            await network.aclose()

    async def _run(self, collector: dict[str, Any], run: dict[str, Any], progress: ProgressCallback, evidence: LocalEvidence,
                   metrics: dict[str, int] | None = None) -> RunResult:
        started = monotonic()
        metrics = metrics if metrics is not None else {
            "listPagesFetched": 0,
            "detailUrlsDiscovered": 0,
            "detailPagesFetched": 0,
            "recordsOutsideWindow": 0,
            "duplicateDetailUrls": 0,
            "newItems": 0,
            "updatedItems": 0,
            "unchangedItems": 0,
            "warningCount": 0,
        }
        gather_spec = collector["candidate"]["gatherSpec"]
        collect = gather_spec["collect"]
        list_spec = collect["list"]
        mode = "list_detail" if "detail" in collect else "single"
        entrypoint = gather_spec["sourceContext"]["entrypoints"][0]
        transport = gather_spec["sourceContext"].get("transport", "http")
        browser_policy = gather_spec["sourceContext"].get("browserPolicy")
        watermark_candidate: str | None = None
        coverage_progress = None
        coverage_complete = False

        if mode == "single":
            await progress("fetching_details", 35, metrics)
            pages = await self._fetch_stage([entrypoint], transport, browser_policy, list_spec)
            if entrypoint not in pages:
                raise SourceNetworkError("detail_fetch_incomplete")
            detail_pages = [(url, html, None) for url, html in pages.items()]
            metrics["detailPagesFetched"] = len(detail_pages)
            stop_reason = "not_applicable"
        else:
            await progress("fetching_list", 15, metrics)
            detail_records: dict[str, dict[str, str]] = {}
            allowed_hosts = {str(host).lower() for host in gather_spec["sourceContext"]["allowedHosts"]}
            pagination = list_spec["pagination"]
            policy = collector.get("collectionPolicy") or {}
            page_budget = min(
                int(collect["budget"]["maxPages"]),
                int(policy.get("maxPages", 1_000)),
                1_000,
            )
            max_items = min(int(collect["budget"]["maxItems"]), int(policy.get("maxItems", 100_000)), 100_000)
            window_start = _as_date(run.get("windowStart"))
            required_older_pages = int(policy.get("consecutiveOlderPages", 2))
            list_published_binding = gather_spec.get("contract", {}).get("fieldBindings", {}).get("listPublishedAt", "list.listPublishedAt")
            list_published_key = list_published_binding.split(".", 1)[1] if list_published_binding.startswith("list.") else ""
            window_enabled = bool(policy and window_start and list_published_key in list_spec.get("fields", {}))
            from extrio.coverage import dates_descend, progress_record, valid_progress

            observed = policy.get('checkpointMode') == 'observed' and run.get('runPurpose') != 'retry_rejected'
            if observed and (not window_enabled or pagination['type'] not in {'next_link', 'page'}):
                raise SourceNetworkError('coverage_list_date_or_pagination_missing')
            prior = run.get('coverageProgressBefore')
            if not observed or not valid_progress(prior, run.get('ruleDigest'), policy.get('id')):
                prior = None
            initial_progress = prior
            variants = list_spec.get("filterVariants") or [{}]
            first_variant = prior.get("variantIndex", 0) if prior else 0
            if not 0 <= first_variant < len(variants):
                raise SourceNetworkError("coverage_order_unverified")
            templated = "pagination" in list_spec.get("request", {})
            retry_records = run.get("retryRecords")
            stop_reason = "not_applicable"
            if retry_records is not None:
                detail_records = {record["detailUrl"]: record for record in retry_records[:max_items]}
            capped_variant = False
            any_records = False
            for variant_index in range(first_variant, len(variants) if retry_records is None else 0):
                variant = variants[variant_index]
                next_url = entrypoint
                seen_pages: set[str] = set()
                seen_record_pages: set[tuple[str, ...]] = set()
                consecutive_older_pages = 0
                max_pages = min(int(pagination.get("maxPages", 1)), page_budget - metrics["listPagesFetched"])
                logical_page = int(prior.get('pageIndex', 0)) if prior else 0
                if prior:
                    next_url = prior['resumeUrl']
                    consecutive_older_pages = int(prior.get('olderPagesBefore', 0))
                    watermark_candidate = prior.get('watermark')
                resume = prior
                # Re-read the overlap in its current order. New head inserts can
                # move its first row above the prior offset's date boundary.
                oldest_before = None
                seeking_anchor = prior.get('anchorUrl') if prior else None
                stop_reason = "max_pages"
                for page_index in range(max_pages):
                    if not next_url or (not templated and next_url in seen_pages):
                        stop_reason = 'coverage_order_unverified' if observed and next_url in seen_pages else 'next_link_exhausted'
                        break
                    if (urlsplit(next_url).hostname or "").lower() not in allowed_hosts:
                        stop_reason = "cross_host_blocked"
                        break
                    seen_pages.add(next_url)
                    fetched = await self._fetch_stage([next_url], transport, browser_policy, list_spec,
                                                      variant=variant, index=logical_page)
                    html = fetched.get(next_url)
                    if html is None:
                        stop_reason = "empty_page"
                        break
                    if isinstance(html, bytes):
                        raise SourceNetworkError("pdf_list_unsupported")
                    metrics["listPagesFetched"] += 1
                    evidence.write(f"list-{metrics['listPagesFetched']:03d}.html", html)
                    response_url = _network.get().final_urls.get(next_url, next_url)
                    adapter = adapter_for(response_url)
                    adapter.list_response_validator(response_url, html)
                    issue = adapter.list_issue(response_url, html)
                    discovered, discovered_next_url = ([], None) if issue else discover_records_from_spec(
                        html, response_url, list_spec, retain_self_next=observed)
                    if not discovered and observed and (page_index == 0 or not adapter.verified_empty(response_url, html)):
                        issue = issue or 'source_structure_mismatch'
                    if issue:
                        # No detail requests or unpersisted continuation may follow
                        # an access/structure response masquerading as an empty page.
                        metrics['warningCount'] += 1
                        return RunResult([], metrics, issue, f'{max(0.01, monotonic() - started):.1f}s',
                                         coverage_progress=initial_progress, coverage_complete=False)
                    if discovered:
                        any_records = True
                    elif page_index == 0:
                        if not variant or (not any_records and variant_index == len(variants) - 1):
                            raise SourceNetworkError("source_structure_mismatch")
                        stop_reason = "next_link_exhausted"
                        break
                    # POST continuation must replay the signed request at its original target,
                    # even when a same-origin redirect delivered the response via GET.
                    resume_url = next_url if list_spec.get("request", {}).get("method") == "POST" else response_url
                    if pagination.get("type") == "page":
                        if not discovered and pagination.get("stopWhenNoItems", True):
                            next_url = None
                            stop_reason = "next_link_exhausted"
                        else:
                            next_url = entrypoint if templated else self._page_url(entrypoint, pagination, logical_page + 1)
                    else:
                        next_url = discovered_next_url
                    page_url = response_url
                    processed = set(resume.get('processedUrls', [])) if resume else set()
                    if seeking_anchor:
                        current_urls = {record['detailUrl'] for record in discovered}
                        witnessed_tail = (resume.get('pageComplete') is True
                                          and len(current_urls.intersection(resume.get('overlapUrls', []))) >= 2)
                        if seeking_anchor in current_urls or witnessed_tail:
                            seeking_anchor = None
                        else:
                            # Follow only verified adjacent pages within this run's
                            # budget; do not claim progress until the old anchor is found.
                            consecutive_older_pages = 0
                            metrics['warningCount'] += 1
                    if observed and discovered:
                        signature = tuple(record['detailUrl'] for record in discovered)
                        issue = dates_descend(discovered, list_published_key, _as_date)
                        if signature in seen_record_pages:
                            issue = 'coverage_order_unverified'
                        seen_record_pages.add(signature)
                        if not issue and oldest_before and _as_date(discovered[0].get(list_published_key)) > _as_date(oldest_before):
                            issue = 'coverage_order_unverified'
                        if issue:
                            stop_reason = issue
                            break
                    older_before = consecutive_older_pages
                    anchor = resume.get('anchorUrl') if resume else None
                    page_is_strictly_older = bool(discovered) and window_enabled
                    for record in discovered:
                        anchor = record['detailUrl']
                        published_date = _as_date(record.get(list_published_key))
                        if window_enabled and published_date is None:
                            page_is_strictly_older = False
                        elif window_enabled and published_date and published_date < window_start:
                            metrics["recordsOutsideWindow"] += 1
                            processed.add(record['detailUrl'])
                            continue
                        else:
                            page_is_strictly_older = False
                        if published_date and (watermark_candidate is None or published_date > _as_date(watermark_candidate)):
                            watermark_candidate = published_date.isoformat()
                        url = record["detailUrl"]
                        if observed and url in processed:
                            metrics['duplicateDetailUrls'] += 1
                            continue
                        if (urlsplit(url).hostname or "").lower() in allowed_hosts:
                            if url in detail_records:
                                metrics["duplicateDetailUrls"] += 1
                            else:
                                detail_records[url] = record
                            processed.add(url)
                            anchor = url
                        elif observed:
                            raise SourceNetworkError('coverage_detail_host_outside_scope')
                        if len(detail_records) >= max_items:
                            stop_reason = "max_items"
                            break
                    if observed:
                        coverage_progress = progress_record(run, policy, url=resume_url, page_index=logical_page, anchor=anchor,
                                                            processed=processed, older_before=older_before, watermark=watermark_candidate,
                                                            oldest_before=oldest_before, page_complete=stop_reason != 'max_items',
                                                            overlap_urls=[r['detailUrl'] for r in discovered[-3:]])
                        if variant:
                            coverage_progress["variantIndex"] = variant_index
                    if not seeking_anchor:
                        resume = None
                    oldest_before = _as_date(discovered[-1].get(list_published_key)).isoformat() if observed and discovered else None
                    logical_page += 1
                    if stop_reason == "max_items":
                        break
                    consecutive_older_pages = consecutive_older_pages + 1 if page_is_strictly_older else 0
                    if consecutive_older_pages >= required_older_pages:
                        stop_reason = "checkpoint_reached" if run.get("executionMode") == "incremental" else "time_window_reached"
                        break
                    if not next_url:
                        stop_reason = (
                            "source_window_truncated"
                            if observed
                            and oldest_before
                            and adapter_for(page_url).window_truncated(page_url, html, oldest_before, run["windowStart"])
                            else "next_link_exhausted"
                        )
                        break
                if observed:
                    if seeking_anchor:
                        stop_reason = "coverage_order_unverified"
                    coverage_complete = stop_reason in {"next_link_exhausted", "time_window_reached", "checkpoint_reached"}
                    if coverage_complete or stop_reason not in {"max_items", "max_pages"}:
                        coverage_progress = None
                if variant_index == len(variants) - 1:
                    break
                if stop_reason == "max_pages" and not observed:
                    capped_variant = True
                elif stop_reason not in {"next_link_exhausted", "time_window_reached", "checkpoint_reached"}:
                    break
                # An exhausted variant is not proof that the other filters were covered.
                coverage_complete = False
                prior = None
                if metrics["listPagesFetched"] >= page_budget:
                    stop_reason = "max_pages"
                    if observed:
                        coverage_progress = progress_record(
                            run, policy, url=entrypoint, page_index=0, anchor=None, processed=set(),
                            older_before=0, watermark=watermark_candidate, oldest_before=None,
                        )
                        coverage_progress["variantIndex"] = variant_index + 1
                    break
            if capped_variant and stop_reason in {"next_link_exhausted", "time_window_reached", "checkpoint_reached"}:
                stop_reason = "max_pages"
            detail_records = dict(list(detail_records.items())[:max_items])
            detail_urls = list(detail_records)
            metrics["detailUrlsDiscovered"] = len(detail_urls)
            await progress("discovering_details", 45, metrics)
            _network.get().static_headers = collect["detail"].get("request", {}).get("headers", {})
            detail_transport = collect["detail"].get("transport", transport)
            if collect["detail"].get("resolution"):
                resolver = adapter_for(entrypoint).detail_resolver(
                    _network.get(), entrypoint, evidence.write, profile=collect["detail"]["resolution"]
                )
                pages = {}
                try:
                    for index, url in enumerate(detail_urls, 1):
                        pages[url] = await resolver.resolve(detail_records[url], index)
                        if index % 5 == 0:
                            await progress('fetching_details', 45 + int(30 * index / len(detail_urls)), metrics)
                finally:
                    await resolver.close()
            else:
                pages = await self._fetch_stage(detail_urls, detail_transport, browser_policy, collect["detail"])
            detail_pages = [(url, pages[url], detail_records[url]) for url in detail_urls if url in pages]
            metrics["detailPagesFetched"] = len(detail_pages)
            missing_detail_pages = len(detail_urls) - len(detail_pages)
            if missing_detail_pages:
                metrics["warningCount"] += missing_detail_pages
                stop_reason = "detail_fetch_incomplete"
                coverage_progress, coverage_complete = None, False
            await progress("fetching_details", 75, metrics)

        async def build_item(response_url, page, index, record):
            pdf = await extract_pdf(page, get_settings()) if isinstance(page, bytes) else None
            return make_item(collector, run, response_url, "" if pdf else page, index, source_record=record, pdf=pdf)

        items = []
        resolution = collect.get("detail", {}).get("resolution")
        for index, (url, html, source_record) in enumerate(detail_pages, start=1):
            response_url = url if resolution else _network.get().final_urls.get(url, url)
            item = await build_item(response_url, html, index, source_record)
            # Raw HTML cannot replace the resolver's JSON envelope and identity proof.
            if item["rejectionReason"] == TITLE_MISMATCH_REASON and not resolution:
                stage = collect.get("detail", list_spec)
                recovered_page = (await self._fetch_stage([url], stage.get("transport", transport), browser_policy, stage)).get(url)
                if recovered_page is not None:
                    response_url = _network.get().final_urls.get(url, url)
                    recovered_item = await build_item(response_url, recovered_page, index, source_record)
                    if recovered_item["rejectionReason"] != TITLE_MISMATCH_REASON:
                        html = recovered_page
                        item = recovered_item
            evidence.write(f"document-{index:03d}-1.pdf" if isinstance(html, bytes) else f"detail-{index:03d}.html", html)
            if evidence.mode == "metadata_only":
                item["lineage"]["artifactId"] = None
            items.append(item)
        await progress("validating", 90, metrics)
        elapsed = max(0.01, monotonic() - started)
        return RunResult(
            items=items,
            metrics=metrics,
            pagination_stop_reason=stop_reason,
            duration=f"{elapsed:.1f}s",
            watermark_candidate=watermark_candidate,
            coverage_progress=coverage_progress,
            coverage_complete=coverage_complete,
        )
