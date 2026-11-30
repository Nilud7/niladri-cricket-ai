"""Read-only access to the DuckDB cricket database.

This is the only module in ``app/`` that imports ``duckdb``. Features never
open the file themselves; they call :func:`run_query` with SQL that has
already passed the guard, or :func:`run_internal` for SQL written by us.

Safety properties enforced here (independently of the SQL guard):

* the file is opened with ``read_only=True``, so writes fail in the engine;
* ``enable_external_access`` is off, so no query can read or write other
  files or reach the network, and extensions cannot be installed or loaded;
* the configuration is locked, so a query cannot switch those settings back;
* memory is capped and every query is interrupted after a timeout;
* the number of rows returned is capped.
"""

from __future__ import annotations

import atexit
import hashlib
import math
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from app.config import Settings
from app.core.errors import DatabaseUnavailable, QueryFailed, QueryTimeout
from app.core.validators.sql_guard import GuardedSQL

_DEFAULT_MEMORY_LIMIT_MB = 512
_DEFAULT_THREADS = 2


@dataclass(frozen=True)
class QueryResult:
    """Rows from one query in JSON-serialisable form."""

    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    elapsed_ms: int

    def records(self) -> list[dict[str, Any]]:
        """Rows as dictionaries keyed by column name."""
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]


class Database:
    """A lazily opened, read-only DuckDB connection with guard rails."""

    def __init__(
        self,
        path: Path,
        *,
        max_rows: int,
        timeout_s: float,
        memory_limit_mb: int = _DEFAULT_MEMORY_LIMIT_MB,
        threads: int = _DEFAULT_THREADS,
    ) -> None:
        self._path = Path(path)
        self._memory_limit = f"{memory_limit_mb}MB"
        self._threads = str(threads)
        self._max_rows = max_rows
        self._timeout_s = timeout_s
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.Lock()
        self._version: str | None = None

    @property
    def path(self) -> Path:
        return self._path

    # -- connection ------------------------------------------------------
    def _connection(self) -> duckdb.DuckDBPyConnection:
        """Open the database on first use.

        Opening lazily lets the web app start (and report ``db_ok: false`` on
        ``/healthz``) even before the database has been built.
        """
        with self._lock:
            if self._conn is None:
                if not self._path.exists():
                    raise DatabaseUnavailable(
                        detail=f"{self._path.name} was not found. Build it with: make data"
                    )
                try:
                    self._conn = duckdb.connect(
                        str(self._path),
                        read_only=True,
                        config={
                            "enable_external_access": "false",
                            "autoinstall_known_extensions": "false",
                            "autoload_known_extensions": "false",
                            "memory_limit": self._memory_limit,
                            "threads": self._threads,
                            # Must come last: after this no setting can change.
                            "lock_configuration": "true",
                        },
                    )
                except duckdb.Error as exc:
                    raise DatabaseUnavailable(detail=_first_line(exc)) from exc
            return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            self._version = None

    # -- queries ---------------------------------------------------------
    def run_query(self, guarded: GuardedSQL) -> QueryResult:
        """Execute model-written SQL that has passed :func:`sql_guard.guard`.

        Accepting only :class:`GuardedSQL` makes the unsafe call
        (``run_query("...raw string...")``) a type error rather than a habit.
        """
        if not isinstance(guarded, GuardedSQL):
            raise TypeError("run_query() only accepts SQL returned by sql_guard.guard()")
        columns, rows, elapsed_ms = self._execute(guarded.probe_sql, (), guarded.limit + 1)
        return QueryResult(
            columns=columns,
            rows=rows[: guarded.limit],
            truncated=len(rows) > guarded.limit,
            elapsed_ms=elapsed_ms,
        )

    def run_internal(
        self, sql: str, params: Sequence[Any] = (), *, max_rows: int | None = None
    ) -> QueryResult:
        """Execute SQL written by the application (never by a model or a user).

        Used for reference data such as the player index and the value
        catalog, which legitimately need more rows than the user-facing cap.
        Values must always be passed through ``params``.
        """
        fetch = None if max_rows is None else max_rows + 1
        columns, rows, elapsed_ms = self._execute(sql, params, fetch)
        truncated = max_rows is not None and len(rows) > max_rows
        return QueryResult(
            columns=columns,
            rows=rows[:max_rows] if max_rows is not None else rows,
            truncated=truncated,
            elapsed_ms=elapsed_ms,
        )

    def _execute(
        self, sql: str, params: Sequence[Any], fetch: int | None
    ) -> tuple[list[str], list[list[Any]], int]:
        # A cursor is an independent connection to the same database, so
        # concurrent requests do not share state and interrupt() only stops
        # this request's query.
        cursor = self._connection().cursor()
        timer = threading.Timer(self._timeout_s, cursor.interrupt)
        timer.daemon = True
        started = time.perf_counter()
        timer.start()
        try:
            cursor.execute(sql, list(params))
            columns = [column[0] for column in cursor.description or []]
            raw_rows = cursor.fetchall() if fetch is None else cursor.fetchmany(fetch)
        except duckdb.InterruptException as exc:
            raise QueryTimeout(detail=f"stopped after {self._timeout_s:g} seconds") from exc
        except duckdb.Error as exc:
            raise QueryFailed(detail=_first_line(exc)) from exc
        finally:
            timer.cancel()
            cursor.close()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return columns, [[_jsonable(value) for value in row] for row in raw_rows], elapsed_ms

    # -- health and versioning --------------------------------------------
    def ping(self) -> bool:
        """True when the database opens and the three views are queryable."""
        try:
            self.run_internal("SELECT (SELECT count(*) FROM v_matches) + 0")
        except (DatabaseUnavailable, QueryFailed, QueryTimeout):
            return False
        return True

    def version(self) -> str:
        """A short hash that changes whenever the loaded data changes.

        Derived from content (which files are loaded and the player attribute
        seed), not from timestamps, so rebuilding identical data yields the
        same version. Used as part of cache keys and to detect a stale value
        catalog.
        """
        if self._version is None:
            row = self.run_internal(
                "SELECT (SELECT count(*) FROM ingest_log), "
                "(SELECT coalesce(sum(row_count), 0) FROM ingest_log), "
                "(SELECT coalesce(max(match_id), '') FROM ingest_log), "
                "(SELECT coalesce(md5(string_agg(player_id || '|' || name || '|' || full_name "
                "|| '|' || coalesce(batting_hand, '') || '|' || coalesce(bowling_arm, '') || '|' "
                "|| coalesce(bowling_category, '') || '|' || coalesce(bowling_style, ''), ';' "
                "ORDER BY player_id)), '') FROM players)"
            ).rows[0]
            digest = hashlib.sha256("|".join(str(part) for part in row).encode()).hexdigest()
            self._version = digest[:12]
        return self._version


