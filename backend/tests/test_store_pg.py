"""PostgreSQL dialect suite for the Extrio store.

Skips gracefully when no PostgreSQL test server is reachable. Point
EXTRIO_TEST_DATABASE_URL at a disposable instance, e.g.:

    docker run -d --name extrio-pg-test -e POSTGRES_PASSWORD=extrio_test \
        -p 5433:5432 postgres:16-alpine
    EXTRIO_TEST_DATABASE_URL=postgresql://postgres:extrio_test@127.0.0.1:5433/postgres \
        uv run --project backend pytest backend/tests/test_store_pg.py
"""

import os
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import psycopg
import pytest
from test_item_query import seed_entity_query
from test_overview import seed_overview

from extrio import agent_tokens
from extrio.cli import create_backup, restore_backup
from extrio.credentials import CredentialCipher
from extrio.store import IdempotencyConflict, InvalidCursor, Store, UsernameTaken

TEST_DATABASE_URL = os.environ.get("EXTRIO_TEST_DATABASE_URL")


def _postgres_available() -> bool:
    if not TEST_DATABASE_URL:
        return False
    try:
        with psycopg.connect(TEST_DATABASE_URL, connect_timeout=3):
            return True
    except psycopg.OperationalError:
        return False


pytestmark = pytest.mark.skipif(
    not _postgres_available(),
    reason="No reachable explicitly configured PostgreSQL test server",
)


@pytest.fixture
def pg_store(tmp_path: Path):
    if not _postgres_available():
        pytest.skip("No reachable explicitly configured PostgreSQL test server")
    database_name = f"extrio_test_{uuid.uuid4().hex[:12]}"
    base_url = TEST_DATABASE_URL.rsplit("/", 1)[0]
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True, connect_timeout=3) as admin:
        admin.execute(f'CREATE DATABASE "{database_name}"')
    store = Store(tmp_path / "pg.db", database_url=f"{base_url}/{database_name}")
    store.initialize()
    yield store
    store.close()
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True, connect_timeout=3) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)')


def make_item(
    item_id: str,
    collector_id: str,
    run_id: str,
    observed_at: str,
    entity_key: str,
    decision: str = "accepted",
) -> dict:
    return {
        "id": item_id,
        "collectorId": collector_id,
        "runId": run_id,
        "decision": decision,
        "entityKey": entity_key,
        "observedAt": observed_at,
        "lineage": {"runId": run_id},
    }


def test_initialize_applies_baseline_migrations_idempotently(pg_store: Store) -> None:
    pg_store.initialize()
    with pg_store.connect() as connection:
        applied = [str(row["id"]) for row in connection.execute("SELECT id FROM schema_migrations ORDER BY id").fetchall()]
        tables = {
            str(row["table_name"])
            for row in connection.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'").fetchall()
        }
    assert applied == [
        "000_baseline",
        "001_user_accounts",
        "002_platform_settings",
        "003_collections",
        "004_collection_versions",
        "005_collection_workflows",
        "006_collection_version_immutability",
        "007_runtime_recovery",
        "008_item_entity_index",
        "009_empty_source_policy",
        "010_source_history_ownership",
        "011_delivery_sink_version_identity",
        "012_auth_login_attempts",
        "013_runtime_backfills",
        "014_bounded_recovery",
        "015_agent_tokens",
        "016_agent_proposals",
        "017_storage_sinks",
        "018_agent_token_governance",
        "019_access_profiles",
        "020_items_hot_columns_and_entity_current",
        "021_network_controls",
        "022_intake_batches",
        "023_schedule_state",
        "024_ops_alerts",
        "025_delivery_targets",
    ]
    assert {
        "sinks",
        "delivery_targets",
        "deliveries",
        "delivery_attempts",
        "audit_events",
        "agent_tokens",
        "collector_schedules",
        "platform_setting_values",
        "collection_versions",
        "collection_migrations",
        "field_suggestions",
    }.issubset(tables)


def test_agent_token_lifecycle_and_indexes(pg_store: Store) -> None:
    with pg_store.connect() as conn:
        indexes = {row["indexname"] for row in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename='agent_tokens'"
        ).fetchall()}
        assert {"idx_agent_tokens_created_by_user_id", "idx_agent_tokens_created_at"} <= indexes
    admin = pg_store.create_first_auth_user(username="admin", display_name="Admin", password_hash="fixture")
    audit = {"tenantId": "default", "actorId": admin["id"], "requestId": "test_pg_token"}
    spec = agent_tokens.TokenRequest(name="PG", role="engineer", scopes=["data:read"])
    issued = agent_tokens.issue(pg_store, spec, audit)
    identity = agent_tokens.authenticate(pg_store, issued["token"])
    assert identity["agentTokenId"] == issued["id"] and identity["scopes"] == spec.scopes
    listed, = agent_tokens.list_tokens(pg_store)
    assert listed["lastUsedAt"] and listed["status"] == "active" and "token" not in listed
    assert agent_tokens.revoke(pg_store, issued["id"], audit)["status"] == "revoked"
    assert agent_tokens.authenticate(pg_store, issued["token"]) is None
    assert pg_store.verify_audit_chain("default")


