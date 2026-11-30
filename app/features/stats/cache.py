"""Answer cache for the stats assistant.

Repeating a question (very common in a demo) should cost nothing. Finished
answers are stored in the app-state SQLite file under a key built from the
normalised question, the database version and the prompt versions, so a new
data load or a prompt edit automatically invalidates old entries.

The cache is an optimisation only: any SQLite error is logged and ignored.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import unicodedata
from datetime import UTC, datetime
from typing import Any

from app.core.state import get_state

logger = logging.getLogger(__name__)

MAX_ENTRIES = 500
_SCHEMA_KEY = "stats_cache"
_DDL = """
CREATE TABLE IF NOT EXISTS stats_cache (
    cache_key     TEXT PRIMARY KEY,
    question      TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
"""


def normalise_question(question: str) -> str:
    """Fold case, whitespace and trailing punctuation so near-identical asks share a key."""
    text = unicodedata.normalize("NFC", question).casefold()
    return " ".join(text.split()).rstrip("?.! ")


def make_key(question: str, db_version: str, pipeline_version: str) -> str:
    raw = f"{normalise_question(question)}|{db_version}|{pipeline_version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get(key: str) -> dict[str, Any] | None:
    """Return the cached response for ``key``, or ``None``."""
    try:
        store = get_state()
        store.ensure_schema(_SCHEMA_KEY, _DDL)
        row = store.query_one("SELECT response_json FROM stats_cache WHERE cache_key = ?", (key,))
        return json.loads(row["response_json"]) if row else None
    except (sqlite3.Error, ValueError) as exc:
        logger.warning("stats cache read failed: %s", type(exc).__name__)
        return None


def put(key: str, question: str, response: dict[str, Any]) -> None:
    """Store a response and keep the table within ``MAX_ENTRIES`` rows."""
    try:
        store = get_state()
        store.ensure_schema(_SCHEMA_KEY, _DDL)
        with store.connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO stats_cache "
                "(cache_key, question, response_json, created_at) VALUES (?, ?, ?, ?)",
                (
                    key,
                    question,
                    json.dumps(response, ensure_ascii=False),
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )
            # A public demo must not let the cache grow without bound.
            connection.execute(
                "DELETE FROM stats_cache WHERE cache_key NOT IN ("
                "  SELECT cache_key FROM stats_cache ORDER BY created_at DESC LIMIT ?)",
                (MAX_ENTRIES,),
            )
    except sqlite3.Error as exc:
        logger.warning("stats cache write failed: %s", type(exc).__name__)