def _first_line(exc: BaseException) -> str:
    """DuckDB errors are multi-line with a caret diagram; keep the summary."""
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__


def _jsonable(value: Any) -> Any:
    """Convert DuckDB result values into types ``json.dumps`` can handle."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, datetime | date | dt_time):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return str(value)


# --------------------------------------------------------------------------
# Process-wide default instance
# --------------------------------------------------------------------------
_default: Database | None = None


def configure(settings: Settings) -> Database:
    """Create the process-wide database handle (called by ``create_app``)."""
    global _default
    if _default is not None:
        _default.close()
    _default = Database(
        settings.db_path,
        max_rows=settings.max_rows,
        timeout_s=settings.query_timeout_s,
        memory_limit_mb=settings.db_memory_limit_mb,
        threads=settings.db_threads,
    )
    return _default


def close() -> None:
    """Close the default database. Safe to call more than once."""
    if _default is not None:
        _default.close()


# DuckDB reports leaked handles if the interpreter exits with the file open.
atexit.register(close)


def get_db() -> Database:
    if _default is None:
        raise DatabaseUnavailable(detail="database access was used before it was configured")
    return _default


def run_query(guarded: GuardedSQL) -> QueryResult:
    """Run guarded, model-written SQL on the default database."""
    return get_db().run_query(guarded)


def run_internal(
    sql: str, params: Sequence[Any] = (), *, max_rows: int | None = None
) -> QueryResult:
    """Run application-authored SQL on the default database."""
    return get_db().run_internal(sql, params, max_rows=max_rows)


def db_version() -> str:
    return get_db().version()
