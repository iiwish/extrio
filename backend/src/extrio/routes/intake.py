"""Import receipts with live exploration state from the existing AI queue."""

from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, Header, Query, Request

from extrio import access_profiles, network_controls
from extrio.collection_workflows import lock_collector
from extrio.collector_lifecycle import LifecycleError
from extrio.routes import dependencies as deps
from extrio.routes.common import RequestBody, platform_error, read_contract_body, replay, require_idempotency
from extrio.routes.rules import ActiveExploration, enqueue_exploration
from extrio.source_requests import SENSITIVE
from extrio.store import stable_id, utc_now
from extrio.workspace_pagination import pagination

router = APIRouter()


def public_entry(url):
    """Never retain credentials in rejected-row receipts or queue credential-bearing URLs."""
    if not isinstance(url, str) or len(url) > 8192:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme in {"http", "https"} and bool(parts.hostname)
            and parts.username is None and parts.password is None and "@" not in parts.netloc
            and not parts.fragment and "\\" not in url
            and not any(ord(char) < 32 for char in url)
            and not any(SENSITIVE.search(key) for key, _ in parse_qsl(parts.query, keep_blank_values=True)))


def _enqueue(db, request, collector):
    try:
        operation = enqueue_exploration(db, collector, request)
    except ActiveExploration:
        return "failed", None, "OPERATION_ALREADY_ACTIVE"
    except (LifecycleError, network_controls.NetworkError, access_profiles.ProfileError) as exc:
        return "failed", None, exc.code
    return "exploring", operation["aiRunId"], None