def test_runtime_initializes_without_schema_create_privilege(pg_store: Store, monkeypatch) -> None:
    role = f"extrio_runtime_{uuid.uuid4().hex[:12]}"
    original_connect = pg_store.connect
    original_dialect_connect = pg_store.dialect.connect_dedicated
    with original_connect() as connection:
        connection.execute(f'CREATE ROLE "{role}" NOLOGIN')
        connection.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        connection.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
        connection.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')

    def runtime_connect(database_url, path):
        connection = original_dialect_connect(database_url, path)
        connection.execute(f'SET ROLE "{role}"')
        return connection

    try:
        monkeypatch.setattr(pg_store.dialect, "connect_dedicated", runtime_connect)
        pg_store.initialize(migrate=False)
        with pg_store.dialect.connect_dedicated(pg_store.database_url, pg_store.path) as connection:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute("CREATE TABLE forbidden_runtime_ddl(id TEXT)")
    finally:
        monkeypatch.setattr(pg_store.dialect, "connect_dedicated", original_dialect_connect)
        with original_connect() as connection:
            connection.execute(f'DROP OWNED BY "{role}"')
            connection.execute(f'DROP ROLE "{role}"')


def test_migration_002_applies_to_v05_database_without_the_row(pg_store: Store) -> None:
    with pg_store.transaction() as connection:
        connection.execute("DROP TABLE platform_setting_values")
        connection.execute("DELETE FROM schema_migrations WHERE id='002_platform_settings'")

    pg_store.initialize()

    with pg_store.connect() as connection:
        applied = [str(row["id"]) for row in connection.execute("SELECT id FROM schema_migrations ORDER BY id").fetchall()]
    assert applied == [
        "000_baseline",
        "001_user_accounts",
        "002_platform_settings",
        "003_collections",
        "004_collection_versions",
        "005_collection_workflows",
        "006_collection_version_immutability",
        "007_runtime_recovery",
        "008_item_entity_index",
        "009_empty_source_policy",
        "010_source_history_ownership",
        "011_delivery_sink_version_identity",
        "012_auth_login_attempts",
        "013_runtime_backfills",
        "014_bounded_recovery",
        "015_agent_tokens",
        "016_agent_proposals",
        "017_storage_sinks",
        "018_agent_token_governance",
        "019_access_profiles",
        "020_items_hot_columns_and_entity_current",
        "021_network_controls",
        "022_intake_batches",
        "023_schedule_state",
        "024_ops_alerts",
        "025_delivery_targets",
    ]
    assert pg_store.get_platform_setting_value("allowAnonymousHttp") == "true"


def test_collector_crud_and_source_url_json_extraction(pg_store: Store) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    assert pg_store.get_collector(collector["id"])["name"] == "Demo"
    assert pg_store.source_exists("https://example.com/list") is True
    assert pg_store.source_exists("https://example.com/other") is False
    assert pg_store.source_exists("https://example.com/list", exclude_collector_id=collector["id"]) is False

    collector["name"] = "Renamed"
    pg_store.save_collector(collector)
    assert pg_store.list_collectors()[0]["name"] == "Renamed"


def test_auth_usernames_match_case_insensitively(pg_store: Store) -> None:
    pg_store.create_first_auth_user(username="Admin", display_name="Root", password_hash="hash")
    credentials = pg_store.get_auth_credentials("admin")
    assert credentials is not None and credentials["username"] == "Admin"
    with pytest.raises(psycopg.errors.UniqueViolation):
        with pg_store.transaction() as connection:
            connection.execute(
                "INSERT INTO auth_users(id, username, password_hash, role, display_name, created_at, updated_at)"
                " VALUES('user_x', 'ADMIN', 'h', 'administrator', 'Dup', '2026-01-01', '2026-01-01')"
            )


def test_login_limit_is_atomic_across_postgres_connections(pg_store: Store) -> None:
    # Hold inserts briefly so overlapping requests expose a count/insert race.
    with pg_store.connect() as connection:
        connection.execute("""
            CREATE FUNCTION slow_login_insert() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_sleep(0.15); RETURN NEW; END $$
        """)
        connection.execute("""
            CREATE TRIGGER slow_login_insert BEFORE INSERT ON auth_login_attempts
            FOR EACH ROW EXECUTE FUNCTION slow_login_insert()
        """)
    barrier = Barrier(8)

    def attempt(_):
        barrier.wait(timeout=10)
        store = Store(pg_store.path, database_url=pg_store.database_url)
        return store.allow_login("concurrent:user", "1/minute")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sum(results) == 1
    assert pg_store.allow_login("another:user", "1/minute") is True


def test_user_crud_and_enabled_flag_roundtrip(pg_store: Store) -> None:
    pg_store.create_first_auth_user(username="root", display_name="Root", password_hash="hash")
    engineer = pg_store.create_user(
        username="Engineer",
        password_hash="hash2",
        role="engineer",
        display_name="Eng",
    )
    assert engineer["username"] == "Engineer"
    assert engineer["role"] == "engineer"
    assert engineer["enabled"] is True
    assert "passwordHash" not in engineer
    assert {"createdAt", "updatedAt"}.issubset(engineer)

    with pytest.raises(UsernameTaken) as taken:
        pg_store.create_user(username="engineer", password_hash="hash3", role="viewer", display_name="Dup")
    assert taken.value.code == "USERNAME_TAKEN"

    updated = pg_store.update_user(engineer["id"], display_name="Renamed", enabled=False)
    assert updated["displayName"] == "Renamed" and updated["enabled"] is False
    assert pg_store.get_user(engineer["id"])["enabled"] is False
    with pytest.raises(KeyError):
        pg_store.update_user("user_missing", display_name="Nobody")

    credentials = pg_store.get_auth_credentials("ENGINEER")
    assert credentials is not None and credentials["enabled"] is False
    pg_store.update_user_password(engineer["id"], "new-hash")
    assert pg_store.get_auth_credentials("engineer")["passwordHash"] == "new-hash"

    assert pg_store.count_active_administrators() == 1
    pg_store.update_user(engineer["id"], role="administrator", enabled=True)
    assert pg_store.count_active_administrators() == 2
    assert [user["username"] for user in pg_store.list_users()] == ["root", "Engineer"]


