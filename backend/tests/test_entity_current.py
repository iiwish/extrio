"""Compare materializations to the independent JSON + ownership window definition on both dialects."""

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import duckdb
import pyarrow.parquet as pq
import pytest
from test_api_output import output_item, seed_items
from test_collection_versions import client as client
from test_collector_reassignment import move, target
from test_release_upgrade import databases as databases

from extrio import analytics, app, archive
from extrio.collector_history import item_source, save_attribution
from extrio.credentials import CredentialCipher
from extrio.store import Store, utc_now
from extrio.store_dialect import DialectConnection
from extrio.workspace_pagination import collector_page


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def assert_parity(store, collections):
    field = store.dialect.json_extract_text
    with store.connect() as conn:
        rows = conn.execute(f"""
            SELECT data,collection_attribution,collector_deleted_at,
                   ROW_NUMBER() OVER history AS position,
                   COUNT(CASE WHEN {field("data", "decision")}='accepted' THEN 1 END) OVER history AS valid
            FROM {item_source()}
            WINDOW history AS (PARTITION BY {field("data", "collectorId")}, {field("collection_attribution", "collectionId")},
                               {field("data", "entityKey")}
                               ORDER BY {field("data", "observedAt")} DESC, created_at DESC,id DESC ROWS UNBOUNDED PRECEDING)
            ORDER BY {field("data", "observedAt")} DESC,{field("data", "entityKey")} DESC,id DESC
        """).fetchall()
    observations = [store._decode(row) for row in rows]
    latest = [store._decode(row) for row in rows if row["position"] == 1]
    valid = [store._decode(row) for row in rows if row["valid"] == 1 and store._decode(row)["decision"] == "accepted"]
    pending = [item for item in latest if item["decision"] == "rejected"]
    for view, expected in zip(("observations", "latest_entities", "latest_accepted_entities"), (observations, latest, valid), strict=True):
        result = store.list_items_cursor(view=view, page_number=1, limit=200)
        assert canonical(result["items"]) == canonical(expected)
        assert (result["total"], result["pendingQualityCount"]) == (len(expected), len(pending))
        if view != "observations":
            assert "facets" in result
            assert store.list_items_cursor(view=view, page_number=2)["facets"] == result["facets"]
            assert "facets" not in store.list_items_cursor(view=view, compact=True)
    assert store.overview()["monthEntities"] == {
        "total": len(latest),
        "accepted": len(latest) - len(pending),
        "rejected": len(pending),
    }
    for cid in collections:
        summary = store.dataset_summary(cid)
        for key, group in (("observationCount", observations), ("latestAcceptedEntityCount", valid), ("pendingQualityCount", pending)):
            assert summary[key] == sum((row.get("collectionAttribution") or {}).get("collectionId") == cid for row in group)


def test_upgrade_populated_019_with_tied_timestamps(databases, tmp_path, monkeypatch):
    store = Store(tmp_path / "upgrade.db", database_url=databases[0])
    try:
        paths = store._migration_paths()
        with monkeypatch.context() as patch:
            patch.setattr(store, "_migration_paths", lambda: {k: v for k, v in paths.items() if k < "020_"})
            store.initialize()
        # The current schedule writer requires columns introduced after this fixture.
        sid, cid, at = "collector_legacy", store.create_collection("Legacy", "Collect")["id"], utc_now()
        store.save_collector({"id": sid, "name": "Legacy", "sourceHost": "legacy.test", "collectionId": cid})
        encode = store.dialect.json_param
        with store.transaction() as conn:
            run = {"id": "legacy", "collectorId": sid, "status": "succeeded"}
            conn.execute(
                "INSERT INTO runs(id, collector_id, data, created_at, updated_at) VALUES(?,?,?,?,?)", ("legacy", sid, encode(run), at, at)
            )
            conn.execute("INSERT INTO source_history_ownership VALUES('run',?,?,?,?)", ("legacy", sid, cid, encode({"collectionId": cid})))
            for key, decision in (("a", "accepted"), ("b", "accepted"), ("c", "rejected")):
                item = output_item(key, sid, "legacy", at, "same", decision=decision)
                conn.execute("INSERT INTO items VALUES(?,?,?,?)", (key, "legacy", encode(item), at))
        store.initialize()
        store.initialize(migrate=False)
        assert_parity(store, [cid])
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM runs").fetchone()["status"] == "succeeded"
            (row,) = conn.execute("SELECT * FROM entity_current").fetchall()
            assert (row["latest_item_id"], row["latest_accepted_item_id"], row["source_host"]) == ("c", "b", "example.com")
    finally:
        store.close()


