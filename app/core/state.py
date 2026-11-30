"""The application's only writable store: a small SQLite file.

It holds two kinds of data, each owned by a feature module:

* the stats answer cache (``app/features/stats/cache.py``), and
* clip drafts and editor decisions (``app/features/clips/review_store.py``).

The analytical DuckDB database stays strictly read-only; nothing a user sends
can change cricket data. SQLite is used here because it ships with Python,
needs no server and copes well with small, frequent writes.

Every statement goes through parameter binding. Feature modules must never
build SQL from request data with string formatting.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.config import Settings

_BUSY_TIMEOUT_S = 5.0


class StateStore:
    """Thin helper around ``sqlite3`` that opens one connection per operation.

    Per-operation connections are cheap for SQLite and remove any need to
    share a connection between threads or worker processes.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._initialised: set[str] = set()

    @property
    def path(self) -> Path:
        return self._path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside a transaction (commit on success)."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path, timeout=_BUSY_TIMEOUT_S)
        connection.row_factory = sqlite3.Row
        try:
            # WAL lets readers proceed while a writer is active.
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            with connection:  # commits, or rolls back if the block raises
                yield connection
        finally:
            connection.close()

    def ensure_schema(self, key: str, ddl: str) -> None:
        """Run a feature's ``CREATE TABLE IF NOT EXISTS`` script once per process."""
        if key in self._initialised:
            return
        with self.connect() as connection:
            connection.executescript(ddl)
        self._initialised.add(key)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run one write statement; returns the number of affected rows."""
        with self.connect() as connection:
            return connection.execute(sql, params).rowcount

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None


_default: StateStore | None = None


def configure(settings: Settings) -> StateStore:
    """Create the process-wide store (called by ``create_app``)."""
    global _default
    _default = StateStore(settings.app_state_db)
    return _default


def get_state() -> StateStore:
    if _default is None:
        raise RuntimeError("the state store was used before it was configured")
    return _default
