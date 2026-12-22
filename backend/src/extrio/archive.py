"""Offline, non-destructive cold archive with verified, immutable batches."""

import argparse
import hashlib
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from extrio.cli import _assert_stopped
from extrio.config import get_settings
from extrio.instance_guard import instance_lock
from extrio.store import Store, utc_now

SCHEMA = pa.schema([(field, pa.string()) for field in ("item_id", "run_id", "collection_id", "created_at", "item_json")])


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def candidates(store, conn, before):
    ranks, _ = store._item_ranks(accepted=True)
    cursor = conn.export_cursor(f"""SELECT i.*, r.observed, o.collection_id FROM items i JOIN ({ranks}) r ON i.id=r.id
              JOIN source_history_ownership o ON o.resource_type='run' AND o.resource_id=i.run_id
              LEFT JOIN item_archives a ON i.id=a.item_id
              WHERE a.item_id IS NULL AND entity_rank>1 AND (outcome!='accepted' OR accepted_rank>1)
              ORDER BY i.id""")
    while records := cursor.fetchmany(256):
        batch = []
        for row in records:
            if datetime.fromisoformat(row["observed"]).astimezone(UTC) >= before:
                continue
            batch.append(
                {
                    "item_id": row["id"],
                    "run_id": row["run_id"],
                    "collection_id": row["collection_id"],
                    "created_at": row["created_at"],
                    "item_json": json.dumps(store._decode(row), ensure_ascii=False, sort_keys=True),
                }
            )
        if batch:
            yield pa.Table.from_pylist(batch, schema=SCHEMA)


def archive(store, output, before, *, apply=False):
    report = {"before": before.isoformat(), "dryRun": not apply, "rowCount": 0, "bytes": 0}
    with store.transaction() as conn:
        if not apply:
            for batch in candidates(store, conn, before):
                report["rowCount"] += len(batch)
                report["bytes"] += batch.nbytes
            return report
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as scratch:
            stage = Path(scratch) / "archive"
            stage.mkdir(mode=0o700)
            path = stage / "items.parquet"
            with pq.ParquetWriter(path, SCHEMA, compression="zstd") as writer:
                for batch in candidates(store, conn, before):
                    report["rowCount"] += len(batch)
                    report["bytes"] += batch.nbytes
                    writer.write_table(batch)
            if not report["rowCount"]:
                return report
            archive_id = uuid.uuid4().hex
            report.update(archiveId=archive_id, archivedAt=utc_now(), file=path.name, sha256=checksum(path))
            manifest = stage / "archive-manifest.json"
            manifest.write_text(json.dumps(report, indent=2) + "\n")
            for member in (path, manifest):
                member.chmod(0o400)
                with member.open("rb") as stream:
                    os.fsync(stream.fileno())
            verified = sum(batch.num_rows for batch in pq.ParquetFile(path).iter_batches(batch_size=256))
            if verified != report["rowCount"] or checksum(path) != report["sha256"]:
                raise RuntimeError("Archive verification failed")
            target = output / archive_id
            stage.rename(target)
            folder = os.open(output, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
            for batch in pq.ParquetFile(target / path.name).iter_batches(batch_size=256, columns=["item_id"]):
                for item_id in batch.column(0).to_pylist():
                    conn.execute("INSERT INTO item_archives VALUES (?,?,?)", (item_id, archive_id, report["archivedAt"]))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="extrio-archive")
    age = parser.add_mutually_exclusive_group(required=True)
    age.add_argument("--before", type=datetime.fromisoformat)
    age.add_argument("--older-than-days", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.older_than_days is not None and args.older_than_days < 1:
        parser.error("--older-than-days must be positive")
    before = args.before.astimezone(UTC) if args.before else datetime.now(UTC) - timedelta(days=args.older_than_days)
    settings = get_settings()
    with instance_lock(settings.artifact_path, exclusive=True):
        store = Store(settings.database_path)
        try:
            _assert_stopped(store)
            store.initialize(migrate=False)
            print(json.dumps(archive(store, args.output, before, apply=args.apply)))
        finally:
            store.close()


if __name__ == "__main__":
    main()
