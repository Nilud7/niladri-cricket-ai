"""Stats assistant pipeline: question -> SQL -> rows -> plain-English answer.

The steps, in order (each is a small function below):

1. validate the question;
2. resolve names and phrases without a model (``entities.py``);
3. ask the model for one SELECT statement as JSON;
4. pass the SQL through the guard, then run it read-only;
5. on a guard rejection or a database error, ask the model to repair it once;
6. describe the result: a fixed template for single-row results, a model
   summary for tables;
7. cache the finished answer.

At most ``MAX_LLM_CALLS`` model calls are made per question. Safety never
depends on the model following its prompt: whatever SQL it writes is checked
by the guard and executed on a read-only connection.

This module also exposes :func:`verified_stat`, the single function another
feature is allowed to call.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

import yaml

from app import runtime
from app.core import db, llm, prompts
from app.core.db import QueryResult
from app.core.errors import (
    AppError,
    GuardRejected,
    LLMError,
    QueryFailed,
    ServiceMisconfigured,
    Unanswerable,
)
from app.core.http import clean_text
from app.core.logging import current_trace
from app.core.names import load_player_index
from app.core.validators.grounding import unsupported_numbers
from app.core.validators.sql_guard import GuardedSQL, guard
from app.features.stats import answer as answers
from app.features.stats import cache
from app.features.stats.catalog import load_catalog_text, load_reference
from app.features.stats.entities import resolve
from app.features.stats.schema_docs import render_schema_text, schema_for_api, schema_version
from app.features.stats.schemas import AnswerDraft, SqlGeneration

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 500
MAX_LLM_CALLS = 3
ANSWER_ROWS = 50
SQL_MAX_TOKENS = 1024
ANSWER_MAX_TOKENS = 700

_STYLE_COLUMNS = ("bowling_arm", "bowling_category", "bowling_style", "batting_hand")
_STYLE_CAVEAT = "Deliveries involving players whose style is not recorded are excluded."
_STYLE_UNAVAILABLE = (
    "Style data unavailable: the bowling style or batting hand this question depends on "
    "is not recorded for the players involved."
)
_SQL_PROMPTS = ("stats/sql_system", "stats/sql_fewshot", "stats/sql_repair", "stats/answer_system")


class _Budget:
    """Counts model calls so one question can never exceed the cap."""

    def __init__(self, limit: int) -> None:
        self._remaining = limit

    @property
    def available(self) -> bool:
        return self._remaining > 0

    def spend(self) -> None:
        self._remaining -= 1


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------
def ask(question: Any, *, use_cache: bool = True) -> dict[str, Any]:
    """Answer one natural-language question.

    Args:
        question: Raw value from the request body.
        use_cache: The evaluation runner turns this off so every question
            really exercises the model.

    Returns:
        The response body documented for ``POST /api/stats/ask``. ``status`` is
        ``"ok"``, ``"no_data"`` or ``"needs_clarification"``.

    Raises:
        InvalidInput: The question is empty, too long or not plain text.
        Unanswerable: The model judged the data cannot answer it.
        GuardRejected | QueryFailed | QueryTimeout: No runnable query was
            produced within the repair allowance.
        LLMError: The model provider failed after retries and fallbacks.
    """
    trace = current_trace()
    text = clean_text(question, field="question", max_chars=MAX_QUESTION_CHARS)
    settings = runtime.settings()

    with trace.timed("resolve"):
        context = resolve(text)
    if context.needs_clarification:
        clarifying_question, candidates = context.clarification()
        return _response(
            status="needs_clarification",
            question=text,
            clarifying_question=clarifying_question,
            candidates=candidates,
            assumptions=context.assumptions,
        )

    system = _sql_system_prompt(settings.max_rows)
    key = cache.make_key(text, db.db_version(), _pipeline_version())
    if use_cache:
        cached = cache.get(key)
        if cached is not None:
            cached.update(cached=True, timings_ms=dict(trace.timings_ms))
            cached["llm"] = {**cached.get("llm", {}), "calls": 0, "attempts": 0}
            return cached

    payload = {"question": text, "resolved_context": context.to_payload()}
    budget = _Budget(MAX_LLM_CALLS)
    generation = _generate_sql(system, payload, budget)
    repaired: set[str] = set()

    while True:
        if generation.status == "needs_clarification":
            return _response(
                status="needs_clarification",
                question=text,
                clarifying_question=generation.clarifying_question
                or "Could you rephrase the question with a little more detail?",
                assumptions=context.assumptions,
            )
        if generation.status == "unanswerable":
            raise Unanswerable(generation.unanswerable_reason or None)
        try:
            with trace.timed("guard"):
                guarded = guard(generation.sql, max_rows=settings.max_rows)
            with trace.timed("execute"):
                result = db.run_query(guarded)
            break
        except GuardRejected as exc:
            trace.bump("guard_rejections")
            source, error = "guard", exc
        except QueryFailed as exc:
            trace.bump("query_errors")
            source, error = "database", exc
        # A timeout is not repaired: nothing suggests a rewrite would be faster.
        # One repair per failure type, and only while the call budget allows.
        if source in repaired or not budget.available:
            raise error
        repaired.add(source)
        trace.bump("repairs")
        generation = _repair_sql(system, payload, generation.sql, source, error, budget)

    assumptions = _unique([*context.assumptions, *generation.assumptions])
    uses_style = any(column in guarded.sql for column in _STYLE_COLUMNS)
    caveats: list[str] = []
    key_numbers: list[dict[str, str]] = []

    if answers.is_effectively_empty(result):
        status = "no_data"
        answer_text = _STYLE_UNAVAILABLE if uses_style else answers.NO_DATA_ANSWER
    else:
        status = "ok"
        if len(result.rows) == 1:
            answer_text, key_numbers = answers.single_row_answer(result, _subject(context))
            caveats = answers.sample_caveats(result)
        else:
            answer_text, key_numbers, caveats = _summarise(
                text, guarded, result, assumptions, budget
            )
        if uses_style and not any("not recorded" in note.lower() for note in assumptions):
            caveats.append(_STYLE_CAVEAT)
        caveats.extend(answers.truncation_caveats(result))

    response = _response(
        status=status,
        question=text,
        answer=answer_text,
        key_numbers=key_numbers,
        sql=guarded.sql,
        result=result,
        assumptions=assumptions,
        caveats=_without(_unique(caveats), assumptions),
    )
    if use_cache:
        cache.put(key, text, response)
    return response


# --------------------------------------------------------------------------
# Pipeline steps
# --------------------------------------------------------------------------
def _sql_system_prompt(max_rows: int) -> str:
    """Assemble the SQL system prompt from its parts in ``prompts/``."""
    fewshot = prompts.load_prompt("stats/sql_fewshot")
    return prompts.load_prompt(
        "stats/sql_system",
        schema=render_schema_text(),
        catalog=load_catalog_text(),
        fewshot=fewshot.text.strip(),
        max_rows=max_rows,
    ).text


def _pipeline_version() -> str:
    """Hash of everything besides the data that shapes an answer."""
    parts = [f"{name}={prompts.read_front_matter(name)['version']}" for name in _SQL_PROMPTS]
    parts.append(f"schema={schema_version()}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def _generate_sql(system: str, payload: dict[str, Any], budget: _Budget) -> SqlGeneration:
    budget.spend()
    with current_trace().timed("llm_sql"):
        reply = llm.generate(
            system,
            json.dumps(payload, ensure_ascii=False),
            json_schema=SqlGeneration,
            max_tokens=SQL_MAX_TOKENS,
        )
    return SqlGeneration.model_validate(reply.parsed)


def _repair_sql(
    system: str,
    payload: dict[str, Any],
    previous_sql: str,
    source: str,
    error: AppError,
    budget: _Budget,
) -> SqlGeneration:
    """Give the model its failed SQL and the exact error, once."""
    repair_system = system + "\n\n" + prompts.load_prompt("stats/sql_repair").text
    repair_payload = {
        **payload,
        "previous_sql": previous_sql,
        "error_source": source,
        "error": error.detail or error.message,
    }
    return _generate_sql(repair_system, repair_payload, budget)


def _summarise(
    question: str,
    guarded: GuardedSQL,
    result: QueryResult,
    notes: list[str],
    budget: _Budget,
) -> tuple[str, list[dict[str, str]], list[str]]:
    """Ask the model to describe a multi-row result, degrading gracefully.

    If the call budget is spent or the provider fails, the user still gets the
    SQL and the table with a plain fallback sentence; the request does not fail.
    """
    fallback = answers.table_fallback_answer(result)
    if not budget.available:
        return fallback, [], ["A written summary was skipped to stay within the model-call limit."]

    system = prompts.load_prompt("stats/answer_system").text
    payload = {
        "question": question,
        "sql": guarded.sql,
        "columns": result.columns,
        "rows": result.rows[:ANSWER_ROWS],
        "row_count": len(result.rows),
        "notes": notes,
    }
    budget.spend()
    try:
        with current_trace().timed("llm_answer"):
            reply = llm.generate(
                system,
                json.dumps(payload, ensure_ascii=False),
                json_schema=AnswerDraft,
                max_tokens=ANSWER_MAX_TOKENS,
            )
    except LLMError as exc:
        logger.warning("answer summary unavailable: %s", exc.code)
        return fallback, [], [f"A written summary is unavailable right now. {exc.message}"]

    draft = AnswerDraft.model_validate(reply.parsed)
    # The prompt asks for no row-count filler; this enforces it, because a
    # "first 10 rows" caveat on a top-10 answer reads as if data were missing.
    answer_text = answers.strip_row_count_filler(draft.answer) or fallback
    caveats = [kept for c in draft.caveats if (kept := answers.strip_row_count_filler(c))]
    quoted = " ".join([answer_text, *(number.value for number in draft.key_numbers)])
    unverified = unsupported_numbers(
        quoted, answers.numeric_values(result, ANSWER_ROWS), context=[question, guarded.sql]
    )
    if unverified:
        # The model was told to copy numbers; if it did not, say so plainly.
        caveats.append(
            "These figures in the summary could not be matched to the table: "
            + ", ".join(unverified)
            + ". Trust the table."
        )
    return answer_text, [number.model_dump() for number in draft.key_numbers], caveats


def _response(
    *,
    status: str,
    question: str,
    answer: str = "",
    key_numbers: list[dict[str, str]] | None = None,
    sql: str = "",
    result: QueryResult | None = None,
    assumptions: list[str] | None = None,
    caveats: list[str] | None = None,
    clarifying_question: str | None = None,
    candidates: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build the one response shape every outcome shares."""
    trace = current_trace()
    return {
        "status": status,
        "question": question,
        "answer": answer,
        "key_numbers": key_numbers or [],
        "sql": sql,
        "columns": result.columns if result else [],
        "rows": result.rows if result else [],
        "row_count": len(result.rows) if result else 0,
        "truncated": result.truncated if result else False,
        "assumptions": assumptions or [],
        "caveats": caveats or [],
        "clarifying_question": clarifying_question,
        "candidates": candidates or [],
        "llm": {
            **trace.llm_metadata(),
            "repairs": trace.counters.get("repairs", 0),
            "guard_rejections": trace.counters.get("guard_rejections", 0),
        },
        "cached": False,
        "timings_ms": dict(trace.timings_ms),
    }


