"""Portable snapshots built from a single operational read transaction."""

from functools import lru_cache

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from extrio.analytics import SCHEMA, flatten
from extrio.store import EXPORT_ITEMS_CAP, project_item, utc_now

MAX_BYTES = 256 * 1024 * 1024
RANKED = SCHEMA.append(pa.field("current_entity", pa.bool_())).append(pa.field("current_accepted", pa.bool_()))


class ExportTooLarge(Exception):
    pass


def write_snapshot(
    store,
    output,
    *,
    collection_id=None,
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
    portable = output.suffix == ".duckdb"
    schema = RANKED if portable else SCHEMA
    staging = output.with_suffix(".stage.parquet") if portable else output
    # A Run partition needs only the run index. Entity views rank before search/decision filters.
    ranked = portable or view != "observations"
    clauses, params = store._item_filter_clauses(
        collector_id=None if ranked else collector_id,
        entity_key=None if ranked else entity_key,
        run_id=run_id,
        decision=decision,
        source_host=source_host,
        q=q,
    )
    if ranked:
        ranks, scope = store._item_ranks(collection_id=collection_id, collector_id=collector_id, entity_key=entity_key, accepted=True)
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
    with store.connect() as conn, pq.ParquetWriter(staging, schema, compression="zstd") as writer:
        conn.execute("BEGIN" if store.dialect.name == "sqlite" else "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")

        @lru_cache(maxsize=64)
        def run_info(rid):
            run = store.get_run(rid, conn)
            owner = run.get("collectionAttribution") or {}
            run.setdefault("collectionVersion", owner.get("collectionVersion"))
            return run, owner.get("collectionId")

        if portable:
            pending_sql = f"SELECT COUNT(*) AS n FROM ({ranks}) r WHERE entity_rank=1 AND outcome='rejected'"
            pending = conn.execute(pending_sql, scope).fetchone()["n"]
            status = store.dialect.json_extract_text("r.data", "status")
            filters = [f"{status} NOT IN ('queued','running','finalizing')"]
            values = []
            for column, value in (("o.collection_id", collection_id), ("r.collector_id", collector_id), ("r.id", run_id)):
                if value is not None:
                    filters.append(f"{column}=?")
                    values.append(value)
            latest = conn.execute(
                f"""SELECT r.id FROM runs r JOIN source_history_ownership o
                ON o.resource_type='run' AND o.resource_id=r.id WHERE {" AND ".join(filters)}
                ORDER BY r.created_at DESC,r.id DESC LIMIT 1""",
                tuple(values),
            ).fetchone()
        cursor = conn.export_cursor(sql, tuple(params))
        while batch := cursor.fetchmany(256):
            rows = []
            for record in batch:
                item = project_item(store._decode(record), fields=fields)
                run, cid = run_info(record["run_id"])
                row = flatten(item, run, cid, record["created_at"])
                if portable:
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
        with duckdb.connect(str(output), config={"threads": 2}) as db:
            db.execute("CREATE TEMP TABLE selected AS SELECT * FROM read_parquet(?, hive_partitioning=false)", [str(staging)])
            for name, predicate in (
                ("observations", "TRUE"),
                ("latest_entities", "current_entity"),
                ("latest_accepted_entities", "current_accepted"),
            ):
                db.execute(f"CREATE TABLE {name} AS SELECT * EXCLUDE(current_entity,current_accepted) FROM selected WHERE {predicate}")
            db.execute(
                """CREATE TABLE _extrio_manifest AS SELECT ?::VARCHAR AS collectionId, ? AS exportedAt,
                          ?::VARCHAR AS latestRunId, ? AS rowCount, ? AS pendingQualityCount""",
                [collection_id, utc_now(), latest["id"] if latest else None, count, pending],
            )
    if output.stat().st_size > max_bytes:
        raise ExportTooLarge
