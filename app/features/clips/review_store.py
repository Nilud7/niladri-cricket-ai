"""Persistence for clip drafts and editor decisions (SQLite).

Three tables:

* ``clips``        - one row per drafting request, with the exact material the
                     model was shown, so an item can be regenerated later;
* ``clip_items``   - the current text of each candidate;
* ``clip_reviews`` - an append-only log of editor decisions: what the model
                     wrote, what the editor saved and whether it was approved.

The review log is the raw material for measuring how often editors accept a
draft unchanged, edit it, or reject it. Nothing in this module (or anywhere in
the app) publishes copy; approval only makes an item exportable.

All SQL uses bound parameters.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.errors import NotFound
from app.core.state import get_state

MAX_STORED_CLIPS = 2000
_SCHEMA_KEY = "clips"
_DDL = """
CREATE TABLE IF NOT EXISTS clips (
    clip_id      TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    language     TEXT NOT NULL,
    sources_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clip_items (
    clip_id         TEXT NOT NULL REFERENCES clips(clip_id) ON DELETE CASCADE,
    item_id         TEXT NOT NULL,
    field           TEXT NOT NULL,
    text            TEXT NOT NULL,
    angle           TEXT NOT NULL,
    facts_used_json TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (clip_id, item_id)
);
CREATE TABLE IF NOT EXISTS clip_reviews (
    review_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_id       TEXT NOT NULL REFERENCES clips(clip_id) ON DELETE CASCADE,
    item_id       TEXT NOT NULL,
    original_text TEXT NOT NULL,
    edited_text   TEXT NOT NULL,
    outcome       TEXT NOT NULL CHECK (outcome IN ('approved', 'rejected')),
    reviewed_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clip_reviews_clip ON clip_reviews (clip_id, item_id, review_id);
"""


@dataclass(frozen=True)
class StoredItem:
    """One candidate as currently stored."""

    item_id: str
    field: str
    text: str
    angle: str
    facts_used: list[str]
    version: int


@dataclass(frozen=True)
class StoredClip:
    """A drafting request and its candidates."""

    clip_id: str
    language: str
    sources: dict[str, Any]
    items: dict[str, StoredItem]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _store():
    store = get_state()
    store.ensure_schema(_SCHEMA_KEY, _DDL)
    return store


def new_clip_id() -> str:
    """An unguessable identifier; knowing it is the only way to reach a clip."""
    return uuid.uuid4().hex


def save_clip(
    clip_id: str, language: str, sources: dict[str, Any], items: list[dict[str, Any]]
) -> None:
    """Insert a clip and its candidates in one transaction."""
    with _store().connect() as connection:
        connection.execute(
            "INSERT INTO clips (clip_id, created_at, language, sources_json) VALUES (?, ?, ?, ?)",
            (clip_id, _now(), language, json.dumps(sources, ensure_ascii=False)),
        )
        connection.executemany(
            "INSERT INTO clip_items (clip_id, item_id, field, text, angle, facts_used_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    clip_id,
                    item["id"],
                    item["field"],
                    item["text"],
                    item["angle"],
                    json.dumps(item["facts_used"], ensure_ascii=False),
                )
                for item in items
            ],
        )
        # Keep the public demo's storage bounded: drop the oldest clips.
        connection.execute(
            "DELETE FROM clips WHERE clip_id NOT IN ("
            "  SELECT clip_id FROM clips ORDER BY created_at DESC, rowid DESC LIMIT ?)",
            (MAX_STORED_CLIPS,),
        )


def load_clip(clip_id: str) -> StoredClip:
    """Fetch a clip and its current candidates.

    Raises:
        NotFound: If no clip has this id.
    """
    store = _store()
    row = store.query_one(
        "SELECT clip_id, language, sources_json FROM clips WHERE clip_id = ?", (clip_id,)
    )
    if row is None:
        raise NotFound("No clip with that id was found.")
    item_rows = store.query(
        "SELECT item_id, field, text, angle, facts_used_json, version FROM clip_items "
        "WHERE clip_id = ? ORDER BY item_id",
        (clip_id,),
    )
    items = {
        item["item_id"]: StoredItem(
            item_id=item["item_id"],
            field=item["field"],
            text=item["text"],
            angle=item["angle"],
            facts_used=json.loads(item["facts_used_json"]),
            version=item["version"],
        )
        for item in item_rows
    }
    return StoredClip(
        clip_id=row["clip_id"],
        language=row["language"],
        sources=json.loads(row["sources_json"]),
        items=items,
    )


def replace_item_text(clip_id: str, item_id: str, text: str, angle: str) -> int:
    """Store a regenerated candidate. Returns the new version number."""
    with _store().connect() as connection:
        cursor = connection.execute(
            "UPDATE clip_items SET text = ?, angle = ?, version = version + 1 "
            "WHERE clip_id = ? AND item_id = ?",
            (text, angle, clip_id, item_id),
        )
        if cursor.rowcount == 0:
            raise NotFound("No such item in this clip.")
        row = connection.execute(
            "SELECT version FROM clip_items WHERE clip_id = ? AND item_id = ?", (clip_id, item_id)
        ).fetchone()
    return int(row["version"])


def record_decisions(clip_id: str, decisions: list[tuple[str, str, str, str]]) -> int:
    """Append editor decisions.

    Args:
        clip_id: The clip being reviewed.
        decisions: ``(item_id, original_text, edited_text, outcome)`` tuples.

    Returns:
        The number of decisions saved.
    """
    if not decisions:
        return 0
    reviewed_at = _now()
    with _store().connect() as connection:
        connection.executemany(
            "INSERT INTO clip_reviews "
            "(clip_id, item_id, original_text, edited_text, outcome, reviewed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (clip_id, item_id, original, edited, outcome, reviewed_at)
                for item_id, original, edited, outcome in decisions
            ],
        )
    return len(decisions)


def approved_items(clip_id: str) -> list[dict[str, Any]]:
    """Items whose most recent decision is ``approved``, with the saved text.

    Raises:
        NotFound: If no clip has this id.
    """
    clip = load_clip(clip_id)
    rows = _store().query(
        "SELECT r.item_id, r.edited_text, r.reviewed_at FROM clip_reviews AS r "
        "JOIN (SELECT item_id, max(review_id) AS latest FROM clip_reviews "
        "      WHERE clip_id = ? GROUP BY item_id) AS last "
        "  ON last.item_id = r.item_id AND last.latest = r.review_id "
        "WHERE r.clip_id = ? AND r.outcome = 'approved' ORDER BY r.item_id",
        (clip_id, clip_id),
    )
    return [
        {
            "item_id": row["item_id"],
            "field": clip.items[row["item_id"]].field,
            "text": row["edited_text"],
            "reviewed_at": row["reviewed_at"],
        }
        for row in rows
        if row["item_id"] in clip.items
    ]


def acceptance_summary() -> dict[str, int]:
    """Counts of latest decisions across all clips, for evaluation.

    ``approved_unchanged`` is the headline number: how often an editor took
    the model's text exactly as written.
    """
    rows = _store().query(
        "SELECT r.outcome, r.original_text = r.edited_text AS unchanged, count(*) AS n "
        "FROM clip_reviews AS r "
        "JOIN (SELECT clip_id, item_id, max(review_id) AS latest FROM clip_reviews "
        "      GROUP BY clip_id, item_id) AS last "
        "  ON last.clip_id = r.clip_id AND last.item_id = r.item_id AND last.latest = r.review_id "
        "GROUP BY r.outcome, unchanged"
    )
    summary = {"approved_unchanged": 0, "approved_edited": 0, "rejected": 0}
    for row in rows:
        if row["outcome"] == "rejected":
            summary["rejected"] += row["n"]
        elif row["unchanged"]:
            summary["approved_unchanged"] += row["n"]
        else:
            summary["approved_edited"] += row["n"]
    summary["total"] = sum(summary.values())
    return summary
