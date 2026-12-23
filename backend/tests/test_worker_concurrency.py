import asyncio
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from test_collection_versions import client as client
from test_collection_versions import command
from test_delivery import make_delivery_chain
from test_job_recovery import DETAIL_HTML, LIST_HTML, make_worker, prepared_run, result_for

import extrio.app as app_module
from extrio.delivery import WebhookDispatcher
from extrio.harvest import build_candidate
from extrio.runtime import CrawleeRuntime
from extrio.source_clients import SourceHttpClient
from extrio.worker import Worker
from extrio.worker_slots import WorkerSlots


def loop_worker(jobs, *, concurrency, process, fail=None):
    worker = Worker.__new__(Worker)
    worker.settings = SimpleNamespace(worker_concurrency=concurrency, worker_poll_seconds=0.01, worker_lease_seconds=60)
    worker.store = SimpleNamespace(describe_target=lambda: "test")
    worker.stop_event = asyncio.Event()
    worker.slots = WorkerSlots(SimpleNamespace(httpSlots=worker.settings.worker_concurrency, browserSlots=0, aiSlots=0))
    pending = list(jobs)
    lock = threading.Lock()

    def claim():
        with lock:
            return pending.pop(0) if pending else None

    worker._claim_next_job = claim
    worker.process = process
    worker.fail = fail or (lambda job, exc: None)
    return worker


def fake_job(index):
    return {"id": index, "kind": "run", "operationId": f"op_{index}", "payload": {}}


@pytest.mark.parametrize("concurrency", [1, 2, 3])
async def test_serve_jobs_never_exceeds_configured_concurrency(concurrency):
    running = 0
    peak = 0
    finished = []

    async def process(job):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        finished.append(job["id"])

    worker = loop_worker([fake_job(index) for index in range(6)], concurrency=concurrency, process=process)
    serving = asyncio.create_task(worker._serve_jobs())
    for _ in range(200):
        if len(finished) == 6:
            break
        await asyncio.sleep(0.01)
    worker.stop_event.set()
    await serving
    assert sorted(finished) == list(range(6))
    assert peak == concurrency


async def test_blocking_store_calls_do_not_stall_the_event_loop():
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    async def process(job):
        return None

    worker = loop_worker([], concurrency=1, process=process)

    def slow_claim():
        time.sleep(0.3)
        return None

    worker._claim_next_job = slow_claim
    ticking = asyncio.create_task(ticker())
    serving = asyncio.create_task(worker._serve_jobs())
    await asyncio.sleep(0.35)
    worker.stop_event.set()
    await serving
    ticking.cancel()
    assert ticks >= 10


async def test_stop_waits_for_in_flight_jobs():
    released = asyncio.Event()
    completed = []

    async def process(job):
        await released.wait()
        completed.append(job["id"])

    worker = loop_worker([fake_job(1), fake_job(2)], concurrency=2, process=process)
    serving = asyncio.create_task(worker._serve_jobs())
    await asyncio.sleep(0.05)
    worker.stop_event.set()
    await asyncio.sleep(0.05)
    assert not serving.done()
    released.set()
    await serving
    assert sorted(completed) == [1, 2]


async def test_failure_handler_errors_still_stop_the_worker():
    async def process(job):
        raise RuntimeError("job failed")

    def fail(job, exc):
        raise ConnectionError("database unavailable")

    worker = loop_worker([fake_job(1)], concurrency=2, process=process, fail=fail)
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(worker._serve_jobs(), timeout=2)


def queued_run(client, name):
    store = app_module.store
    source = store.create_collector(name, "Collect notices", f"https://example.com/{name}", "example.com")
    source.update(
        status="ready_review",
        candidate=build_candidate(source, app_module.contracts, LIST_HTML, [("https://example.com/detail/a", DETAIL_HTML)]),
    )
    store.save_collector(source)
    decisions = {"title": "approved", "buyer": "approved", "publishedAt": "approved", "budget": "risk_accepted"}
    published = command(client, "POST", f"/api/v1/collectors/{source['id']}/publish", {"reviewDecisions": decisions}, f"publish-{name}")
    assert published.status_code == 200, published.text
    operation = command(client, "POST", f"/api/v1/collectors/{source['id']}/runs", key=f"run-{name}").json()
    return source, operation


