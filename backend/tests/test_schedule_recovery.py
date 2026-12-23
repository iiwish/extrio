import asyncio
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_api import ready_review_collector
from test_bounded_recovery import seed, start
from test_release_upgrade import databases as databases

import extrio.app as app_module
from extrio import bounded_recovery, worker
from extrio.run_dispatch import RunDispatcher
from extrio.store import DEFAULT_COLLECTOR_SCHEDULE, Store


@pytest.fixture
def scheduled_store(tmp_path, monkeypatch, databases):
    store = Store(tmp_path / "schedule.db", database_url=databases[0])
    store.initialize()
    monkeypatch.setattr(app_module, "store", store)
    source = ready_review_collector(store)
    app_module.persist_published_rule(
        source,
        rule_version_id="rule_schedule_v1",
        review_decisions={"title": "approved", "buyer": "approved", "publishedAt": "approved", "budget": "risk_accepted"},
        request_id="schedule-test",
        actor_id="schedule-test",
    )
    store.save_schedule(source["id"], {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True})

    yield store, source["id"]
    store.close()


def poll_once():
    RunDispatcher(app_module.store, app_module.contracts, app_module.settings.tenant_id).dispatch_schedules()


def claim(store):
    return store.claim_due_schedules(datetime.now(UTC) + timedelta(days=1))[0]


def occurrence_state(store, key):
    with store.connect() as connection:
        return dict(connection.execute("SELECT status, run_id FROM schedule_occurrences WHERE occurrence_key=?", (key,)).fetchone())


def test_claimed_schedule_survives_restart(scheduled_store, monkeypatch):
    store, _ = scheduled_store
    occurrence = claim(store)
    restarted = Store(store.path, database_url=store.database_url or "")
    restarted.initialize(migrate=False)
    monkeypatch.setattr(app_module, "store", restarted)
    poll_once()
    assert len(restarted.list_runs()) == 1
    assert occurrence_state(restarted, occurrence["occurrenceKey"])["status"] == "dispatched"
    poll_once()
    assert len(restarted.list_runs()) == 1
    restarted.close()


def test_enqueue_and_dispatch_receipt_roll_back_together(scheduled_store, monkeypatch):
    store, source_id = scheduled_store
    occurrence = claim(store)
    finish = store.finish_schedule_occurrence

    def crash(*args, **kwargs):
        finish(*args, **kwargs)
        raise RuntimeError("crash before dispatch commit")

    with monkeypatch.context() as patch:
        patch.setattr(store, "finish_schedule_occurrence", crash)
        poll_once()
    assert store.list_runs() == []
    assert store.list_operations() == []
    assert store.get_collector(source_id)["activeOperationId"] is None
    assert occurrence_state(store, occurrence["occurrenceKey"]) == {"status": "claimed", "run_id": None}
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) AS count FROM jobs").fetchone()["count"] == 0
    poll_once()
    assert len(store.list_runs()) == 1
    assert occurrence_state(store, occurrence["occurrenceKey"])["status"] == "dispatched"


def test_concurrent_dispatchers_create_one_job(scheduled_store, monkeypatch):
    store, _ = scheduled_store
    occurrence = claim(store)
    pending = store.pending_schedule_occurrences
    barrier = threading.Barrier(2)

    def concurrent_pending():
        rows = pending()
        assert len(rows) == 1
        barrier.wait(timeout=10)
        return rows

    monkeypatch.setattr(store, "pending_schedule_occurrences", concurrent_pending)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: poll_once(), range(2)))
    assert len(store.list_runs()) == 1
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) AS count FROM jobs").fetchone()["count"] == 1
    assert occurrence_state(store, occurrence["occurrenceKey"])["status"] == "dispatched"


