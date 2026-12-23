import csv
import io
import json
import tempfile
import threading
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Annotated, Any, TextIO

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator
from starlette.background import BackgroundTask

from extrio import snapshots
from extrio.routes import dependencies as deps
from extrio.routes.common import invalid_cursor_error, platform_error
from extrio.store import (
    InvalidCursor,
)

router = APIRouter()


EXPORT_CSV_COLUMNS = (
    "entityKey",
    "revision",
    "decision",
    "changeType",
    "collectorName",
    "sourceHost",
    "sourceUrl",
    "publishedAt",
    "observedAt",
)


def safe_csv_cell(value: Any) -> Any:
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


def export_csv_row(item: dict[str, Any], extracted_columns: list[str]) -> list[Any]:
    row = [item.get(column) for column in EXPORT_CSV_COLUMNS]
    extracted = item.get("extractedData")
    extracted = extracted if isinstance(extracted, dict) else {}
    for column in extracted_columns:
        value = extracted.get(column)
        if value is None or isinstance(value, str):
            row.append(value)
        else:
            row.append(json.dumps(value, ensure_ascii=False))
    return [safe_csv_cell(value) for value in row]


def iter_export_csv(
    snapshot: TextIO,
    columns: list[str],
) -> Iterator[str]:
    yield "\ufeff"
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([safe_csv_cell(column) for column in columns])
    yield buffer.getvalue()
    for line in snapshot:
        item = json.loads(line)
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(export_csv_row(item, columns[len(EXPORT_CSV_COLUMNS) :]))
        yield buffer.getvalue()


def iter_export_jsonl(snapshot: TextIO) -> Iterator[str]:
    yield from snapshot


EXPORT_BYTES_CAP = 256 * 1024 * 1024
EXPORT_SLOTS = threading.BoundedSemaphore(2)


class SnapshotDownload(StreamingResponse):
    """Keep capacity until transfer ends, including disconnects before the first chunk."""

    def __init__(self, stream, filename, media_type, resources):
        def chunks():
            try:
                while chunk := stream.read(1024 * 1024):
                    yield chunk
            finally:
                stream.close()

        super().__init__(chunks(), media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
        self.resources = resources.pop_all()

    async def __call__(self, scope, receive, send):
        with self.resources:
            await super().__call__(scope, receive, send)


ITEM_VIEWS = "^(observations|entities|latest_entities|latest_accepted_entities)$"


def validate_item_fields(groups: list[str] | None) -> list[str] | None:
    if groups is None:
        return None
    if sum(map(len, groups)) > 6500:
        raise ValueError("field projection too long")
    keys = [key.strip() for group in groups for key in group.split(",")]
    if len(keys) > 100 or any(not 1 <= len(key) <= 64 for key in keys):
        raise ValueError("invalid field projection")
    return keys


ItemFields = Annotated[list[str] | None, Query(max_length=100), AfterValidator(validate_item_fields)]


@router.get("/api/v1/items")
def list_items(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None),
    page_number: int | None = Query(None, alias="page", ge=1),
    view: str = Query("observations", pattern=ITEM_VIEWS),
    fields: ItemFields = None,
    compact: bool | None = Query(None),
    include_raw: bool | None = Query(None, alias="includeRaw"),
    include_lineage: bool | None = Query(None, alias="includeLineage"),
    collector_id: str | None = Query(None, alias="collectorId"),
    run_id: str | None = Query(None, alias="runId"),
    decision: str | None = Query(None),
    entity_key: str | None = Query(None, alias="entityKey"),
    source_host: str | None = Query(None, alias="sourceHost"),
    q: str | None = Query(None, max_length=500),
):
    if collector_id is not None and deps.services.store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    if page_number is not None and cursor is not None:
        return platform_error(request, "INVALID_CURSOR", "page 与 cursor 不能同时使用", 400)
    try:
        result = deps.services.store.list_items_cursor(
            allowed_ids=request.state.allowed_ids,
            fields=fields,
            compact=compact if compact is not None else bool(request.state.auth_user.get("agentTokenId")),
            include_raw=include_raw,
            include_lineage=include_lineage,
            limit=limit,
            cursor=cursor,
            page_number=page_number,
            view=view,
            collector_id=collector_id,
            run_id=run_id,
            decision=decision,
            entity_key=entity_key,
            source_host=source_host,
            q=q,
        )
    except InvalidCursor:
        return invalid_cursor_error(request)
    next_cursor = result["nextCursor"]
    return {**result, "page": {"nextCursor": next_cursor}}


