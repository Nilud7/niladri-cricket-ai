"""Deterministic answer text for results that do not need a model.

A single-row result (one strike rate, one count) is described with a fixed
template. That costs no model call, which matters on a free tier, and it can
never misquote a number because the numbers are copied, not generated.

The strings here are fixed user-interface messages, not prompts.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.db import QueryResult

NO_DATA_ANSWER = (
    "No matching data was found. Check the spelling of names, the year, and whether "
    "the data covers what you asked about."
)
SMALL_SAMPLE_BALLS = 30
_MAX_KEY_NUMBERS = 5


def is_effectively_empty(result: QueryResult) -> bool:
    """True when the query matched nothing.

    An aggregate over zero rows still returns one row (``SUM`` gives NULL,
    ``COUNT`` gives 0), so "no rows" is not a sufficient test.
    """
    if not result.rows:
        return True
    return len(result.rows) == 1 and all(value in (None, 0) for value in result.rows[0])


def humanize(column: str) -> str:
    """Turn a snake_case column alias into words: ``strike_rate`` -> ``strike rate``."""
    return column.replace("_", " ").strip()


def format_value(value: Any) -> str:
    """Render one cell for a sentence."""
    if value is None:
        return "not available"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def single_row_answer(
    result: QueryResult, subject: str | None = None
) -> tuple[str, list[dict[str, str]]]:
    """Describe a one-row result. Returns ``(answer, key_numbers)``.

    ``subject`` (e.g. the resolved player name) is put in front when the row
    itself names nobody, so "strike rate: 178.72" becomes
    "V Kohli: strike rate 178.72, ...". Filters such as phase or season are
    not restated: the SQL beside the answer shows them exactly.
    """
    row = result.rows[0]
    parts = [
        f"{humanize(column)} {format_value(value)}"
        for column, value in zip(result.columns, row, strict=True)
    ]
    body = ", ".join(parts) + "."
    names_someone = any(isinstance(value, str) for value in row)
    lead = f"{subject}: " if subject and not names_someone else ""
    answer = lead + body if lead else body[0].upper() + body[1:]
    key_numbers = [
        {"label": humanize(column), "value": format_value(value)}
        for column, value in zip(result.columns, row, strict=True)
        if _is_number(value)
    ][:_MAX_KEY_NUMBERS]
    return answer, key_numbers


def table_fallback_answer(result: QueryResult) -> str:
    """Used for multi-row results when no model summary is available.

    The row count is not restated: the table heading shows it, and
    :func:`truncation_caveats` reports rows the app cut off.
    """
    return "The results are in the table below."


def truncation_caveats(result: QueryResult) -> list[str]:
    """A caveat only when the app itself cut rows off (the ``max_rows`` cap).

    A ``LIMIT`` the query asked for (a top-10 list) is the answer, not a
    truncation, and gets no caveat.
    """
    if not result.truncated:
        return []
    return [
        f"Only the first {len(result.rows)} rows are shown: more rows matched. "
        "Add a filter to narrow the question."
    ]


# Row-count filler a summary model tends to add. The table heading already
# shows the count, and real truncation gets its own caveat from the code.
_ROWS = r"\d[\d,]*\s+(?:rows?|entries|results|records)"
_FILLER_SENTENCE = re.compile(
    r"\b(?:table|result|results|query|data|list)\s+"
    r"(?:contains|contained|has|had|have|returned|returns|includes|included|shows|showed|lists)\s+"
    + _ROWS
    + r"|\bonly\s+the\s+(?:first|top)\s+"
    + _ROWS
    + r"\s+(?:are|is|were|was)\s+(?:shown|displayed|listed|included|returned)",
    re.IGNORECASE,
)
_FILLER_CLAUSE = re.compile(
    r",?\s+(?:and|but|though|although)\s+only\s+the\s+(?:first|top)\s+"
    + _ROWS
    + r"\s+(?:are|is|were|was)\s+(?:shown|displayed|listed|included|returned)",
    re.IGNORECASE,
)
# A sentence ends at . ! or ? followed by a space; "178.72" is not split.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def strip_row_count_filler(text: str) -> str:
    """Remove "The table contains N rows." and "...only the first N rows are
    shown." from a model-written summary or caveat. Anything else is kept."""
    kept: list[str] = []
    for sentence in _SENTENCE_END.split(text.strip()):
        trimmed = _FILLER_CLAUSE.sub("", sentence)
        if _FILLER_SENTENCE.search(trimmed):
            continue
        if trimmed:
            kept.append(trimmed)
    return " ".join(kept)


def sample_caveats(result: QueryResult) -> list[str]:
    """Warn when a single-row figure rests on very few balls."""
    if len(result.rows) != 1:
        return []
    for column, value in zip(result.columns, result.rows[0], strict=True):
        is_ball_count = column == "balls" or column.endswith("_balls") or column == "balls_faced"
        if is_ball_count and _is_number(value) and 0 < value < SMALL_SAMPLE_BALLS:
            return [f"Small sample: this rests on only {value} balls."]
    return []


def numeric_values(result: QueryResult, limit: int) -> list[float]:
    """Every number in the first ``limit`` rows, for grounding checks."""
    values: list[float] = [float(len(result.rows))]
    for row in result.rows[:limit]:
        values.extend(float(value) for value in row if _is_number(value))
    return values