def test_process_exit_during_dispatch_leaves_no_partial_job(scheduled_store):
    store, _ = scheduled_store
    occurrence = claim(store)
    code = """
import os
from extrio.run_dispatch import RunDispatcher
from extrio.worker import Worker
worker = Worker()
store = worker.store
store.initialize(migrate=False)
finish = store.finish_schedule_occurrence
def exit_before_commit(*args, **kwargs):
    finish(*args, **kwargs)
    os._exit(17)
store.finish_schedule_occurrence = exit_before_commit
dispatcher = RunDispatcher(store, worker.contracts, worker.settings.tenant_id)
dispatcher.dispatch_schedule_occurrence(store.pending_schedule_occurrences()[0])
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "EXTRIO_DATABASE_PATH": str(store.path), "EXTRIO_DATABASE_URL": store.database_url or ""},
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 17, result.stderr.decode()
    assert store.list_runs() == []
    assert occurrence_state(store, occurrence["occurrenceKey"])["status"] == "claimed"
    poll_once()
    assert len(store.list_runs()) == 1


def test_blocked_pending_occurrence_is_explicitly_skipped(scheduled_store):
    store, source_id = scheduled_store
    occurrence = claim(store)
    source = store.get_collector(source_id)
    store.save_collector({**source, "status": "draft", "activeRuleVersion": None})
    poll_once()
    assert occurrence_state(store, occurrence["occurrenceKey"]) == {"status": "skipped", "run_id": None}
    with store.connect() as connection:
        assert connection.execute("SELECT reason FROM schedule_occurrences").fetchone()["reason"] == "RULE_NOT_PUBLISHED"


@pytest.mark.parametrize("enabled,reason", [(False, "SCHEDULE_DISABLED"), (True, "SCHEDULE_CHANGED")])
def test_recovery_does_not_revive_paused_or_revised_schedule(scheduled_store, enabled, reason):
    store, source_id = scheduled_store
    occurrence = claim(store)
    store.save_schedule(source_id, {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": enabled, "cronExpression": "0 9 * * *"})
    poll_once()
    assert store.list_runs() == []
    assert occurrence_state(store, occurrence["occurrenceKey"])["status"] == "skipped"
    with store.connect() as connection:
        assert connection.execute("SELECT reason FROM schedule_occurrences").fetchone()["reason"] == reason


async def test_workers_dispatch_due_schedule_and_recovery_without_api(scheduled_store, monkeypatch):
    store, source_id = scheduled_store
    # Prepare an independent rate-limited source before starting workers.
    with TestClient(app_module.app) as client:
        _, _, failed = seed(client, host="recovery.example.org")
    store.initialize(migrate=False)
    now = datetime.now(UTC)
    failed["finishedAtIso"] = (now - timedelta(hours=1)).isoformat()
    store.save_run(failed)
    batch = start(store, failed, now=now)
    with monkeypatch.context() as patch:
        patch.setattr(store, "next_schedule_time", lambda *_: (now - timedelta(minutes=1)).isoformat())
        store.save_schedule(source_id, {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True})

    config = app_module.settings.model_copy(
        update={
            "database_path": store.path,
            "database_url": store.database_url,
            "schedule_poll_seconds": 0.05,
        }
    )
    monkeypatch.setattr(worker, "get_settings", lambda: config)
    monkeypatch.setattr(app_module, "store", None)
    workers = [worker.Worker(), worker.Worker()]
    for instance in workers:
        # Leave dispatched jobs in the queue without hitting the network.
        monkeypatch.setattr(instance, "_claim_next_job", lambda: None)
    tasks = [asyncio.create_task(instance.serve()) for instance in workers]
    try:
        async with asyncio.timeout(10):
            while len(await asyncio.to_thread(store.list_runs)) < 3:
                await asyncio.wait(tasks, timeout=0.02, return_when=asyncio.FIRST_COMPLETED)
                if any(task.done() for task in tasks):
                    pytest.fail("Worker stopped before dispatch")
    finally:
        for instance in workers:
            instance.stop_event.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
    runs = store.list_runs()
    (scheduled,) = [run for run in runs if run["collectorId"] == source_id]
    (resumed,) = [run for run in runs if run.get("recoveryBatchId") == batch["id"]]
    assert bounded_recovery.get(store, batch["id"])["attemptRunIds"] == [resumed["id"]]
    with store.connect() as conn:
        (row,) = conn.execute("SELECT status,run_id FROM schedule_occurrences").fetchall()
        assert row["status"] == "dispatched" and row["run_id"] == scheduled["id"]
        assert conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status='queued'").fetchone()["n"] == 2


def test_claim_and_forbidden_overlap_are_not_triggers(scheduled_store):
    store, key = scheduled_store
    first = claim(store)
    assert store.get_collector(key)["schedule"]["lastTriggeredAt"] is None
    poll_once()
    assert store.get_collector(key)["schedule"]["lastTriggeredAt"] == first["scheduledAt"]
    second, = store.claim_due_schedules(datetime.now(UTC) + timedelta(days=2))
    poll_once()
    assert occurrence_state(store, second["occurrenceKey"])["status"] == "skipped"
    schedule = store.get_collector(key)["schedule"]
    assert schedule["lastTriggeredAt"] == first["scheduledAt"]
    assert schedule["lastSkipReason"] == "RUN_ALREADY_ACTIVE" and schedule["lastSkippedAt"]
    with store.connect() as conn:
        row = conn.execute("SELECT last_skipped_at,last_skip_reason,last_triggered_at FROM collector_schedules WHERE collector_id=?",
                           (key,)).fetchone()
        assert row["last_skipped_at"] == schedule["lastSkippedAt"]
        assert row["last_skip_reason"] == schedule["lastSkipReason"]
        assert row["last_triggered_at"] == first["scheduledAt"]


def test_cooling_host_and_unavailable_proxy_leave_safe_skip_codes(scheduled_store):
    store, key = scheduled_store
    claim(store)
    source = store.get_collector(key)
    batch = {"id": "batch_test", "hosts": [source["sourceHost"]]}
    with store.transaction() as conn:
        conn.execute("""INSERT INTO recovery_batches(id,seed_run_id,collector_id,status,data,created_at,updated_at)
                        VALUES('batch_test','seed',?,'cooling_down',?,'2026','2026')""", (key, store.dialect.json_param(batch)))
    poll_once()
    assert store.get_collector(key)["schedule"]["lastSkipReason"] == "SOURCE_RECOVERY_ACTIVE"
    with store.transaction() as conn:
        conn.execute("UPDATE recovery_batches SET status='completed'")
        conn.execute("UPDATE collectors SET egress_policy_json=? WHERE id=?",
                     (store.dialect.json_param({"mode": "pool", "poolId": "unavailable"}), key))
    store.claim_due_schedules(datetime.now(UTC) + timedelta(days=2))
    poll_once()
    schedule = store.get_collector(key)["schedule"]
    assert schedule["lastSkipReason"] == "PROXY_UNAVAILABLE" and not schedule["lastTriggeredAt"]
    assert not store.list_runs()


@pytest.fixture
def pre_023_store(tmp_path, monkeypatch, databases):
    store = Store(tmp_path / "upgrade.db", database_url=databases[0])
    previous = {name: path for name, path in store._migration_paths().items() if name < "023"}
    with monkeypatch.context() as patch:
        patch.setattr(store, "_migration_paths", lambda: previous)
        store.initialize(migrate=True)
    yield store
    store.close()


def test_upgrade_recovers_breakers_and_corrects_legacy_trigger(pre_023_store):
    store = pre_023_store
    encode = store.dialect.json_param
    stamp = "2026-01-01T08:00:00Z"
    with store.transaction() as conn:
        for key in ("manual", "expired", "failed", "never"):
            schedule = {**DEFAULT_COLLECTOR_SCHEDULE, "collectorId": key, "paused": key != "never", "revision": 3}
            conn.execute("INSERT INTO collectors(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                         (key, encode({"id": key, "schedule": schedule}), stamp, stamp))
            conn.execute("""INSERT INTO collector_schedules(id,collector_id,enabled,revision,last_triggered_at,data,updated_at)
                            VALUES(?,?,?,3,?,?,?)""",
                         (key, key, store.dialect.bool_param(False), stamp if key != "never" else None, encode(schedule), stamp))
        for key, action in [("expired", "access_profile.expired"), ("failed", "schedule.auto_paused")]:
            store._append_audit_event(
                conn, tenant_id="tests", target_type="collector", target_id=key,
                audit={"action": action, "actorId": "system", "requestId": "migration", "details": {"pausedCollectorIds": ["expired"]}},
                before_digest=None, after_digest=None,
            )
        conn.execute("""INSERT INTO schedule_occurrences(occurrence_key,schedule_id,collector_id,scheduled_at,status,reason,
                        data,created_at,updated_at) VALUES('skip','manual','manual',?,'skipped','RUN_ALREADY_ACTIVE',?,?,?)""",
                     (stamp, encode({}), stamp, stamp))
    store.initialize(migrate=True)
    store.initialize(migrate=False)
    for key, expected in [("manual", "manual"), ("expired", "auth_expired"), ("failed", "consecutive_failures"), ("never", None)]:
        assert store.get_collector(key)["schedule"]["pauseReason"] == expected
    schedule = store.get_collector("manual")["schedule"]
    assert schedule["lastTriggeredAt"] is None and schedule["lastSkipReason"] == "RUN_ALREADY_ACTIVE"
    assert schedule["lastSkippedAt"] == stamp


def test_upgrade_orders_breakers_after_actual_dispatch_and_syncs_pause_flags(pre_023_store, monkeypatch):
    store = pre_023_store
    encode = store.dialect.json_param
    whole = "2026-01-01T08:00:00Z"
    micros = "2026-01-01T08:00:00.123456Z"
    later = "2026-01-01T09:00:00Z"
    later_micros = "2026-01-01T09:00:00.123456Z"
    expected = {
        "skipped": "consecutive_failures", "claimed": "consecutive_failures", "dispatched": "manual",
        "legacy": "auth_expired", "null_ids": "auth_expired", "scalar": None, "empty": None, "enabled": None,
        "same_second": "consecutive_failures", "same_time": "auth_expired",
    }
    with store.transaction() as conn:
        for key in expected:
            enabled = key == "enabled"
            paused = key in {"skipped", "claimed", "dispatched", "enabled"}
            triggered = later if key in {"skipped", "claimed"} else micros if key == "dispatched" else None
            updated = later if triggered else whole
            schedule = {**DEFAULT_COLLECTOR_SCHEDULE, "collectorId": key, "enabled": enabled, "paused": paused, "revision": 3}
            conn.execute("INSERT INTO collectors(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                         (key, encode({"id": key, "schedule": schedule}), whole, updated))
            conn.execute("""INSERT INTO collector_schedules(id,collector_id,enabled,revision,last_triggered_at,data,updated_at)
                            VALUES(?,?,?,3,?,?,?)""",
                         (key, key, store.dialect.bool_param(enabled), triggered, encode(schedule), updated))
        for key, status, stamp, reason in [
            ("skipped", "dispatched", whole, None), ("skipped", "dispatched", micros, None),
            ("skipped", "skipped", later, "NEW"), ("skipped", "skipped", "2026-01-01T08:30:00Z", "OLD"),
            ("claimed", "claimed", later, None),
        ]:
            updated = later_micros if reason == "NEW" else later if reason == "OLD" else stamp
            conn.execute("""INSERT INTO schedule_occurrences(occurrence_key,schedule_id,collector_id,scheduled_at,status,reason,
                            data,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                         (f"{key}-{status}-{stamp}", key, key, stamp, status, reason, encode({}), stamp, updated))

        def audit(stamp, key, details=None):
            monkeypatch.setattr("extrio.store.utc_now", lambda: stamp)
            action = "schedule.auto_paused" if details is None else "access_profile.expired"
            store._append_audit_event(
                conn, tenant_id="tests", target_type="collector" if details is None else "access_profile",
                target_id=key if details is None else "profile",
                audit={"action": action, "actorId": "system", "requestId": "migration", "details": {"collectorId": key, **(details or {})}},
                before_digest=None, after_digest=None,
            )

        audit(micros, "skipped")
        audit(micros, "claimed")
        audit(whole, "dispatched")
        audit(micros, "legacy", {"schedulePaused": True})
        audit(micros, "null_ids", {"schedulePaused": True, "pausedCollectorIds": None})
        audit(micros, "scalar", {"pausedCollectorIds": "scalar"})
        audit(micros, "empty", {"schedulePaused": True, "pausedCollectorIds": []})
        audit(micros, "same_second")
        audit(whole, "same_second", {"pausedCollectorIds": ["same_second"]})
        audit(micros, "same_time")
        audit(micros, "same_time", {"pausedCollectorIds": ["same_time", "enabled"]})

    store.initialize(migrate=True)
    with store.connect() as conn:
        rows = conn.execute("""SELECT s.collector_id,s.pause_reason,s.data,c.data AS collector FROM collector_schedules s
                               JOIN collectors c ON c.id=s.collector_id""").fetchall()
        assert {row["collector_id"]: row["pause_reason"] for row in rows} == expected
        for row in rows:
            schedule = store.dialect.decode_json(row["data"])
            assert store.dialect.decode_json(row["collector"])["schedule"] == schedule
            assert schedule["paused"] is (row["pause_reason"] is not None)
            assert schedule["pauseReason"] == row["pause_reason"]
            if row["collector_id"] == "skipped":
                assert schedule["lastTriggeredAt"] == micros and schedule["lastSkippedAt"] == later_micros
                assert schedule["lastSkipReason"] == "NEW"
            if row["collector_id"] == "claimed":
                assert schedule["lastTriggeredAt"] is None