def test_job_lease_lifecycle(pg_store: Store) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    operation = pg_store.create_async_command(
        kind="explore",
        collector_id=collector["id"],
        resource_type="collector",
        resource_id=collector["id"],
        job_payload={"collectorId": collector["id"]},
    )
    job = pg_store.claim_job(60)
    assert job is not None and job["operationId"] == operation["id"]
    assert job["payload"]["collectorId"] == collector["id"]
    pg_store.finish_job(job["id"])
    assert pg_store.claim_job(60) is None


def test_schedule_claims_use_boolean_columns(pg_store: Store) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    schedule_values = {"enabled": True, "cronExpression": "0 8 * * *", "timezone": "Asia/Shanghai", "overlapPolicy": "forbid"}
    scheduled = pg_store.save_schedule(collector["id"], schedule_values)["schedule"]
    assert scheduled["enabled"] is True
    due = pg_store.claim_due_schedules(datetime(2030, 1, 1, tzinfo=UTC))
    assert len(due) == 1 and due[0]["collectorId"] == collector["id"]
    assert pg_store.claim_due_schedules(datetime(2030, 1, 1, tzinfo=UTC)) == []


def test_idempotency_and_platform_settings_roundtrip(pg_store: Store) -> None:
    pg_store.remember_idempotency("scope", "a" * 16, {"x": 1}, 201, {"id": "collector_1"})
    assert pg_store.idempotency_replay("scope", "a" * 16, {"x": 1}) == (201, {"id": "collector_1"})
    with pytest.raises(IdempotencyConflict):
        pg_store.idempotency_replay("scope", "a" * 16, {"x": 2})

    saved = pg_store.save_platform_setting("model", {"provider": "openai"})
    assert pg_store.get_platform_setting("model") == saved


def test_platform_setting_values_roundtrip_and_effective_flag(pg_store: Store) -> None:
    assert pg_store.get_platform_setting_value("allowAnonymousHttp") == "true"
    assert pg_store.get_platform_setting_value("never_configured") is None
    assert pg_store.effective_allow_http_public() is True

    saved = pg_store.set_platform_setting_value("allowAnonymousHttp", "false", updated_by="user_root")
    assert saved == {
        "key": "allowAnonymousHttp",
        "value": "false",
        "updatedBy": "user_root",
        "updatedAt": saved["updatedAt"],
    }
    assert pg_store.get_platform_setting_value_detail("allowAnonymousHttp") == saved
    assert pg_store.effective_allow_http_public() is False

    with pg_store.transaction() as connection:
        connection.execute("DELETE FROM platform_setting_values WHERE key='allowAnonymousHttp'")
    assert pg_store.get_platform_setting_value("allowAnonymousHttp") is None
    assert pg_store.effective_allow_http_public() is True


def test_rule_publication_triggers_enforce_immutability(pg_store: Store) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    signing_key = {
        "id": "signingkey_test",
        "tenantId": "tenant_demo",
        "status": "trusted",
        "algorithm": "Ed25519",
        "publicKeyPem": "PUBLIC KEY",
        "revision": 1,
        "trustedAt": "2026-08-31T00:00:00Z",
    }
    rule_version = {
        "id": "rule_v1",
        "tenantId": "tenant_demo",
        "collectorId": collector["id"],
        "ruleDigest": "sha256:" + "1" * 64,
        "gatherSpec": {"schemaVersion": "extrio.gather.v1"},
        "status": "published",
        "createdAt": "2026-08-31T00:00:00Z",
    }
    attestation = {
        "attestationId": "attestation_test",
        "tenantId": "tenant_demo",
        "ruleVersionId": "rule_v1",
        "ruleDigest": rule_version["ruleDigest"],
        "keyId": "signingkey_test",
        "signedAt": "2026-08-31T00:01:00Z",
    }
    pg_store.ensure_signing_key(signing_key)
    pg_store.publish_rule_bundle(
        collector_id=collector["id"],
        rule_version=rule_version,
        attestation=attestation,
        collector_changes={"status": "published", "activeRuleVersion": "rule_v1"},
        audit={"actorId": "user_rule_reviewer_demo", "action": "rule.published", "requestId": "req_test"},
    )
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        with pg_store.transaction() as connection:
            connection.execute("UPDATE rule_versions SET rule_digest='x' WHERE id='rule_v1'")
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        with pg_store.transaction() as connection:
            connection.execute("DELETE FROM audit_events")
    assert pg_store.verify_audit_chain("tenant_demo") is True