def test_replacement_attribution_archive_and_reprocessing(client, tmp_path):
    store = app.store
    source = store.create_collector("Source", "Collect", "https://source.test", "source.test")
    sid, cid = source["id"], source["collectionId"]

    def item(rid, index, decision="accepted", key="key"):
        return output_item(f"item_{index}", sid, rid, f"2025-01-{index:02}T00:00:00Z", key, decision=decision)

    seed_items(store, sid, "old", [item("old", 1), item("old", 2)])
    seed_items(store, sid, "new", [item("new", 3, "rejected"), item("new", 4, key="removed")])
    assert_parity(store, [cid])
    assert store.rejected_entities(sid)[0] == 1
    with pytest.raises(RuntimeError), store.transaction() as conn:
        store.save_items("new", [], conn)
        assert store.rejected_entities(sid, conn)[0] == 0
        raise RuntimeError
    assert_parity(store, [cid])
    store.save_items("new", [item("new", 3, "rejected")])
    assert archive.archive(store, tmp_path / "cold", datetime.now(UTC) + timedelta(days=1), apply=True)["rowCount"] == 1
    assert_parity(store, [cid])
    seed_items(store, sid, "retry", [item("retry", 5)])
    assert store.rejected_entities(sid)[0] == 0
    assert_parity(store, [cid])
    store.save_items("retry", [])
    assert_parity(store, [cid])
    destination = target(client)
    assert move(client, source, destination).status_code == 200
    seed_items(store, sid, "moved", [item("moved", 6)])
    assert store.rejected_entities(sid)[0] == 0
    assert_parity(store, [cid, destination["id"]])
    assert [i["id"] for i in store.list_items_cursor(view="latest_entities", allowed_ids=[cid])["items"]] == ["item_3"]
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO runs(id,collector_id,data,created_at,updated_at,status) VALUES(?,?,?,?,?,?)",
            ("legacy", sid, store.dialect.json_param({"id": "legacy", "collectorId": sid}), utc_now(), utc_now(), "succeeded"),
        )
        store.save_items("legacy", [item("legacy", 7)], conn)
    assert_parity(store, [cid, destination["id"]])
    with store.transaction() as conn:
        save_attribution(store, conn, "run", "legacy", sid, store.get_run("old", conn)["collectionAttribution"])
    assert_parity(store, [cid, destination["id"]])
    assert store.dataset_summary(cid)["pendingQualityCount"] == 0


