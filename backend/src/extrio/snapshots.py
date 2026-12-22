"""Portable snapshots built from a single operational read transaction."""

from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from extrio.analytics import SCHEMA, flatten
from extrio.store import EXPORT_ITEMS_CAP, NONTERMINAL_RUN_STATUSES, project_item, utc_now

MAX_BYTES = 256 * 1024 * 1024
RANKED = SCHEMA.append(pa.field("current_entity", pa.bool_())).append(pa.field("current_accepted", pa.bool_()))


class ExportTooLarge(Exception):
    pass


def write_snapshot(store, output, *, max_bytes=MAX_BYTES, **filters):
    if output.suffix == ".duckdb":
        with TemporaryDirectory(dir=output.parent) as scratch:
            staging = Path(scratch) / "items.stage.parquet"
            manifest = write_selection(store, staging, portable=True, max_bytes=max_bytes, **filters)
            materialize(output, staging, manifest)
    else:
        write_selection(store, output, portable=False, max_bytes=max_bytes, **filters)
    if output.stat().st_size > max_bytes:
        raise ExportTooLarge


def write_selection(
    store,
    staging,
    *,
    portable,
    collection_id=None,
    allowed_ids=None,
    collector_id=None,
    fields=None,
    view="observations",
    run_id=None,
    decision=None,
    entity_key=None,
    source_host=None,
    q=None,
    max_rows=EXPORT_ITEMS_CAP,
    max_bytes=MAX_BYTES,
):
    schema = RANKED if portable else SCHEMA
    # A Run partition needs only the run index. Entity views rank before search/decision filters.
    ranked = portable or view != "observations"
    clauses, params = store._item_filter_clauses(
        collector_id=None if ranked else collector_id,
        entity_key=None if ranked else entity_key,
        run_id=run_id,
        decision=None if ranked else decision,
        source_host=source_host,
        q=q,
    )
    if allowed_ids:
        from extrio.store import owned_runs_sql
        clauses.append(owned_runs_sql(allowed_ids))
        params.extend(allowed_ids)
    if ranked:
        ranks, scope = store._item_ranks(collection_id=collection_id, collector_id=collector_id, entity_key=entity_key, accepted=True)
        # Match list_items_cursor: quality is independent of both the chosen view and decision.
        if portable:
            pending_where = " AND ".join([*clauses, "entity_rank=1", "outcome='rejected'"])
            pending_sql = f"SELECT COUNT(*) AS n FROM items JOIN ({ranks}) ranked USING (id) WHERE {pending_where}"
            pending_params = (*scope, *params)
        if decision is not None:
            clauses.append("outcome=?")
            params.append(decision)
        clauses.append(store._view_predicate(view))
        sql = f"""SELECT items.*, entity_rank, accepted_rank FROM items JOIN ({ranks}) ranked USING (id)
                  WHERE {" AND ".join(clauses)} ORDER BY observed DESC, entity DESC, items.id DESC"""
        params = (*scope, *params)
    else:
        field = store.dialect.json_extract_text
        if collection_id is not None:
            clauses.append("run_id IN (SELECT resource_id FROM source_history_ownership WHERE resource_type='run' AND collection_id=?)")
            params.append(collection_id)
        sql = f"""SELECT * FROM items WHERE {" AND ".join(clauses) or "TRUE"}
                  ORDER BY {field("data", "observedAt")} DESC, {field("data", "entityKey")} DESC, id DESC"""
    count = size = 0
    with store.read_transaction() as conn, pq.ParquetWriter(staging, schema, compression="zstd") as writer:

        @lru_cache(maxsize=64)
        def run_info(rid):
            run = store.get_run(rid, conn)
            owner = run.get("collectionAttribution") or {}
            run.setdefault("collectionVersion", owner.get("collectionVersion"))
            return run, owner.get("collectionId")

        latest = None
        if portable:
            pending = conn.execute(pending_sql, pending_params).fetchone()["n"]
        cursor = conn.export_cursor(sql, tuple(params))
        while batch := cursor.fetchmany(256):
            rows = []
            for record in batch:
                item = project_item(store._decode(record), fields=fields)
                run, cid = run_info(record["run_id"])
                row = flatten(item, run, cid, record["created_at"])
                if portable:
                    if run["status"] not in NONTERMINAL_RUN_STATUSES:
                        order = (run["startedAtIso"], run["id"])
                        if latest is None or order > latest:
                            latest = order
                    row.update(
                        current_entity=record["entity_rank"] == 1,
                        current_accepted=record["accepted_rank"] == 1 and item["decision"] == "accepted",
                    )
                rows.append(row)
            table = pa.Table.from_pylist(rows, schema=schema)
            count += len(rows)
            size += table.nbytes
            if count > max_rows or size > max_bytes:
                raise ExportTooLarge
            writer.write_table(table)
    if portable:
        return [collection_id, utc_now(), latest[1] if latest else None, count, pending]


def materialize(output, staging, manifest):
    config = {"threads": 1, "memory_limit": "256MB", "temp_directory": str(output.parent)}
    with duckdb.connect(str(output), config=config) as db:
        db.execute("CREATE TEMP TABLE selected AS SELECT * FROM read_parquet(?, hive_partitioning=false)", [str(staging)])
        staging.unlink()
        for name, predicate in (
            ("observations", "TRUE"),
            ("latest_entities", "current_entity"),
            ("latest_accepted_entities", "current_accepted"),
        ):
            db.execute(f"CREATE TABLE {name} AS SELECT * EXCLUDE(current_entity,current_accepted) FROM selected WHERE {predicate}")
        db.execute(
            """CREATE TABLE _extrio_manifest AS SELECT ?::VARCHAR AS collectionId, ? AS exportedAt,
                      ?::VARCHAR AS latestRunId, ? AS rowCount, ? AS pendingQualityCount""",
            manifest,
        )