def test_items_cursor_pagination_walks_deterministic_order(pg_store: Store) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    other = pg_store.create_collector("Other", "Collect notices", "https://other.example.com/list", "other.example.com")
    for run_id in ("run_one", "run_two"):
        pg_store.save_run({"id": run_id, "collectorId": collector["id"], "status": "succeeded"})
    pg_store.save_run({"id": "run_other", "collectorId": other["id"], "status": "succeeded"})

    pg_store.save_items(
        "run_one",
        [
            make_item("item_a1", collector["id"], "run_one", "2026-09-01 10:00", "e1"),
            make_item("item_a2", collector["id"], "run_one", "2026-09-01 10:00", "e2"),
            make_item("item_a3", collector["id"], "run_one", "2026-09-01 09:00", "e3"),
        ],
    )
    pg_store.save_items("run_two", [make_item("item_b1", collector["id"], "run_two", "2026-09-02 10:00", "e1")])
    pg_store.save_items("run_other", [make_item("item_o1", other["id"], "run_other", "2026-09-03 10:00", "e9")])

    expected_order = ["item_b1", "item_a2", "item_a1", "item_a3"]
    first_page = pg_store.list_items_cursor(collector_id=collector["id"], limit=2)
    assert [item["id"] for item in first_page["items"]] == expected_order[:2]

    second_page = pg_store.list_items_cursor(collector_id=collector["id"], limit=2, cursor=first_page["nextCursor"])
    assert [item["id"] for item in second_page["items"]] == expected_order[2:]
    assert second_page["nextCursor"] is None

    assert [item["id"] for item in pg_store.list_items_cursor(entity_key="e3", limit=10)["items"]] == ["item_a3"]
    assert [item["id"] for item in pg_store.list_items_cursor(decision="accepted", limit=1)["items"]] == ["item_o1"]
    exported = [item["id"] for item in pg_store.iter_items_export(collector_id=collector["id"])]
    assert exported == expected_order

    with pytest.raises(InvalidCursor) as invalid:
        pg_store.list_items_cursor(limit=2, cursor="!!!not-a-cursor!!!")
    assert invalid.value.code == "INVALID_CURSOR"


def test_entity_pagination_search_and_export_on_postgres(pg_store: Store):
    seed_entity_query(pg_store)
    filters = {"view": "entities", "q": "hOsPiTaL 100%_", "source_host": "one.example.com", "decision": "accepted"}
    first = pg_store.list_items_cursor(**filters, limit=200)
    second = pg_store.list_items_cursor(**filters, limit=200, cursor=first["nextCursor"])
    assert first["total"] == 204
    assert second["nextCursor"] is None
    assert len(first["items"] + second["items"]) == 204
    assert len(first["facets"]["collectors"]) == 2
    assert [item["id"] for item in pg_store.iter_items_export(**filters)] == [item["id"] for item in first["items"] + second["items"]]
    numbered = pg_store.list_items_cursor(**filters, limit=200, page_number=2)
    assert numbered["pagination"] == {"page": 2, "pageSize": 200, "totalPages": 2, "total": 204}
    assert [item["id"] for item in numbered["items"]] == [item["id"] for item in second["items"]]


def test_sink_crud_bumps_version_and_encrypts_secret(pg_store: Store, tmp_path: Path) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    cipher = CredentialCipher(tmp_path / "keys" / "cipher.key")

    sink = pg_store.create_sink(collector["id"], cipher=cipher, url="https://hooks.example.com/extrio", secret="s3cret")
    assert sink["version"] == 1 and sink["enabled"] is True
    assert pg_store.get_sink(sink["id"], cipher=cipher)["secret"] == "s3cret"

    updated = pg_store.update_sink(sink["id"], cipher=cipher, url="https://hooks.example.com/v2", secret="n3w")
    assert updated["version"] == 2 and updated["url"] == "https://hooks.example.com/v2"
    assert pg_store.get_sink(sink["id"], cipher=cipher)["secret"] == "n3w"
    assert [s["id"] for s in pg_store.list_sinks_for_collector(collector["id"])] == [sink["id"]]

    with pytest.raises(ValueError, match="unsupported sink type"):
        pg_store.create_sink(collector["id"], cipher=cipher, url="https://hooks.example.com/x", sink_type="email")
    pg_store.delete_sink(sink["id"])
    assert pg_store.list_sinks_for_collector(collector["id"]) == []


