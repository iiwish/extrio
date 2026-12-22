"""Administrator-configured Run exports. Only public target labels live in sinks.url."""

import fcntl
import hashlib
import hmac
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg
import pyarrow.parquet as pq
from psycopg.conninfo import conninfo_to_dict

from extrio.analytics import COLUMNS
from extrio.snapshots import write_snapshot

LOCAL = {"parquet_directory_sink", "duckdb_snapshot_sink"}
SEGMENT = r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}"
IDENT = r"[a-z_][a-z0-9_]{0,30}"


def allowed(name, endpoint):
    return endpoint in {value.strip().lower() for value in os.getenv(name, "").split(",") if value.strip()}


class InvalidRun(Exception):
    """The run is missing or cannot belong to this delivery."""


def pg_config(secret):
    if not secret.startswith("postgresql://"):
        raise ValueError
    values = conninfo_to_dict(secret)
    host = values.get("host", "")
    port = values.get("port", "5432")
    if (
        set(values) - {"host", "port", "user", "password", "dbname", "sslmode"}
        or not re.fullmatch(r"[a-zA-Z0-9.-]+", host)
        or not port.isdigit()
        or not allowed("EXTRIO_POSTGRES_SINK_HOSTS", f"{host.lower()}:{port}")
        or not re.fullmatch(SEGMENT, values.get("dbname", ""))
        or not values.get("user")
        or not values.get("password")
        or values.get("sslmode", "require") not in {"require", "verify-ca", "verify-full", "disable"}
    ):
        raise ValueError
    return values | {"port": port, "sslmode": values.get("sslmode", "require")}


@contextmanager
def directory(relative, *, create):
    # Resolve each child via its parent's descriptor. A rename/symlink swap cannot redirect a later open.
    root = os.getenv("EXTRIO_EXPORT_ROOT", "")
    if not os.path.isabs(root) or not re.fullmatch(f"{SEGMENT}(/{SEGMENT})*", relative):
        raise ValueError
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in relative.split("/"):
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    yield None
                    return
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def validate(kind, url, secret, *, existing=False):
    if not isinstance(url, str) or not url or len(url) > 1024:
        raise ValueError
    if kind in LOCAL:
        if secret is not None:
            raise ValueError
        with directory(url, create=False):
            return
    if not isinstance(secret, str) and not (existing and secret is None):
        raise ValueError
    if kind == "postgres_sink":
        if not re.fullmatch(IDENT + r"\." + IDENT, url):
            raise ValueError
        if secret is not None:
            pg_config(secret)
    elif kind == "s3_parquet_sink":
        endpoint = urlsplit(url)
        if (
            endpoint.scheme != "https"
            and not (endpoint.scheme == "http" and endpoint.hostname == "127.0.0.1")
            or not re.fullmatch(r"[a-z0-9.-]+(:[0-9]+)?", endpoint.netloc)
            or not allowed("EXTRIO_S3_SINK_HOSTS", endpoint.netloc)
            or not re.fullmatch(f"/{SEGMENT}(/{SEGMENT})*", endpoint.path)
            or url != f"{endpoint.scheme}://{endpoint.netloc}{endpoint.path}"
            or (secret is not None and not re.fullmatch(r"[A-Za-z0-9_-]+:[^\s:]+", secret))
        ):
            raise ValueError
    else:
        raise ValueError


def postgres(target, secret, path):
    schema, prefix = target.split(".")
    columns = ", ".join(COLUMNS)
    defs = ", ".join(f"{name} TEXT" for name in COLUMNS)
    entity = "_collection_id, _collector_id, _entity_key"
    order = "_observed_at, _created_at, _item_id"
    updates = ", ".join(f"{name}=excluded.{name}" for name in COLUMNS)
    options = "-c statement_timeout=15000 -c lock_timeout=5000 -c search_path=pg_catalog"
    with psycopg.connect(**pg_config(secret), passfile="", connect_timeout=5, tcp_user_timeout=15000, options=options) as db:
        if path is None:
            db.execute("SELECT 1")
            return
        db.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        db.execute(f'CREATE TABLE IF NOT EXISTS "{schema}".{prefix}observations ({defs}, PRIMARY KEY (_item_id))')
        db.execute(f'CREATE TABLE IF NOT EXISTS "{schema}".{prefix}latest_accepted_entities ({defs}, PRIMARY KEY ({entity}))')
        db.execute(f"CREATE TEMP TABLE incoming ({defs}) ON COMMIT DROP")
        with db.cursor().copy(f"COPY incoming ({columns}) FROM STDIN") as copy:
            for batch in pq.ParquetFile(path).iter_batches(batch_size=256):
                for row in batch.to_pylist():
                    copy.write_row([row[name] for name in COLUMNS])
        db.execute(f"""INSERT INTO "{schema}".{prefix}observations SELECT * FROM incoming
                       ON CONFLICT (_item_id) DO UPDATE SET {updates}""")
        db.execute(f"""INSERT INTO "{schema}".{prefix}latest_accepted_entities AS dest
                       SELECT DISTINCT ON ({entity}) * FROM incoming WHERE _decision='accepted'
                       ORDER BY {entity}, _observed_at DESC, _created_at DESC, _item_id DESC
                       ON CONFLICT ({entity}) DO UPDATE SET {updates}
                       WHERE ({", ".join("excluded." + key for key in order.split(", "))})
                           > ({", ".join("dest." + key for key in order.split(", "))})""")