def _subject(context: Any) -> str | None:
    """The resolved players and teams, to name in a one-row answer."""
    names = [p.player.name for p in context.players]
    names += [name for team in context.teams for name in team.team_names]
    return " and ".join(dict.fromkeys(names)) or None


def _without(items: list[str], shown: list[str]) -> list[str]:
    """Drop items already shown elsewhere (the summary model tends to repeat
    assumptions as caveats). Comparison ignores case and a trailing full stop."""

    def key(text: str) -> str:
        return text.strip().rstrip(".").casefold()

    seen = {key(item) for item in shown}
    return [item for item in items if key(item) not in seen]


def _unique(items: list[str]) -> list[str]:
    """Drop blanks and duplicates, keeping first-seen order."""
    return list(dict.fromkeys(item.strip() for item in items if item and item.strip()))


# --------------------------------------------------------------------------
# Read-only helpers for the UI
# --------------------------------------------------------------------------
def example_questions() -> list[str]:
    """Example questions for the page, from ``prompts/stats/examples.yaml``."""
    path = prompts.prompts_dir() / "stats" / "examples.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ServiceMisconfigured(detail="prompts/stats/examples.yaml is unreadable") from exc
    return [str(item) for item in data.get("examples", [])]


def coverage_line() -> str | None:
    """One line for the page saying which seasons the data covers.

    The years come from the database (the reference is built once per
    database version), never from code: the database is rebuilt from
    Cricsheet on every deploy. ``None`` before the database exists.
    """
    try:
        reference = load_reference()
    except AppError:
        return None
    if not reference.min_year or not reference.max_year:
        return None
    return f"Covers every men's IPL match from {reference.min_year} to {reference.max_year}."