def test_delivery_state_machine_claims_retries_and_redelivers(pg_store: Store, tmp_path: Path) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    cipher = CredentialCipher(tmp_path / "keys" / "cipher.key")
    sink = pg_store.create_sink(collector["id"], cipher=cipher, url="https://hooks.example.com/extrio", secret="s3cret")

    delivery = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_1")
    assert delivery["status"] == "pending" and delivery["sinkVersionId"] == f"{sink['id']}#v1"
    duplicate = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_1")
    assert duplicate["id"] == delivery["id"]

    base = datetime(2030, 1, 1, tzinfo=UTC)
    claimed = pg_store.claim_due_deliveries(10, now=base, lease_seconds=60)
    assert [row["id"] for row in claimed] == [delivery["id"]]
    assert claimed[0]["status"] == "delivering"
    assert claimed[0]["sinkUrl"] == sink["url"]
    assert pg_store.claim_due_deliveries(10, now=base) == []

    failed = pg_store.record_delivery_attempt(
        delivery["id"],
        status_code=500,
        error="upstream exploded",
        next_attempt_at="2030-01-01T01:00:00Z",
    )
    assert failed["attemptCount"] == 1 and failed["status"] == "failed"
    assert [attempt["attemptNo"] for attempt in pg_store.list_delivery_attempts(delivery["id"])] == [1]

    retried = pg_store.claim_due_deliveries(10, now=base + timedelta(hours=1))
    assert [row["id"] for row in retried] == [delivery["id"]]
    pg_store.record_delivery_attempt(delivery["id"], status_code=200)
    delivered = pg_store.mark_delivery_delivered(delivery["id"])
    assert delivered["status"] == "delivered" and delivered["nextAttemptAt"] is None

    stale = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_2")
    assert [row["id"] for row in pg_store.claim_due_deliveries(10, now=base + timedelta(hours=3))] == [stale["id"]]
    # An expired lease makes the stuck delivering row claimable again.
    recovered = pg_store.claim_due_deliveries(10, now=base + timedelta(hours=4))
    assert [row["id"] for row in recovered] == [stale["id"]]
    pg_store.record_delivery_attempt(stale["id"], status_code=410, error="gone")
    dead = pg_store.mark_delivery_dead_lettered(stale["id"], error="gone")
    assert dead["status"] == "dead_lettered"

    redelivered = pg_store.redeliver_delivery(stale["id"])
    assert redelivered["status"] == "pending" and redelivered["redeliveryCount"] == 1
    assert redelivered["attemptCount"] == 1
    assert [row["id"] for row in pg_store.claim_due_deliveries(10, now=base + timedelta(hours=5))] == [stale["id"]]

    listed = pg_store.list_deliveries_for_collector(collector["id"])
    assert {row["id"] for row in listed} == {delivery["id"], stale["id"]}
    with pytest.raises(KeyError):
        pg_store.record_delivery_attempt("delivery_missing", status_code=200)


def test_delivery_identity_is_stable_per_sink_version(pg_store: Store, tmp_path: Path) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    cipher = CredentialCipher(tmp_path / "keys" / "cipher.key")
    sink = pg_store.create_sink(collector["id"], cipher=cipher, url="https://hooks.example.com/extrio", secret="s3cret")

    first = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_1")
    duplicate = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_1")
    assert duplicate["id"] == first["id"]

    updated_sink = pg_store.update_sink(sink["id"], url="https://hooks.example.com/extrio-v2")
    second = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_1")
    repeated = pg_store.enqueue_delivery(collector_id=collector["id"], sink_id=sink["id"], item_event_id="obs_1")
    assert second["id"] != first["id"]
    assert second["id"] == repeated["id"]
    assert second["id"].startswith("sha256:")
    assert second["sinkVersionId"] == f"{sink['id']}#v{updated_sink['version']}"


def test_metrics_count_methods_aggregate_seeded_rows_on_postgres(pg_store: Store, tmp_path: Path) -> None:
    collector_a = pg_store.create_collector("Alpha", "Collect notices", "https://a.example.com/list", "a.example.com")
    collector_b = pg_store.create_collector("Beta", "Collect notices", "https://b.example.com/list", "b.example.com")
    assert pg_store.count_collectors_by_status() == {"draft": 2}

    for run_id, status in (("run_pg1", "succeeded"), ("run_pg2", "failed"), ("run_pg3", "succeeded")):
        pg_store.save_run({"id": run_id, "collectorId": collector_a["id"], "status": status})
        time.sleep(0.01)

    assert pg_store.count_runs_by_status() == {"succeeded": 2, "failed": 1}
    assert pg_store.count_runs_by_status(within_days=1) == {"succeeded": 2, "failed": 1}
    assert pg_store.recent_run_statuses(collector_a["id"], 2) == ["succeeded", "failed"]
    assert pg_store.recent_run_statuses(collector_b["id"], 5) == []

    pg_store.save_items(
        "run_pg1",
        [
            make_item("item_pg1", collector_a["id"], "run_pg1", "2026-09-01 10:00", "e1"),
            make_item("item_pg2", collector_a["id"], "run_pg1", "2026-09-01 10:01", "e2", decision="rejected"),
        ],
    )
    assert pg_store.count_items_by_decision() == {"accepted": 1, "rejected": 1}

    cipher = CredentialCipher(tmp_path / "keys" / "cipher.key")
    enabled_sink = pg_store.create_sink(collector_a["id"], cipher=cipher, url="https://hooks.example.com/on")
    pg_store.create_sink(collector_a["id"], cipher=cipher, url="https://hooks.example.com/off", enabled=False)
    delivered = pg_store.enqueue_delivery(collector_id=collector_a["id"], sink_id=enabled_sink["id"], item_event_id="evt_pg1")
    pg_store.mark_delivery_delivered(delivered["id"])
    pg_store.enqueue_delivery(collector_id=collector_a["id"], sink_id=enabled_sink["id"], item_event_id="evt_pg2")
    assert pg_store.count_sinks_by_enabled() == {"enabled": 1, "disabled": 1}
    assert pg_store.count_deliveries_by_status() == {"pending": 1, "delivered": 1}