async def test_concurrent_runs_commit_through_their_own_fences(client):
    store = app_module.store
    queued = [queued_run(client, f"concurrent-{index}") for index in range(2)]
    started = 0
    both_started = asyncio.Event()

    class Runtime:
        async def run(self, source, run, progress):
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            # Each run only completes once the other one is in flight too.
            await asyncio.wait_for(both_started.wait(), timeout=5)
            # Both jobs must renew independently to retain ownership past their initial leases.
            await asyncio.sleep(1.15)
            await progress("collecting", 50, {})
            return result_for(source, run)

    worker = Worker.__new__(Worker)
    worker.settings = SimpleNamespace(worker_concurrency=2, worker_poll_seconds=0.01, worker_lease_seconds=1)
    worker.store = store
    worker.contracts = app_module.contracts
    worker.runtime = Runtime()
    worker.stop_event = asyncio.Event()
    worker.slots = WorkerSlots(SimpleNamespace(httpSlots=worker.settings.worker_concurrency, browserSlots=0, aiSlots=0))
    serving = asyncio.create_task(worker._serve_jobs())
    for _ in range(500):
        statuses = [store.get_operation(operation["id"])["status"] for _, operation in queued]
        if all(status == "succeeded" for status in statuses):
            break
        await asyncio.sleep(0.01)
    worker.stop_event.set()
    await serving
    assert both_started.is_set()
    for source, operation in queued:
        assert store.get_operation(operation["id"])["status"] == "succeeded"
        assert store.get_run(operation["resourceId"])["status"] == "succeeded"
        assert store.get_collector(source["id"])["activeOperationId"] is None
    assert store.claim_job(60) is None


async def test_delivery_poll_uses_configured_batch_limit():
    worker = Worker.__new__(Worker)
    worker.settings = SimpleNamespace(delivery_batch_limit=3, worker_lease_seconds=30)
    worker.store = SimpleNamespace(claim_due_deliveries=lambda limit, lease_seconds: [(lease_seconds, i) for i in range(limit)])
    batches = []

    worker.stop_event = asyncio.Event()

    def process_batch(batch, *, should_stop):
        assert not should_stop()
        batches.append(batch)
        return ["delivered"] * len(batch)

    worker.dispatcher = SimpleNamespace(process_batch=process_batch)
    assert await worker.process_due_deliveries() == 3
    assert batches == [[(30, 0), (30, 1), (30, 2)]]


async def test_slow_delivery_renews_entire_batch_and_stop_refunds_tail(tmp_path):
    store, cipher, source, sink, first = make_delivery_chain(tmp_path)
    second = store.enqueue_delivery(collector_id=source["id"], sink_id=sink["id"], item_event_id="test_second")
    started, release = threading.Event(), threading.Event()
    sent = []

    def post(request):
        sent.append(request.headers["Idempotency-Key"])
        started.set()
        assert release.wait(5)
        return httpx.Response(200)

    worker = Worker.__new__(Worker)
    worker.store = store
    worker.stop_event = asyncio.Event()
    worker.settings = SimpleNamespace(delivery_batch_limit=8, worker_lease_seconds=1)
    worker.dispatcher = WebhookDispatcher(store, cipher, transport=httpx.MockTransport(post))
    cycle = asyncio.create_task(worker.process_due_deliveries())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        await asyncio.sleep(1.2)
        assert store.claim_due_deliveries(8) == []
        worker.stop_event.set()
    finally:
        release.set()
    assert await asyncio.wait_for(cycle, 2) == 1
    assert sent == [first["id"]]
    assert store.get_delivery(first["id"])["status"] == "delivered"
    remaining = store.claim_due_deliveries(8)
    assert [(row["id"], row["cycleAttempts"]) for row in remaining] == [(second["id"], 1)]


async def test_stop_during_claim_refunds_job_without_dispatch(client):
    _, operation = queued_run(client, "stop-during-claim")
    worker = Worker.__new__(Worker)
    worker.store = app_module.store
    worker.settings = SimpleNamespace(worker_concurrency=1, worker_poll_seconds=0.01, worker_lease_seconds=60)
    worker.stop_event = asyncio.Event()
    worker.slots = WorkerSlots(SimpleNamespace(httpSlots=worker.settings.worker_concurrency, browserSlots=0, aiSlots=0))
    loop = asyncio.get_running_loop()

    def claim():
        job = worker.store.claim_job(60)
        loop.call_soon_threadsafe(worker.stop_event.set)
        return job

    invoked = []

    async def process(job):
        invoked.append(job)

    worker._claim_next_job = claim
    worker.process = process
    await asyncio.wait_for(worker._serve_jobs(), 2)
    assert invoked == []
    reclaimed = worker.store.claim_job(60)
    assert reclaimed["operationId"] == operation["id"] and reclaimed["attempts"] == 1


async def test_shutdown_during_http_crawl_leaves_run_for_recovery(client, tmp_path, monkeypatch):
    store, _, operation, job = prepared_run(client)
    started, drained = asyncio.Event(), asyncio.Event()

    async def slow_request(self, request, *, post=None):
        assert post is None
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            drained.set()

    monkeypatch.setattr(SourceHttpClient, "crawl", slow_request)
    worker = make_worker(store, CrawleeRuntime(tmp_path))
    worker.stop_event = asyncio.Event()
    work = asyncio.create_task(worker._run_claimed(job))
    await asyncio.wait_for(started.wait(), 2)
    worker.stop_event.set()
    await asyncio.wait_for(work, 2)
    assert drained.is_set()
    assert store.get_run(operation["resourceId"])["status"] == "running"
    assert store.get_operation(operation["id"])["status"] == "running"