def save_intake(db, request, body, imported):
    batch_id = stable_id("intake", length=32)
    now = utc_now()
    auto = body.get("autoExplore", True)
    db.conn.execute(
        """INSERT INTO intake_batches(id,collection_id,name,created_by,auto_explore,total_count,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (batch_id, imported["collectionId"], body.get("name", imported["collectionName"]).strip(),
         request.state.auth_user["id"], auto, imported["total"], now, now),
    )
    for index, result in enumerate(imported["results"]):
        collector = result["collector"]
        run_id = error = collector_id = None
        if collector:
            collector_id = collector["id"]
            url = collector["sourceUrl"]
            status = "created"
            if auto:
                status, run_id, error = _enqueue(db, request, collector)
        else:
            error = result["error"]["message"]
            code = result["error"]["code"]
            status = "duplicate" if code in {"SOURCE_ALREADY_EXISTS", "DUPLICATE_IN_BATCH"} else "invalid"
            url = result["sourceUrl"] if public_entry(result["sourceUrl"]) else ""
        db.conn.execute(
            """INSERT INTO intake_batch_items(id,batch_id,position,source_url,collector_id,status,ai_run_id,
               error_message,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (stable_id("intake_item", length=32), batch_id, index, url, collector_id, status, run_id, error, now, now),
        )
    return _detail(db, batch_id)


def _summaries(db, rows, *, details=False):
    batches = {}
    for row in rows:
        summary = {
            "id": row["id"], "name": row["name"], "createdBy": row["created_by"],
            "collectionId": row["collection_id"], "autoExplore": bool(row["auto_explore"]),
            "createdAt": row["created_at"], "updatedAt": row["updated_at"],
            "counts": {"total": row["total_count"], "created": 0, "exploring": 0, "readyForReview": 0,
                       "failed": 0, "duplicate": 0, "invalid": 0},
        }
        if details:
            summary["items"] = []
        batches[row["id"]] = summary
    if not batches:
        return []
    extract = db.dialect.json_extract_text
    # Include manual exploration of an initially unqueued source or a later manual retry.
    columns = "i.*" if details else "i.batch_id, i.status, i.updated_at"
    items = db.conn.export_cursor(
        f"""SELECT {columns}, a.id AS run_id, a.updated_at AS run_updated,
                   {extract('a.data', 'status')} AS run_status, {extract('c.data', 'status')} AS collector_status,
                   d.deleted_at
            FROM intake_batch_items i LEFT JOIN collectors c ON c.id=i.collector_id
            LEFT JOIN deleted_collectors d ON d.id=c.id
            LEFT JOIN ai_runs a ON a.id=(
                SELECT latest.id FROM ai_runs latest WHERE latest.collector_id=i.collector_id
                AND {extract('latest.data', 'kind')}='rule_generation'
                AND {extract('latest.data', 'sourceUrl')}=i.source_url
                ORDER BY latest.created_at DESC, latest.id DESC LIMIT 1)
            WHERE i.batch_id IN ({','.join('?' for _ in batches)}) ORDER BY i.batch_id,i.position""",
        tuple(batches),
    )
    for item in items:
        batch = batches[item["batch_id"]]
        status = item["status"]
        if status not in {"duplicate", "invalid"}:
            if item["deleted_at"] or not item["collector_status"]:
                status = "failed"
            elif item["run_status"] in {"queued", "running"} or item["collector_status"] == "exploring":
                status = "exploring"
            elif item["collector_status"] in {"ready_review", "published"} or item["run_status"] == "succeeded":
                status = "ready_for_review"
            elif item["run_status"]:
                status = "failed"
        updated = max(item["updated_at"], item["run_updated"] or "", item["deleted_at"] or "")
        batch["updatedAt"] = max(batch["updatedAt"], updated)
        batch["counts"]["readyForReview" if status == "ready_for_review" else status] += 1
        if details:
            error = item["error_message"]
            if status == "failed":
                error = "COLLECTOR_NOT_FOUND" if item["deleted_at"] else error or "探索失败或已取消"
            elif status not in {"invalid", "duplicate"}:
                error = None
            batch["items"].append({
                "id": item["id"], "sourceUrl": item["source_url"], "collectorId": item["collector_id"],
                "status": status, "aiRunId": item["run_id"], "errorMessage": error,
                "createdAt": item["created_at"], "updatedAt": updated,
            })
    items.close()
    return list(batches.values())


def _detail(db, batch_id):
    row = db.conn.execute("SELECT * FROM intake_batches WHERE id=?", (batch_id,)).fetchone()
    return _summaries(db, [row], details=True)[0] if row else None


@router.get("/api/v1/intake-batches")
def list_intake_batches(page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200)):
    store = deps.services.store
    with store.read_transaction() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM intake_batches").fetchone()["n"]
        info = pagination(total, page, limit)
        rows = conn.execute("SELECT * FROM intake_batches ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                            (limit, (info["page"] - 1) * limit)).fetchall()
        return {"items": _summaries(store.with_connection(conn), rows), "pagination": info}


@router.get("/api/v1/intake-batches/{batch_id}")
def get_intake_batch(request: Request, batch_id: str):
    store = deps.services.store
    with store.read_transaction() as conn:
        value = _detail(store.with_connection(conn), batch_id)
        return value or platform_error(request, "INTAKE_BATCH_NOT_FOUND", "导入批次不存在", 404)


@router.post("/api/v1/intake-batches/{batch_id}/retry-failed")
def retry_failed(request: Request, batch_id: str, raw_body: RequestBody,
                 idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    if error := require_idempotency(request, idempotency_key):
        return error
    if raw_body.strip():
        _, error = read_contract_body(request, raw_body, required=set())
        if error:
            return error
    scope = f"POST:/intake-batches/{batch_id}/retry-failed"
    with deps.services.store.command(source_work=True) as db:
        if found := replay(scope, idempotency_key, {}, request, db=db):
            return found
        batch = _detail(db, batch_id)
        if not batch:
            return platform_error(request, "INTAKE_BATCH_NOT_FOUND", "导入批次不存在", 404)
        failed = (item for item in batch["items"] if item["status"] == "failed" and item["collectorId"])
        updated_at = None
        for item in sorted(failed, key=lambda item: item["collectorId"]):
            try:
                lock_collector(db, db.conn, item["collectorId"])
            except LifecycleError:
                continue
            collector = db.get_collector(item["collectorId"])
            if (collector["collectionId"] != batch["collectionId"] or collector["sourceUrl"] != item["sourceUrl"]
                    or collector.get("activeRuleVersion") or collector.get("candidate")):
                continue
            status, run_id, error = _enqueue(db, request, collector)
            updated_at = utc_now()
            db.conn.execute(
                "UPDATE intake_batch_items SET status=?,ai_run_id=?,error_message=?,updated_at=? WHERE id=?",
                (status, run_id, error, updated_at, item["id"]),
            )
        if updated_at is not None:
            db.conn.execute("UPDATE intake_batches SET updated_at=? WHERE id=?", (updated_at, batch_id))
        result = _detail(db, batch_id)
        db.record(scope, idempotency_key, {}, 200, result)
        return result