def test_backup_restore_roundtrip_postgresql(pg_store: Store, tmp_path: Path) -> None:
    if shutil.which("pg_dump") is None or shutil.which("pg_restore") is None:
        pytest.skip("pg_dump/pg_restore client tools are not installed")
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    pg_store.save_run({"id": "run_one", "collectorId": collector["id"], "status": "succeeded"})
    pg_store.save_items("run_one", [make_item("item_a1", collector["id"], "run_one", "2026-09-01 10:00", "e1")])

    archive = create_backup(tmp_path / "backup", database_url=pg_store.database_url)
    assert {path.name for path in archive.iterdir()} == {"backup_manifest.json", "SHA256SUMS", "database.pg_dump"}

    restore_database_name = f"extrio_restore_{uuid.uuid4().hex[:8]}"
    restored = f"{pg_store.database_url.rsplit('/', 1)[0]}/{restore_database_name}"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True, connect_timeout=3) as admin:
        admin.execute(f'CREATE DATABASE "{restore_database_name}"')
    try:
        restore_backup(archive, database_url=restored)
        target = Store(tmp_path / "pg.db", database_url=restored)
        assert target.get_collector(collector["id"])["name"] == "Demo"
        assert target.get_item("item_a1")["entityKey"] == "e1"
    finally:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True, connect_timeout=3) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{restore_database_name}" WITH (FORCE)')


def test_evidence_store_queries_filter_windows_and_pair_attestations(pg_store: Store) -> None:
    collector = pg_store.create_collector("Demo", "Collect notices", "https://example.com/list", "example.com")
    other = pg_store.create_collector("Other", "Collect notices", "https://other.example.com/list", "other.example.com")
    pg_store.save_run({"id": "run_early", "collectorId": collector["id"], "status": "succeeded"})
    pg_store.save_run({"id": "run_late", "collectorId": collector["id"], "status": "succeeded"})
    pg_store.save_run({"id": "run_other", "collectorId": other["id"], "status": "succeeded"})
    with pg_store.connect() as connection:
        connection.execute("UPDATE runs SET created_at='2026-09-01T08:00:00Z', updated_at='2026-09-01T08:00:00Z' WHERE id='run_early'")
        connection.execute("UPDATE runs SET created_at='2026-09-02T08:00:00Z', updated_at='2026-09-02T08:00:00Z' WHERE id='run_late'")
        connection.execute("UPDATE runs SET created_at='2026-09-02T08:00:00Z', updated_at='2026-09-02T08:00:00Z' WHERE id='run_other'")

    assert [run["id"] for run in pg_store.list_runs_for_collector(collector["id"])] == ["run_early", "run_late"]
    assert [run["id"] for run in pg_store.list_runs_for_collector(collector["id"], since="2026-09-02T00:00:00Z")] == ["run_late"]
    assert [run["id"] for run in pg_store.list_runs_for_collector(collector["id"], until="2026-09-01T23:59:59Z")] == ["run_early"]
    assert pg_store.list_runs_for_collector("collector_missing") == []

    signing_key = {
        "id": "signingkey_test",
        "tenantId": "tenant_demo",
        "status": "trusted",
        "algorithm": "Ed25519",
        "publicKeyPem": "PUBLIC KEY",
        "revision": 1,
        "trustedAt": "2026-08-31T00:00:00Z",
    }
    pg_store.ensure_signing_key(signing_key)
    rule_version = {
        "id": "rule_demo_v1",
        "tenantId": "tenant_demo",
        "collectorId": collector["id"],
        "ruleDigest": "sha256:" + "1" * 64,
        "gatherSpec": {"schemaVersion": "extrio.gather.v1"},
        "status": "published",
        "createdAt": "2026-08-31T00:00:00Z",
    }
    attestation = {
        "attestationId": "attestation_pg_v1",
        "tenantId": "tenant_demo",
        "ruleVersionId": "rule_demo_v1",
        "ruleDigest": rule_version["ruleDigest"],
        "keyId": "signingkey_test",
        "signedAt": "2026-08-31T00:01:00Z",
    }
    pg_store.publish_rule_bundle(
        collector_id=collector["id"],
        rule_version=rule_version,
        attestation=attestation,
        collector_changes={"status": "published", "activeRuleVersion": "rule_demo_v1"},
        audit={"actorId": "user_rule_reviewer_demo", "action": "rule.published", "requestId": "req_pg"},
    )
    versions = pg_store.list_rule_versions_for_collector(collector["id"])
    assert [version["id"] for version in versions] == ["rule_demo_v1"]
    assert versions[0]["gatherSpec"] == {"schemaVersion": "extrio.gather.v1"}
    assert versions[0]["attestation"]["attestationId"] == "attestation_pg_v1"

    pg_store.save_items(
        "run_early",
        [
            make_item("item_a1", collector["id"], "run_early", "2026-09-01T08:30:00Z", "e1"),
            make_item("item_a2", collector["id"], "run_early", "2026-09-01T09:00:00Z", "e2"),
            make_item("item_a3", collector["id"], "run_early", "2026-09-02T08:30:00Z", "e3"),
        ],
    )
    pg_store.save_items("run_other", [make_item("item_o1", other["id"], "run_other", "2026-09-01T08:30:00Z", "e9")])
    exported = [item["id"] for item in pg_store.list_items_for_collector_window(collector["id"])]
    assert exported == ["item_a3", "item_a2", "item_a1"]
    assert [item["id"] for item in pg_store.list_items_for_collector_window(collector["id"], since="2026-09-01T08:45:00Z")] == [
        "item_a3",
        "item_a2",
    ]
    assert [item["id"] for item in pg_store.list_items_for_collector_window(collector["id"], until="2026-09-01T23:59:59Z")] == [
        "item_a2",
        "item_a1",
    ]
    assert list(pg_store.list_items_for_collector_window("collector_missing")) == []