def schema_info() -> dict[str, Any]:
    """View documentation plus data coverage, for the help panel."""
    info: dict[str, Any] = {"views": schema_for_api(), "coverage": None}
    try:
        reference = load_reference()
        info["coverage"] = {
            "first_year": reference.min_year,
            "last_year": reference.max_year,
            "latest_match": reference.as_of,
            "competitions": list(reference.competitions),
        }
    except AppError:
        # The page should still render its help text before the database exists.
        logger.info("schema requested before the database was available")
    return info


# --------------------------------------------------------------------------
# The one function other features may call
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class VerifiedStat:
    """A single number read straight from the database, with its provenance."""

    player: str  # scorecard name
    label: str  # for example "sixes"
    value: int
    text: str  # a sentence safe to hand to a writer, including the as-of date
    as_of: str  # date of the latest match in the database
    sql: str  # the query that produced the value


# situation -> (label, SQL with one ``?`` for the scorecard name, sentence template)
_STAT_QUERIES: dict[str, tuple[str, str, str]] = {
    "six": (
        "sixes",
        "SELECT count(*) FILTER (WHERE is_six) FROM v_balls WHERE batter = ?",
        "{player} has hit {value} sixes",
    ),
    "four": (
        "fours",
        "SELECT count(*) FILTER (WHERE is_four) FROM v_balls WHERE batter = ?",
        "{player} has hit {value} fours",
    ),
    "wicket": (
        "wickets",
        "SELECT count(*) FILTER (WHERE is_bowler_wicket) FROM v_balls WHERE bowler = ?",
        "{player} has taken {value} wickets",
    ),
    "fifty": (
        "scores of 50 or more",
        "SELECT count(*) FROM (SELECT match_id FROM v_balls WHERE batter = ? "
        "GROUP BY match_id HAVING sum(batter_runs) >= 50)",
        "{player} has made {value} scores of 50 or more",
    ),
    "hundred": (
        "hundreds",
        "SELECT count(*) FROM (SELECT match_id FROM v_balls WHERE batter = ? "
        "GROUP BY match_id HAVING sum(batter_runs) >= 100)",
        "{player} has made {value} hundreds",
    ),
    "runs": (
        "runs",
        "SELECT coalesce(sum(batter_runs), 0) FROM v_balls WHERE batter = ?",
        "{player} has scored {value} runs",
    ),
}
VERIFIED_STAT_SITUATIONS = tuple(_STAT_QUERIES)


