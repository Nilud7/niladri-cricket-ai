"""Deterministic answer text for results that do not need a model.

A single-row result (one strike rate, one count) is described with a fixed
template. That costs no model call, which matters on a free tier, and it can
never misquote a number because the numbers are copied, not generated.

The strings here are fixed user-interface messages, not prompts.
"""

from __future__ import annotations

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
    """Used for multi-row results when no model summary is available."""
    count = len(result.rows)
    answer = f"The query returned {count} rows, shown in the table below."
    if result.truncated:
        answer += " More rows matched than can be shown."
    return answer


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