def test_overview_postgres_full_aggregate_and_entity_query(pg_store: Store) -> None:
    collector = seed_overview(pg_store)
    pg_store.save_items("overview_0", [make_item("overview_item", collector["id"], "overview_0", "2026-09-06T01:00:00Z", "entity")])
    with pg_store.transaction() as connection:
        connection.execute("UPDATE items SET created_at=? WHERE id=?", ("2026-09-06T00:00:00.001Z", "overview_item"))
        connection.execute("UPDATE entity_current SET latest_created_at=(SELECT created_at FROM items WHERE id=latest_item_id)")
        connection.execute("UPDATE runs SET created_at=? WHERE id=?", ("2026-09-05T16:00:00.001Z", "overview_0"))
    result = pg_store.overview(timezone="Asia/Shanghai", now=datetime(2026, 9, 6, 12, tzinfo=UTC))
    assert result["today"]["runs"] == 205
    assert result["today"]["accepted"] == 410
    assert result["monthEntities"] == {"total": 1, "accepted": 1, "rejected": 0}
    assert len(result["trends"]["day"]) == 14


def test_pool_reuses_backend_connections_and_releases_init_lock(pg_store: Store) -> None:
    def backend_pid() -> int:
        with pg_store.transaction() as connection:
            return connection.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]

    pids = {backend_pid() for _ in range(30)}
    assert len(pids) <= pg_store.dialect.pool_max_size
    # The migration advisory lock is session scoped; it must not survive inside
    # a pooled connection after initialize() returns.
    with psycopg.connect(pg_store.database_url, autocommit=True) as other:
        locked = other.execute("SELECT pg_try_advisory_lock(%s)", (0x65787472696F0001,)).fetchone()[0]
        assert locked is True
        other.execute("SELECT pg_advisory_unlock(%s)", (0x65787472696F0001,))


def test_pool_returns_clean_connections_after_rollback(pg_store: Store) -> None:
    with pytest.raises(RuntimeError):
        with pg_store.transaction() as connection:
            connection.execute("INSERT INTO schema_migrations(id, applied_at) VALUES(?, ?)", ("pool_rollback_probe", "now"))
            raise RuntimeError("abort")
    with pg_store.connect() as connection:
        assert connection.raw.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert connection.execute("SELECT 1 FROM schema_migrations WHERE id=?", ("pool_rollback_probe",)).fetchone() is None


def test_pool_close_reopens_lazily(pg_store: Store) -> None:
    connection = pg_store.connect()
    raw = connection.raw
    connection.close()
    connection.close()
    assert not raw.closed
    with pytest.raises(RuntimeError, match="closed"):
        connection.execute("SELECT 1")
    pg_store.close()
    assert raw.closed
    assert pg_store.get_collector("collector_absent") is None


def test_pooled_concurrent_claims_lease_each_job_once(pg_store: Store) -> None:
    for index in range(12):
        collector = pg_store.create_collector(f"Demo {index}", "Collect notices", f"https://example.com/{index}", "example.com")
        pg_store.create_async_command(
            kind="explore",
            collector_id=collector["id"],
            resource_type="collector",
            resource_id=collector["id"],
            job_payload={"collectorId": collector["id"]},
        )
    barrier = Barrier(6)

    def claim_all() -> list[int]:
        barrier.wait()
        claimed = []
        while (job := pg_store.claim_job(60)) is not None:
            claimed.append(job["id"])
        return claimed

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(lambda _: claim_all(), range(6)))
    claimed = [job_id for result in results for job_id in result]
    assert len(claimed) == 12
    assert len(set(claimed)) == 12


def test_pool_settings_size_the_postgres_pool(pg_store: Store, monkeypatch) -> None:
    from extrio.config import get_settings

    monkeypatch.setenv("EXTRIO_DATABASE_POOL_MIN_SIZE", "0")
    monkeypatch.setenv("EXTRIO_DATABASE_POOL_MAX_SIZE", "2")
    get_settings.cache_clear()
    try:
        store = Store(Path("unused.db"), database_url=pg_store.database_url)
        assert (store.dialect.pool_min_size, store.dialect.pool_max_size) == (0, 2)
        with store.connect(), store.connect():
            pass
        store.close()
    finally:
        get_settings.cache_clear()


def test_pool_token_and_read_snapshot_leave_same_session_clean(pg_store: Store, monkeypatch):
    from extrio.config import get_settings

    monkeypatch.setattr(get_settings(), "database_pool_max_size", 1)
    store = Store(pg_store.path, database_url=pg_store.database_url)
    admin = pg_store.create_first_auth_user(username="admin", display_name="Admin", password_hash="fixture")
    audit = {"tenantId": "default", "actorId": admin["id"], "requestId": "test_pg_pool"}
    issued = agent_tokens.issue(pg_store, agent_tokens.TokenRequest(name="PG", role="engineer", scopes=["data:read"]), audit)
    try:
        with store.connect() as connection:
            raw = connection.raw
            default_timeout = connection.execute("SHOW lock_timeout").fetchone()["lock_timeout"]
        # Check before psycopg_pool can silently roll back a leaked transaction.
        pool = store.dialect._get_pool()
        putconn = pool.putconn
        returned = []

        def record_return(conn):
            returned.append(conn.info.transaction_status)
            putconn(conn)

        monkeypatch.setattr(pool, "putconn", record_return)
        assert agent_tokens.authenticate(store, issued["token"])
        with store.read_transaction() as connection:
            assert connection.raw is raw
            assert connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
            assert connection.execute("SELECT last_used_at FROM agent_tokens").fetchone()["last_used_at"]
        with pytest.raises(RuntimeError, match="interrupt"):
            with store.read_transaction() as connection:
                raise RuntimeError("interrupt")
        with store.connect() as connection:
            assert connection.raw is raw
            assert raw.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            assert connection.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == default_timeout
        assert returned and set(returned) == {psycopg.pq.TransactionStatus.IDLE}
    finally:
        store.close()


