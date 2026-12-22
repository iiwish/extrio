"""Dialect shims that let the Extrio store run on SQLite and PostgreSQL.

The store layer is written against a deliberately small SQL subset:

* Every statement is authored with SQLite ``?`` placeholders; the PostgreSQL
  dialect rewrites them to ``%s`` at execution time. SQL templates must
  therefore never contain a literal question mark outside a placeholder.
* JSON payloads are stored as TEXT on SQLite (queried through the json1
  extension) and as ``jsonb`` on PostgreSQL. ``json_param``/``decode_json``
  hide the difference and ``json_extract_text`` supplies the JSON path
  extraction fragment used inside queries.
* Timestamps stay ISO-8601 UTC strings on both dialects so lease expiry,
  schedule, and keyset comparisons behave identically.
* Booleans are INTEGER on SQLite and BOOLEAN on PostgreSQL;
  ``bool_param``/``bool_true`` adapt values and literals.
* ``INSERT OR IGNORE`` becomes ``ON CONFLICT DO NOTHING`` on PostgreSQL, and
  PostgreSQL additionally takes ``FOR UPDATE SKIP LOCKED`` row locks when a
  lease claim runs inside a transaction.
* UPSERT statements use ``ON CONFLICT ... DO UPDATE`` and ``RETURNING``-free
  select-then-update flows only, both of which SQLite and PostgreSQL support.

Connections are wrapped in :class:`DialectConnection` so the store executes
the same SQL against either engine while rows stay indexable by column name
(``sqlite3.Row`` on SQLite, ``dict`` via psycopg's ``dict_row``).

SQLite opens a fresh connection per call (cheap, file-local). PostgreSQL
borrows autocommit connections from a lazily opened per-process
``psycopg_pool.ConnectionPool``; closing a :class:`DialectConnection` returns it
to the pool. Session-scoped state (``pg_advisory_lock``) must use
:meth:`Dialect.connect_dedicated`, which bypasses the pool so the lock is
released when that connection closes.
"""

import json
import os
import re
import sqlite3
import threading
import weakref
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolClosed

SQLITE_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=30000",
)
POSTGRES_URL_SCHEMES = ("postgresql", "postgres")
DEFAULT_POOL_MIN_SIZE = 1
DEFAULT_POOL_MAX_SIZE = 12
DEFAULT_POOL_TIMEOUT_SECONDS = 30.0
MIGRATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_]+$")


def _close_pool(pool: ConnectionPool, pid: int) -> None:
    if pid != os.getpid():
        return
    # Garbage collection may finalize an abandoned dialect on one of the pool's
    # own worker threads, which cannot join itself; close from a helper thread.
    if threading.current_thread() is threading.main_thread():
        pool.close()
    else:
        threading.Thread(target=pool.close, name="extrio-pool-close", daemon=True).start()