def test_compaction_retry_and_direct_entity_scans(client, monkeypatch):
    store = app.store
    source = store.create_collector("Source", "Collect", "https://source.test", "source.test")
    sid, cid = source["id"], source["collectionId"]
    folder = analytics.directory(store, cid)
    for index in range(16):
        rid = f"run_{index}"
        decision = "rejected" if index == 15 else "accepted"
        seed_items(store, sid, rid, [output_item(f"id_{index}", sid, rid, f"2025-01-{index + 1:02}T00:00:00Z", "k", decision=decision)])
        if index == 14:
            analytics.rebuild(store, cid)
            assert len(list(folder.glob("*.parquet"))) == 15
    analytics.rebuild(store, cid, incremental=True)
    manifest = analytics.load_manifest(folder)
    assert len(manifest.partitions) == len(list(folder.glob("*.parquet"))) == 1
    assert manifest.rowCount == 16 and manifest.pendingQualityCount == 1
    paths = analytics.partition_paths(folder, manifest, verify=True)
    (file,) = paths["observations"]
    assert hashlib.sha256(file.read_bytes()).hexdigest() == file.stem
    assert set(pq.read_table(file)["_item_id"].to_pylist()) == {f"id_{i}" for i in range(16)}
    execute = analytics.execute

    def check_plan(db, spec, sql):
        assert "WINDOW" not in db.execute("EXPLAIN " + sql).fetchone()[1]
        return execute(db, spec, sql)

    monkeypatch.setattr(analytics, "execute", check_plan)

    def query(view, rejected=False):
        spec = analytics.Query(collectionId=cid, sql=f"SELECT _item_id AS id FROM {view}", includeRejected=rejected)
        return analytics.query(store, spec)["rows"]

    assert query("latest_entities") == []
    assert query("latest_entities", True) == [{"id": "id_15"}]
    assert query("latest_accepted_entities") == [{"id": "id_14"}]
    store.save_items("run_15", [output_item("replacement", sid, "run_15", "2026-01-01", "k")])
    analytics.rebuild(store, cid, incremental=True)
    assert query("latest_entities") == query("latest_accepted_entities") == [{"id": "replacement"}]
    assert {row["id"] for row in query("observations")} == {f"id_{i}" for i in range(15)} | {"replacement"}
    assert not file.exists()
    store.save_run({"id": "active", "collectorId": sid, "status": "running"})
    store.save_items("active", [output_item("in_flight", sid, "active", "2026-02-01", "k")])
    analytics.rebuild(store, cid, incremental=True)
    assert query("latest_entities") == query("latest_accepted_entities") == [{"id": "replacement"}]
    with duckdb.connect(str(folder.parent / "analytics.duckdb"), read_only=True) as db:
        assert db.execute("SELECT _item_id FROM latest_entities").fetchall() == [("replacement",)]


def test_workspace_and_attempt_query_counts(client, tmp_path, monkeypatch):
    store = app.store
    for i in range(200):
        source = store.create_collector(f"Source {i}", "Collect", f"https://source.test/{i}", "source.test")
        sid = source["id"]
        store.save_run({"id": f"run_{i}", "collectorId": sid, "status": "succeeded"})
        store.save_collector({**source, "latestRunId": f"run_{i}"})
    sink = store.create_sink(sid, cipher=CredentialCipher(tmp_path / "cipher.key"), url="https://hooks.example.com/on")
    for i in range(20):
        delivery = store.enqueue_delivery(collector_id=sid, sink_id=sink["id"], item_event_id=f"evt_{i}")
        store.record_delivery_attempt(delivery["id"], status_code=503)
        store.record_delivery_attempt(delivery["id"], status_code=200)
    execute = DialectConnection.execute
    calls = []

    def trace(conn, sql, params=()):
        calls.append(sql)
        return execute(conn, sql, params)

    monkeypatch.setattr(DialectConnection, "execute", trace)
    assert len(collector_page(store, 1, 200, "all", "all", "", None)["latestRuns"]) == 200
    assert len(calls) == 4 and sum("FROM collections" in query for query in calls) == 1
    calls.clear()
    rows = app.list_deliveries(sid, SimpleNamespace(state=SimpleNamespace(allowed_ids=())))["items"]
    assert len(rows) == 20 and all(row["latestAttempt"]["attemptNo"] == 2 for row in rows)
    assert len(calls) == 4 and sum("delivery_attempts" in query for query in calls) == 1
    calls.clear()
    missing = [f"missing_{i}" for i in range(500)]
    assert set(store.get_runs_by_ids([*missing, "run_1"])) == {"run_1"}
    assert set(store.latest_delivery_attempts([*missing, delivery["id"]])) == {delivery["id"]}
    assert len(calls) == 4
    calls.clear()
    assert not store.has_active_run(sid)
    assert len(calls) == 1 and "SELECT 1" in calls[0] and "LIMIT 1" in calls[0]