def test_migrate_with_one_pool_connection(pg_store, monkeypatch):
    from extrio.config import get_settings

    source = pg_store.create_collector("Single", "Collect", "https://example.org", "example.org")
    with pg_store.transaction() as connection:
        connection.execute("DELETE FROM data_migrations")
    monkeypatch.setattr(get_settings(), "database_pool_max_size", 1)
    monkeypatch.setattr(get_settings(), "database_pool_timeout_seconds", 2)
    store = Store(pg_store.path, database_url=pg_store.database_url)
    try:
        store.initialize(migrate=True)
        assert store.get_collection(source["collectionId"])
        assert store.dialect._get_pool().max_size == 1
    finally:
        store.close()


def test_delivery_claim_skips_only_locked_deliveries(pg_store, tmp_path):
    from test_delivery import make_delivery_chain

    store, _, source, sink, first = make_delivery_chain(tmp_path, store_override=pg_store)
    second = store.enqueue_delivery(collector_id=source["id"], sink_id=sink["id"], item_event_id="test_second")
    with store.transaction() as other:
        other.execute("SELECT id FROM sinks WHERE id=? FOR UPDATE", (sink["id"],))
        other.execute("SELECT id FROM deliveries WHERE id=? FOR UPDATE", (first["id"],))
        claimed = store.claim_due_deliveries(2)
        assert [row["id"] for row in claimed] == [second["id"]]
    store.renew_delivery_leases(claimed, 60)
    store.release_unstarted_deliveries(claimed)
    assert len(store.claim_due_deliveries(2)) == 2


def test_broken_read_preserves_original_exception(pg_store):
    with pytest.raises(psycopg.OperationalError, match="original read error"):
        with pg_store.read_transaction() as connection:
            connection.raw.close()
            raise psycopg.OperationalError("original read error")
    with pg_store.connect() as connection:
        assert connection.execute("SELECT 1 AS ok").fetchone()["ok"] == 1


def test_pool_closed_between_lookup_and_checkout_uses_new_owner(pg_store, monkeypatch):
    old = pg_store.dialect._get_pool()
    original = old.getconn

    def racing_checkout():
        pg_store.close()
        return original()

    monkeypatch.setattr(old, "getconn", racing_checkout)
    with pg_store.connect() as connection:
        assert connection.execute("SELECT 1 AS ok").fetchone()["ok"] == 1
    new = pg_store.dialect._get_pool()
    assert new is not old and old.closed
    assert new.get_stats()["pool_available"] >= 1


def test_api_waits_for_scheduler_before_locking_unrelated_collector(pg_store, monkeypatch):
    from fastapi.testclient import TestClient

    from extrio import app
    from extrio.bounded_recovery import lock_control

    monkeypatch.setattr(app, "store", pg_store)
    monkeypatch.setattr(app.settings, "seed_demo", False)
    scheduled = pg_store.create_collector("Scheduled", "Collect", "https://example.org/a", "example.org")
    other = pg_store.create_collector("Manual", "Collect", "https://example.com/b", "example.com")
    with TestClient(app.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with pg_store.transaction() as worker:
            lock_control(pg_store, worker)
            worker.execute("SELECT id FROM collectors WHERE id=? FOR UPDATE", (scheduled["id"],))
            result = pool.submit(
                client.post, f"/api/v1/collectors/{other['id']}/explorations", headers={"Idempotency-Key": "manual-during-tick"}
            )
            deadline = time.monotonic() + 5
            while not worker.execute(
                "SELECT 1 FROM pg_locks WHERE locktype='advisory' AND NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid))"
            ).fetchone():
                assert not result.done() and time.monotonic() < deadline
                time.sleep(0.01)
            # The API must wait without owning the collector row needed by a recovery tick.
            worker.execute("SELECT id FROM collectors WHERE id=? FOR UPDATE NOWAIT", (other["id"],))
        assert result.result(timeout=5).status_code == 202


def test_schedule_claims_ties_in_collector_order(pg_store):
    from extrio.store import DEFAULT_COLLECTOR_SCHEDULE

    ids = sorted(pg_store.create_collector("Demo", "Collect", f"https://example.com/{i}", "example.com")["id"] for i in range(4))
    for cid in reversed(ids):
        pg_store.save_schedule(cid, {**DEFAULT_COLLECTOR_SCHEDULE, "enabled": True})
    due = pg_store.claim_due_schedules(datetime.now(UTC) + timedelta(days=2))
    assert [row["collectorId"] for row in due] == ids