class DialectConnection:
    """Thin wrapper normalizing ``execute`` across sqlite3 and psycopg3."""

    def __init__(self, raw: sqlite3.Connection | psycopg.Connection, dialect: "Dialect", release: Any = None):
        self._raw = raw
        self.dialect = dialect
        self._release = release

    @property
    def raw(self) -> sqlite3.Connection | psycopg.Connection:
        if self._raw is None:
            raise RuntimeError("database connection is closed")
        return self._raw

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        return self.raw.execute(self.dialect.translate_sql(sql), self.dialect.translate_params(params))

    def export_cursor(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        """Stream large reads inside the caller's transaction instead of buffering all PostgreSQL rows."""
        if self.dialect.name == "sqlite":
            return self.execute(sql, params)
        cursor = self.raw.cursor(name="extrio_export")
        cursor.execute(self.dialect.translate_sql(sql), self.dialect.translate_params(params))
        return cursor

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        raw, self._raw = self._raw, None
        if raw is None:
            return
        release, self._release = self._release, None
        if release is not None:
            release(raw)
        else:
            raw.close()

    def __enter__(self) -> "DialectConnection":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> bool:
        self.close()
        return False


class Dialect(ABC):
    """Per-engine behavior for connecting, transactions, and SQL fragments."""

    name: str

    @abstractmethod
    def connect(self, database_url: str | None, path: Path) -> DialectConnection:
        """Open a new connection with rows indexable by column name."""

    def connect_dedicated(self, database_url: str | None, path: Path) -> DialectConnection:
        """Open an unshared connection for session-scoped state such as advisory locks."""
        return self.connect(database_url, path)

    def close(self) -> None:  # noqa: B027 - optional hook; only pooled dialects hold resources
        """Release pooled resources held by this dialect."""

    @abstractmethod
    @contextmanager
    def transaction(self, database_url: str | None, path: Path) -> Iterator[DialectConnection]:
        """Yield a connection wrapped in a write transaction."""

    @abstractmethod
    def run_script(self, connection: DialectConnection, script: str) -> None:
        """Execute a multi-statement migration script atomically."""

    @abstractmethod
    def json_param(self, value: Any) -> Any:
        """Encode a JSON payload for a write parameter."""

    @abstractmethod
    def decode_json(self, value: Any) -> Any:
        """Decode a stored JSON payload into Python data."""

    @abstractmethod
    def json_extract_text(self, column: str, key: str) -> str:
        """SQL fragment extracting ``key`` from a JSON column as text."""

    @abstractmethod
    def nocase_equality(self, column: str) -> str:
        """SQL fragment for a case-insensitive ``column = ?`` comparison."""

    @abstractmethod
    def bool_param(self, value: bool) -> Any:
        """Adapt a Python bool for a boolean column."""

    @abstractmethod
    def bool_true(self) -> str:
        """SQL literal representing a true boolean."""

    @abstractmethod
    def insert_or_ignore(self, sql: str) -> str:
        """Rewrite a plain INSERT into an idempotent insert."""

    @abstractmethod
    def row_lock_clause(self) -> str:
        """Suffix locking selected rows against concurrent lease claims."""

    def translate_sql(self, sql: str) -> str:
        return sql

    def translate_params(self, params: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple(params)


class SQLiteDialect(Dialect):
    """Zero-config local profile: stdlib sqlite3 with WAL and json1."""

    name = "sqlite"

    def connect(self, database_url: str | None, path: Path) -> DialectConnection:
        connection = sqlite3.connect(path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        for pragma in SQLITE_PRAGMAS:
            connection.execute(pragma)
        return DialectConnection(connection, self)

    @contextmanager
    def transaction(self, database_url: str | None, path: Path) -> Iterator[DialectConnection]:
        connection = self.connect(database_url, path)
        try:
            connection.raw.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def run_script(self, connection: DialectConnection, script: str) -> None:
        # SQLite cannot disable foreign keys inside a transaction. Migrations
        # may rebuild referenced tables, so briefly disable enforcement and
        # verify the resulting graph before returning the connection to runtime
        # use.
        connection.raw.execute("PRAGMA foreign_keys=OFF")
        try:
            connection.raw.executescript(f"BEGIN;\n{script}\n")
            violations = connection.raw.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"migration left foreign key violations: {violations}")
            connection.raw.commit()
        except Exception:
            connection.raw.rollback()
            raise
        finally:
            connection.raw.execute("PRAGMA foreign_keys=ON")

    def json_param(self, value: Any) -> Any:
        return json.dumps(value, ensure_ascii=False)

    def decode_json(self, value: Any) -> Any:
        return json.loads(value)

    def json_extract_text(self, column: str, key: str) -> str:
        return f"json_extract({column}, '$.{key}')"

    def nocase_equality(self, column: str) -> str:
        return f"{column}=? COLLATE NOCASE"

    def bool_param(self, value: bool) -> Any:
        return int(value)

    def bool_true(self) -> str:
        return "1"

    def insert_or_ignore(self, sql: str) -> str:
        return sql.replace("INSERT INTO", "INSERT OR IGNORE INTO", 1)

    def row_lock_clause(self) -> str:
        return ""


class PostgresDialect(Dialect):
    """Production profile: psycopg3 (sync) against PostgreSQL with jsonb."""

    name = "postgresql"

    def __init__(
        self,
        database_url: str,
        *,
        pool_min_size: int = DEFAULT_POOL_MIN_SIZE,
        pool_max_size: int = DEFAULT_POOL_MAX_SIZE,
        pool_timeout: float = DEFAULT_POOL_TIMEOUT_SECONDS,
    ):
        if pool_min_size < 0 or pool_max_size < 1 or pool_max_size < pool_min_size:
            raise ValueError("PostgreSQL pool sizes require 0 <= min_size <= max_size and max_size >= 1")
        self.database_url = database_url
        self.pool_min_size = pool_min_size
        self.pool_max_size = pool_max_size
        self.pool_timeout = pool_timeout
        self._pool_state: tuple[int, ConnectionPool] | None = None
        self._pool_finalizer: weakref.finalize | None = None
        self._pool_lock = threading.Lock()

    def _get_pool(self) -> ConnectionPool:
        # Open lazily so importing modules (and forking servers) never inherit
        # live sockets; a forked child builds its own pool instead of sharing
        # the parent's connections.
        state, pid = self._pool_state, os.getpid()
        if state is not None and state[0] == pid:
            return state[1]
        with self._pool_lock:
            state = self._pool_state
            if state is None or state[0] != pid:
                pool = ConnectionPool(
                    self.database_url,
                    min_size=self.pool_min_size,
                    max_size=self.pool_max_size,
                    timeout=self.pool_timeout,
                    kwargs={"row_factory": dict_row, "autocommit": True, "connect_timeout": 5},
                    check=ConnectionPool.check_connection,
                    name="extrio",
                    open=True,
                )
                self._pool_finalizer = weakref.finalize(self, _close_pool, pool, pid)
                self._pool_state = state = (pid, pool)
            return state[1]

    def connect(self, database_url: str | None, path: Path) -> DialectConnection:
        pool = self._get_pool()
        try:
            raw = pool.getconn()
        except PoolClosed:
            # close() raced with checkout. Bind release to the replacement.
            pool = self._get_pool()
            raw = pool.getconn()
        return DialectConnection(raw, self, release=pool.putconn)

    def connect_dedicated(self, database_url: str | None, path: Path) -> DialectConnection:
        connection = psycopg.connect(self.database_url, row_factory=dict_row, autocommit=True, connect_timeout=5)
        return DialectConnection(connection, self)

    def close(self) -> None:
        with self._pool_lock:
            state, self._pool_state = self._pool_state, None
            finalizer, self._pool_finalizer = self._pool_finalizer, None
        if finalizer is not None:
            finalizer.detach()
        if state is not None and state[0] == os.getpid():
            state[1].close()

    @contextmanager
    def transaction(self, database_url: str | None, path: Path) -> Iterator[DialectConnection]:
        connection = self.connect(database_url, path)
        try:
            with connection.raw.transaction():
                yield connection
        finally:
            connection.close()

    def run_script(self, connection: DialectConnection, script: str) -> None:
        with connection.raw.transaction():
            connection.raw.execute(script)

    def json_param(self, value: Any) -> Any:
        return Jsonb(value)

    def decode_json(self, value: Any) -> Any:
        return value

    def json_extract_text(self, column: str, key: str) -> str:
        return f"({column}->>'{key}')"

    def nocase_equality(self, column: str) -> str:
        return f"LOWER({column})=LOWER(?)"

    def bool_param(self, value: bool) -> Any:
        return bool(value)

    def bool_true(self) -> str:
        return "TRUE"

    def insert_or_ignore(self, sql: str) -> str:
        return f"{sql} ON CONFLICT DO NOTHING"

    def row_lock_clause(self) -> str:
        return " FOR UPDATE SKIP LOCKED"

    def translate_sql(self, sql: str) -> str:
        return sql.replace("?", "%s")


def resolve_database(database_url: str | None, fallback_path: Path, **pool_options: Any) -> tuple[Dialect, Path]:
    """Resolve EXTRIO_DATABASE_URL into a dialect plus the active SQLite path.

    Unset or empty URLs keep the zero-config SQLite profile at
    ``fallback_path``. ``sqlite:///relative.db`` selects a relative path and
    ``sqlite:////absolute.db`` an absolute one (SQLAlchemy convention). A
    ``postgresql://`` or ``postgres://`` URL selects the PostgreSQL dialect
    and requires a database name in the URL path; ``pool_options`` (``pool_min_size``,
    ``pool_max_size``, ``pool_timeout``) size its connection pool.
    """

    if not database_url:
        return SQLiteDialect(), fallback_path
    scheme = urlparse(database_url).scheme
    if scheme == "sqlite":
        remainder = database_url.split("://", 1)[1] if "://" in database_url else database_url.removeprefix("sqlite:")
        if remainder.startswith("//"):
            raw_path = remainder[1:]
        elif remainder.startswith("/"):
            raw_path = remainder[1:]
        else:
            raw_path = remainder
        path = Path(unquote(raw_path))
        if not str(path):
            raise ValueError("sqlite database URL must include a file path")
        return SQLiteDialect(), path
    if scheme in POSTGRES_URL_SCHEMES:
        database_name = urlparse(database_url).path.strip("/")
        if not database_name:
            raise ValueError("PostgreSQL database URL must include a database name")
        return PostgresDialect(database_url, **pool_options), fallback_path
    raise ValueError(f"unsupported EXTRIO_DATABASE_URL scheme: {scheme!r}")