def upload(url, secret, path):
    key, password = secret.split(":")
    endpoint = urlsplit(url)
    region = os.getenv("EXTRIO_S3_SINK_REGION", "us-east-1")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    scope = f"{day}/{region}/s3/aws4_request"
    with path.open("rb") as body:
        digest = hashlib.file_digest(body, "sha256").hexdigest()
        body.seek(0)
        headers = {"host": endpoint.netloc, "x-amz-content-sha256": digest, "x-amz-date": stamp}
        names = ";".join(headers)
        lines = "".join(f"{k}:{v}\n" for k, v in headers.items())
        request = f"PUT\n{endpoint.path}\n\n{lines}\n{names}\n{digest}"
        payload = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(request.encode()).hexdigest()}"
        signature = ("AWS4" + password).encode()
        for value in (day, region, "s3", "aws4_request", payload):
            signature = hmac.digest(signature, value.encode(), "sha256")
        headers["Authorization"] = f"AWS4-HMAC-SHA256 Credential={key}/{scope}, SignedHeaders={names}, Signature={signature.hex()}"
        with httpx.stream("PUT", url, headers=headers, content=body, timeout=10, trust_env=False) as result:
            result.raise_for_status()


def _generation(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_ctime_ns


def publish(fd, path, *, immutable, expected=None):
    staging = "." + uuid.uuid4().hex
    descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        with os.fdopen(descriptor, "wb") as target, path.open("rb") as source:
            shutil.copyfileobj(source, target)
            target.flush()
            if immutable:
                os.fchmod(target.fileno(), 0o400)
            os.fsync(target.fileno())
        if immutable:
            try:
                os.link(staging, path.name, src_dir_fd=fd, dst_dir_fd=fd)
            except FileExistsError:
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(path.name, flags, dir_fd=fd), "rb") as old, path.open("rb") as new:
                    if not stat.S_ISREG(os.fstat(old.fileno()).st_mode):
                        raise ValueError("Expected a regular file") from None
                    if hashlib.file_digest(old, "sha256").digest() != hashlib.file_digest(new, "sha256").digest():
                        raise ValueError("Immutable partition mismatch") from None
        else:
            _lock_directory(fd)
            try:
                if _generation(fd, path.name) != expected:
                    return False
                os.replace(staging, path.name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.fsync(fd)
        return True
    finally:
        try:
            os.unlink(staging, dir_fd=fd)
        except FileNotFoundError:
            pass


def _lock_directory(fd: int, timeout: float = 15.0) -> None:
    # The same directory can be targeted by several sinks and Worker processes.
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("storage directory lock timed out") from None
            time.sleep(min(0.05, remaining))


def deliver(store, sink, event, *, test=False):
    kind, url, secret = sink["type"], sink["url"], sink.get("secret")
    validate(kind, url, secret)
    if test and kind == "postgres_sink":
        return postgres(url, secret, None)
    rid = event.removeprefix("run:")
    collector = sink["collectorId"]
    if not test:
        run = store.get_run(rid) if event.startswith("run:") and re.fullmatch(SEGMENT, rid) else None
        if not run or run["collectorId"] != collector:
            raise InvalidRun
        collection_id = (run.get("collectionAttribution") or {}).get("collectionId")
        if not re.fullmatch(SEGMENT, collection_id or ""):
            raise InvalidRun
    with tempfile.TemporaryDirectory() as scratch:
        if kind in LOCAL:
            with directory(url, create=True) as fd:
                if test:
                    probe = "." + uuid.uuid4().hex
                    os.close(os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd))
                    os.unlink(probe, dir_fd=fd)
                    return
                snapshot = kind == "duckdb_snapshot_sink"
                path = Path(scratch) / (f"{sink['id']}-{collection_id}.duckdb" if snapshot else f"{rid}.parquet")
                # A concurrent snapshot may publish newer data while we build.
                # Rebuild against its generation instead of overwriting blindly.
                # Immutable Run partitions use atomic link without a directory lock.
                for _ in range(3):
                    expected = _generation(fd, path.name) if snapshot else None
                    write_snapshot(
                        store, path, collection_id=collection_id, collector_id=collector, run_id=None if snapshot else rid
                    )
                    if publish(fd, path, immutable=not snapshot, expected=expected):
                        return
                    path.unlink()
                raise RuntimeError("snapshot changed repeatedly during publication")
        path = Path(scratch) / ("_extrio_probe" if test else f"{rid}.parquet")
        if test:
            path.touch()
        else:
            write_snapshot(store, path, collector_id=collector, run_id=rid)
        if kind == "postgres_sink":
            return postgres(url, secret, path)
        upload(f"{url}/{path.name}", secret, path)
