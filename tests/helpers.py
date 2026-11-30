"""Small builders for scripted model replies, shared across test modules."""

from __future__ import annotations

from typing import Any

# A query the fixture database can answer with one row.
STRIKE_RATE_SQL = (
    "SELECT ROUND(100.0 * SUM(batter_runs) / NULLIF(COUNT(*) FILTER (WHERE is_batter_ball), 0), 2) "
    "AS strike_rate, SUM(batter_runs) AS runs, COUNT(*) FILTER (WHERE is_batter_ball) AS balls "
    "FROM v_balls WHERE batter = 'RD Mehta'"
)
# A query that returns several rows, so the pipeline asks for a written summary.
TOP_SCORERS_SQL = (
    "SELECT batter, SUM(batter_runs) AS runs FROM v_balls "
    "GROUP BY batter ORDER BY runs DESC, batter LIMIT 3"
)


def sql_reply(sql: str, assumptions: list[str] | None = None) -> dict[str, Any]:
    """A successful SQL-generation reply."""
    return {
        "status": "ok",
        "sql": sql,
        "assumptions": assumptions or [],
        "clarifying_question": "",
        "unanswerable_reason": "",
    }


def unanswerable_reply(reason: str) -> dict[str, Any]:
    return {
        "status": "unanswerable",
        "sql": "",
        "assumptions": [],
        "clarifying_question": "",
        "unanswerable_reason": reason,
    }


def clarify_reply(question: str) -> dict[str, Any]:
    return {
        "status": "needs_clarification",
        "sql": "",
        "assumptions": [],
        "clarifying_question": question,
        "unanswerable_reason": "",
    }


def answer_reply(
    answer: str, key_numbers: list[dict[str, Any]] | None = None, caveats: list[str] | None = None
) -> dict[str, Any]:
    """A written-summary reply."""
    return {"answer": answer, "key_numbers": key_numbers or [], "caveats": caveats or []}


def draft_item(text: str, angle: str = "moment-led") -> dict[str, Any]:
    return {"text": text, "angle": angle, "facts_used": []}


def draft_reply(
    headlines: list[str] | None = None,
    descriptions: list[str] | None = None,
    captions: list[str] | None = None,
) -> dict[str, Any]:
    """A clip-drafting reply with three items per field unless overridden."""
    return {
        "headlines": [
            draft_item(t)
            for t in (
                headlines
                or [
                    "Mehta clears long-on to reach fifty",
                    "A six brings up the fifty for Mehta",
                    "Mehta reaches fifty with a six",
                ]
            )
        ],
        "descriptions": [
            draft_item(t)
            for t in (
                descriptions
                or [
                    "Rohan Mehta hits a six over long-on to bring up his fifty.",
                    "A six over long-on takes Rohan Mehta to fifty.",
                    "Rohan Mehta goes over long-on for six and reaches fifty.",
                ]
            )
        ],
        "captions": [
            draft_item(t)
            for t in (
                captions
                or [
                    "Over long-on and into the stands. Fifty for Rohan Mehta. #cricket",
                    "Rohan Mehta brings up his fifty with a six.",
                    "Six over long-on, and that is fifty for Rohan Mehta.",
                ]
            )
        ],
    }


CLIP_TEXT = "Rohan Mehta hits a six over long-on in the 18th over to bring up his fifty."
HINDI_CLIP = "रोहन मेहता ने अठारहवें ओवर में लॉन्ग-ऑन के ऊपर से छक्का लगाकर अपना अर्धशतक पूरा किया।"
HINDI_GLOSS = "Rohan Mehta hit a six over long-on in the 18th over to complete his fifty."


def translation_reply(gloss: str = HINDI_GLOSS, players: list[str] | None = None) -> dict[str, Any]:
    names = players if players is not None else ["Rohan Mehta"]
    return {
        "gloss": gloss,
        "entities": [{"text": name, "english": name, "kind": "player"} for name in names],
    }