@router.get("/api/v1/items/export")
def export_items(
    request: Request,
    format: str = Query(..., pattern="^(csv|jsonl|parquet|duckdb)$"),
    collection_id: str | None = Query(None, alias="collectionId"),
    collector_id: str | None = Query(None, alias="collectorId"),
    run_id: str | None = Query(None, alias="runId"),
    decision: str | None = Query(None),
    entity_key: str | None = Query(None, alias="entityKey"),
    view: str = Query("observations", pattern=ITEM_VIEWS),
    fields: ItemFields = None,
    compact: bool | None = Query(None),
    include_raw: bool | None = Query(None, alias="includeRaw"),
    include_lineage: bool | None = Query(None, alias="includeLineage"),
    source_host: str | None = Query(None, alias="sourceHost"),
    q: str | None = Query(None, max_length=500),
):
    if collector_id is not None and deps.services.store.get_collector(collector_id, include_deleted=True) is None:
        return platform_error(request, "COLLECTOR_NOT_FOUND", "Collector 不存在", 404)
    filters = {
        "collector_id": collector_id,
        "run_id": run_id,
        "decision": decision,
        "entity_key": entity_key,
        "view": view,
        "source_host": source_host,
        "q": q,
    }
    if compact is None:
        compact = bool(request.state.auth_user.get("agentTokenId"))
    if collection_id is not None and not deps.services.store.get_collection(collection_id):
        return platform_error(request, "COLLECTION_NOT_FOUND", "Collection 不存在", 404)
    filters["collection_id"] = collection_id
    filters["allowed_ids"] = request.state.allowed_ids
    if format in {"duckdb", "parquet"}:
        with ExitStack() as resources:
            if not EXPORT_SLOTS.acquire(blocking=False):
                return platform_error(request, "EXPORT_BUSY", "Snapshot export capacity reached. Retry shortly.", 429, retryable=True)
            resources.callback(EXPORT_SLOTS.release)
            scratch = resources.enter_context(tempfile.TemporaryDirectory())
            path = Path(scratch) / f"extrio-items.{format}"
            try:
                snapshots.write_snapshot(
                    deps.services.store, path, fields=fields, **filters, max_rows=deps.services.EXPORT_ITEMS_CAP, max_bytes=EXPORT_BYTES_CAP
                )
            except snapshots.ExportTooLarge:
                return platform_error(request, "EXPORT_TOO_LARGE", "导出范围超过单次导出上限，请缩小过滤条件后重试", 400)
            stream = resources.enter_context(path.open("rb"))
            mime = "application/vnd.apache.parquet" if format == "parquet" else "application/octet-stream"
            return SnapshotDownload(stream, path.name, mime, resources)
    probe = deps.services.store.iter_items_export(
        **filters, fields=fields, compact=compact, include_raw=include_raw, include_lineage=include_lineage
    )
    snapshot = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline="\n")
    count = 0
    byte_count = 0
    extracted_columns: set[str] = set()
    try:
        for item in probe:
            count += 1
            line = json.dumps(item, ensure_ascii=False) + "\n"
            byte_count += len(line.encode("utf-8"))
            if count > deps.services.EXPORT_ITEMS_CAP or byte_count > EXPORT_BYTES_CAP:
                snapshot.close()
                return platform_error(request, "EXPORT_TOO_LARGE", "导出范围超过单次导出上限，请缩小过滤条件后重试", 400)
            snapshot.write(line)
            extracted = item.get("extractedData")
            if isinstance(extracted, dict):
                extracted_columns.update(str(key) for key in extracted)
        snapshot.seek(0)
    except BaseException:
        snapshot.close()
        raise
    finally:
        probe.close()

    if format == "csv":
        columns = [*EXPORT_CSV_COLUMNS, *sorted(extracted_columns)]
        return StreamingResponse(
            iter_export_csv(snapshot, columns),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="extrio-items.csv"'},
            background=BackgroundTask(snapshot.close),
        )
    return StreamingResponse(
        iter_export_jsonl(snapshot),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="extrio-items.jsonl"'},
        background=BackgroundTask(snapshot.close),
    )


@router.get("/api/v1/items/{item_id}")
def get_item(
    item_id: str,
    request: Request,
    view: str = Query("observations", pattern=ITEM_VIEWS),
    fields: ItemFields = None,
    compact: bool | None = Query(None),
    include_raw: bool | None = Query(None, alias="includeRaw"),
    include_lineage: bool | None = Query(None, alias="includeLineage"),
):
    if compact is None:
        compact = bool(request.state.auth_user.get("agentTokenId"))
    item = deps.services.store.get_item(
        item_id, view, entity_history=True, fields=fields, compact=compact, include_raw=include_raw, include_lineage=include_lineage
    )
    if not item:
        return platform_error(request, "ITEM_NOT_FOUND", "Item 或拒绝候选不存在", 404)
    return item