def verified_stat(player: str, situation: str) -> VerifiedStat | None:
    """Fetch one database-backed career number for a player.

    This is the only function in the stats feature that other features may
    import. It makes no model call: the SQL is fixed and the player name is
    bound as a parameter after being resolved to an exact scorecard name.

    Args:
        player: A player name in any common form ("Rohit Sharma", "RG Sharma").
        situation: One of :data:`VERIFIED_STAT_SITUATIONS`.

    Returns:
        The statistic, or ``None`` when the situation is unknown, the name
        does not resolve to exactly one player, or the value is zero.
    """
    query = _STAT_QUERIES.get(situation)
    if query is None:
        return None
    resolution = load_player_index().resolve(player)
    if resolution.status != "resolved" or resolution.player is None:
        return None
    label, sql, template = query
    record = resolution.player
    value = int(db.run_internal(sql, [record.name]).rows[0][0] or 0)
    if value <= 0:
        return None
    reference = load_reference()
    scope = (
        f"in {reference.competitions[0]} matches"
        if len(reference.competitions) == 1
        else "across the competitions"
    )
    sentence = template.format(player=record.full_name, value=value)
    return VerifiedStat(
        player=record.name,
        label=label,
        value=value,
        text=f"{sentence} {scope} in this database, up to and including {reference.as_of}.",
        as_of=reference.as_of,
        sql=sql,
    )