def test_external_reader_keeps_pre_compaction_files(client):
    store = app.store
    source = store.create_collector("Source", "Collect", "https://source.test", "source.test")
    sid, cid = source["id"], source["collectionId"]
    seed_items(store, sid, "original", [output_item("first", sid, "original", "2026-01-01", "k")])
    analytics.rebuild(store, cid)
    folder = analytics.directory(store, cid)
    (previous,) = folder.glob("*.parquet")
    script = """
import duckdb, sys
with duckdb.connect(sys.argv[1], read_only=True) as db:
    print("opened", flush=True)
    input()
    print(db.execute("SELECT _item_id FROM latest_entities").fetchone()[0])
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(folder.parent / "analytics.duckdb")], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as reader:
        assert reader.stdout.readline().strip() == "opened"
        store.save_items("original", [])
        analytics.rebuild(store, cid, incremental=True)
        assert previous.exists()
        assert reader.communicate("\n", timeout=10)[0].strip() == "first"
    marker = folder / ".gc-pending"
    assert marker.exists()
    analytics.rebuild(store, target(client)["id"], incremental=True)
    assert not previous.exists()
    assert not marker.exists()


def test_incremental_catalog_repairs_corruption_and_rejects_symlinks(client):
    store = app.store
    source = store.create_collector("Source", "Collect", "https://source.test", "source.test")
    sid, cid = source["id"], source["collectionId"]
    seed_items(store, sid, "original", [output_item("first", sid, "original", "2026-01-01", "k")])
    analytics.rebuild(store, cid)
    catalog = analytics.root(store) / "analytics.duckdb"
    catalog.write_bytes(b"broken")
    analytics.publish(store, target(client)["id"])
    with duckdb.connect(str(catalog), read_only=True) as db:
        assert db.execute("SELECT _item_id FROM latest_entities").fetchall() == [("first",)]
    catalog.unlink()
    catalog.symlink_to("missing")
    with pytest.raises(ValueError, match="Invalid analytics catalog"):
        analytics.rebuild(store, cid, incremental=True)


def test_null_run_status_falls_back_to_completed_winner(client):
    store = app.store
    source = store.create_collector("Source", "Collect", "https://source.test", "source.test")
    sid, cid = source["id"], source["collectionId"]
    for day, rid in enumerate(("original", "legacy"), 1):
        seed_items(store, sid, rid, [output_item(f"id_{rid}", sid, rid, f"2026-01-0{day}", "k")])
    with store.transaction() as conn:
        conn.execute("UPDATE runs SET status=NULL WHERE id='legacy'")
    analytics.rebuild(store, cid)
    with duckdb.connect(str(analytics.root(store) / "analytics.duckdb"), read_only=True) as db:
        for view in analytics.PUBLIC_VIEWS:
            assert db.execute(f"SELECT _item_id FROM {view}").fetchall() == [("id_original",)]


def test_current_host_filters_and_scoped_export(client, monkeypatch):
    store = app.store
    source = store.create_collector("Source", "Collect", "https://source.test", "source.test")
    sid, cid = source["id"], source["collectionId"]
    for day, decision in enumerate(("accepted", "rejected"), 1):
        row = output_item(f"id_{decision}", sid, decision, f"2026-01-0{day}", "k", decision=decision)
        seed_items(store, sid, decision, [dict(row, sourceHost=f"{decision}.test")])
    execute = DialectConnection.execute

    def trace(conn, sql, params=()):
        assert "EXISTS (SELECT 1 FROM items" not in sql
        return execute(conn, sql, params)

    monkeypatch.setattr(DialectConnection, "execute", trace)
    latest = store.list_items_cursor(view="entities", source_host="rejected.test")
    accepted = store.list_items_cursor(view="latest_accepted_entities", source_host="accepted.test")
    assert (latest["total"], latest["pendingQualityCount"]) == (1, 1)
    assert (accepted["total"], accepted["pendingQualityCount"]) == (1, 0)
    scoped = dict(view="entities", collection_id=cid, allowed_ids=[cid])
    assert [item["id"] for item in store.iter_items_export(**scoped)] == ["id_rejected"]
    assert not list(store.iter_items_export(**{**scoped, "allowed_ids": ["another"]}))
