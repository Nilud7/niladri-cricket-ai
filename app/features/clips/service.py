"""Clip copy drafter pipeline: clip text in, validated English copy out.

The steps for a draft, in order:

1. validate the request;
2. detect the language by script;
3. for Hindi, ask the model for a faithful English gloss and the named
   entities, then map player names to their canonical English spelling;
4. optionally fetch one database-backed statistic (the visible link to the
   stats assistant);
5. ask the model for three headlines, three descriptions and three captions;
6. validate every item against the limits and rules;
7. send failing items back with exact, structured feedback, at most twice;
8. store everything and return it for human review.

Two properties hold throughout: text is never shortened silently (an item
that still fails is marked ``needs_edit`` for the editor), and nothing is
ever published. Approval only makes an item exportable.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from typing import Any

from app import runtime
from app.core import llm, prompts
from app.core.errors import AppError, InvalidInput, LLMBadOutput, LLMError, NotFound
from app.core.logging import current_trace
from app.core.names import load_player_index
from app.core.teams import terms_for_teams_in
from app.core.validators.text_limits import normalize, suggest_trim
from app.features.clips import review_store
from app.features.clips.language import detect_language
from app.features.clips.rules import MAX_HASHTAGS, ItemCheck, Problem, Sources, check_item
from app.features.clips.schemas import (
    ClipDraft,
    DraftRequest,
    RegenerateRequest,
    RepairResult,
    ReviewRequest,
    Translation,
    ValidateRequest,
    parse_request,
)

# The single permitted import from another feature (see docs/ARCHITECTURE.md).
from app.features.stats.service import verified_stat

logger = logging.getLogger(__name__)

MAX_REPAIR_ROUNDS = 2
ITEMS_PER_FIELD = 3
DRAFT_MAX_TOKENS = 2048
TRANSLATE_MAX_TOKENS = 2048
REPAIR_MAX_TOKENS = 1024
DRAFT_TEMPERATURE = 0.4
REPAIR_TEMPERATURE = 0.2

_REPLY_KEYS = {"headline": "headlines", "description": "descriptions", "caption": "captions"}
_ID_PREFIX = {"headline": "h", "description": "d", "caption": "c"}
_SOURCE_KEYS = (
    "clip_text",
    "language",
    "gloss",
    "context",
    "canonical_names",
    "verified_stats",
    "tone",
)
_CLIP_ID = re.compile(r"^[0-9a-f]{32}$")
_OVER_NOTATION = re.compile(r"^(\d{1,2})\.\d$")
# Spreadsheet programs run a cell that starts with one of these as a formula.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


# --------------------------------------------------------------------------
# Public entry points (one per API route)
# --------------------------------------------------------------------------
def limits() -> dict[str, int]:
    """Character limits per field, straight from settings."""
    return dict(runtime.settings().text_limits)


def draft(payload: Any) -> dict[str, Any]:
    """Draft and validate copy for one clip. Body of ``POST /api/clips/draft``."""
    request = parse_request(DraftRequest, payload)
    trace = current_trace()
    notices: list[str] = []

    language = detect_language(request.clip_text, request.language)
    gloss = ""
    names = list(request.context.players)
    if language == "hi":
        translation = _translate(request.clip_text)
        gloss = normalize(translation.gloss)
        if not gloss:
            raise LLMBadOutput(detail="The translation step returned an empty gloss.")
        names = [
            *(e.english.strip() for e in translation.entities if e.kind == "player"),
            *names,
        ]

    canonical, unmatched = _canonical_names(names, notices)
    if unmatched:
        notices.append(
            "These names could not be matched to a player in the database, so check their "
            "spelling: " + ", ".join(unmatched) + "."
        )
    verified = _verified_stats(request, notices)

    sources_payload: dict[str, Any] = {
        "clip_text": request.clip_text,
        "language": language,
        "gloss": gloss,
        "context": request.context.as_facts(),
        "canonical_names": [entry["name"] for entry in canonical if entry["matched"]],
        "verified_stats": [{"text": s["text"], "as_of": s["as_of"]} for s in verified],
        "tone": request.tone,
    }
    with trace.timed("llm_draft"):
        reply = llm.generate(
            _prompt("clips/clip_system"),
            json.dumps(sources_payload, ensure_ascii=False),
            json_schema=ClipDraft,
            temperature=DRAFT_TEMPERATURE,
            max_tokens=DRAFT_MAX_TOKENS,
        )
    items = _build_items(ClipDraft.model_validate(reply.parsed))

    stored_sources = {**sources_payload, "canonical": canonical, "verified": verified}
    sources = _check_sources(stored_sources)
    checks = _repair_loop(items, sources_payload, sources, notices)
    for item in items:
        item["text"] = checks[item["id"]].text  # store the normalised form

    clip_id = review_store.new_clip_id()
    review_store.save_clip(clip_id, language, stored_sources, items)

    rendered = [_item_response(item, checks[item["id"]]) for item in items]
    return {
        "clip_id": clip_id,
        "language": language,
        "gloss": gloss or None,
        # Hindi names that did not match a known player deserve a second look.
        "low_confidence": language == "hi" and bool(unmatched),
        "canonical_names": canonical,
        "verified_stats": verified,
        "notices": notices,
        "headlines": [item for item in rendered if item["field"] == "headline"],
        "descriptions": [item for item in rendered if item["field"] == "description"],
        "captions": [item for item in rendered if item["field"] == "caption"],
        "limits": limits(),
        "llm": {**trace.llm_metadata(), "repair_rounds": trace.counters.get("repair_rounds", 0)},
        "timings_ms": dict(trace.timings_ms),
    }


def validate(payload: Any) -> dict[str, Any]:
    """Check one text against one field's rules. Body of ``POST /api/clips/validate``.

    This is the server-side twin of the live counter in the browser. The text
    is treated as its own source, so only structural rules apply here.
    """
    request = parse_request(ValidateRequest, payload)
    field_limits = limits()
    check = check_item(
        request.field, request.text, limits=field_limits, sources=Sources(texts=(request.text,))
    )
    suggestion = suggest_trim(request.text, field_limits[request.field])
    return {
        **check.limit.to_dict(),
        "ok": check.ok,
        "problems": [problem.message for problem in check.problems],
        # Offered for the editor to accept or ignore; never applied for them.
        "suggestion": suggestion.text if suggestion else None,
    }


def regenerate(payload: Any) -> dict[str, Any]:
    """Replace one candidate with a fresh alternative. ``POST /api/clips/regenerate``."""
    request = parse_request(RegenerateRequest, payload)
    clip = review_store.load_clip(request.clip_id)
    stored = clip.items.get(request.item_id)
    if stored is None or stored.field != request.field:
        raise NotFound("No such item in this clip.")

    sources_payload = {key: clip.sources.get(key) for key in _SOURCE_KEYS}
    sources = _check_sources(clip.sources)
    item = {
        "id": stored.item_id,
        "field": stored.field,
        "text": stored.text,
        "angle": "regenerated",
        "facts_used": [],
        "repairs": 0,
    }
    request_problem = Problem("regenerate", "The editor asked for a new alternative.")
    replacements = _repair_call(sources_payload, [(item, (request_problem,), request.note)])
    if item["id"] not in replacements:
        raise LLMBadOutput(detail="The model did not return a replacement for the item.")
    item["text"] = replacements[item["id"]]

    notices: list[str] = []
    check = _repair_loop([item], sources_payload, sources, notices)[item["id"]]
    item["text"] = check.text
    review_store.replace_item_text(clip.clip_id, item["id"], check.text, item["angle"])
    trace = current_trace()
    return {
        "clip_id": clip.clip_id,
        "item": _item_response(item, check),
        "notices": notices,
        "llm": {**trace.llm_metadata(), "repair_rounds": trace.counters.get("repair_rounds", 0)},
    }


def review(payload: Any) -> dict[str, Any]:
    """Save editor decisions. Body of ``POST /api/clips/review``.

    The server validates again here: the browser's counter is a convenience,
    not a control. An approval that breaks a rule is refused and reported in
    ``invalid``; the rest of the batch is still saved.
    """
    request = parse_request(ReviewRequest, payload)
    item_ids = [decision.item_id for decision in request.decisions]
    if len(set(item_ids)) != len(item_ids):
        raise InvalidInput("Each item may appear only once in a review.")

    clip = review_store.load_clip(request.clip_id)
    sources = _check_sources(clip.sources)
    field_limits = limits()
    to_save: list[tuple[str, str, str, str]] = []
    saved_items: list[dict[str, Any]] = []
    invalid: list[str] = []
    invalid_details: dict[str, list[str]] = {}

    for decision in request.decisions:
        stored = clip.items.get(decision.item_id)
        if stored is None:
            invalid.append(decision.item_id)
            invalid_details[decision.item_id] = ["No such item in this clip."]
            continue
        if decision.outcome == "approved":
            check = check_item(stored.field, decision.text, limits=field_limits, sources=sources)
            if not check.ok:
                invalid.append(decision.item_id)
                invalid_details[decision.item_id] = [p.message for p in check.problems]
                continue
            text = check.text
        else:
            text = normalize(decision.text)
        to_save.append((decision.item_id, stored.text, text, decision.outcome))
        saved_items.append({"item_id": decision.item_id, "text": text, "outcome": decision.outcome})

    return {
        "saved": review_store.record_decisions(clip.clip_id, to_save),
        "invalid": invalid,
        "invalid_details": invalid_details,
        "items": saved_items,
    }


def export(clip_id: str, fmt: str) -> tuple[str, str]:
    """Render approved items. Returns ``(body, mimetype)`` for the route.

    Raises:
        InvalidInput: For an unsupported format.
        NotFound: For an unknown or malformed clip id.
    """
    if fmt not in ("json", "csv"):
        raise InvalidInput("'format' must be 'json' or 'csv'.")
    if not _CLIP_ID.match(clip_id):
        raise NotFound("No clip with that id was found.")
    field_limits = limits()
    items = [
        {
            **item,
            "length": len(item["text"]),
            "max": field_limits[item["field"]],
        }
        for item in review_store.approved_items(clip_id)
    ]
    if fmt == "json":
        body = json.dumps({"clip_id": clip_id, "items": items}, ensure_ascii=False, indent=2)
        return body, "application/json"

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["clip_id", "item_id", "field", "text", "length", "max", "reviewed_at"])
    for item in items:
        writer.writerow(
            [
                clip_id,
                item["item_id"],
                item["field"],
                _csv_safe(item["text"]),
                item["length"],
                item["max"],
                item["reviewed_at"],
            ]
        )
    return buffer.getvalue(), "text/csv"


def review_stats() -> dict[str, int]:
    """How often drafts were approved unchanged, edited or rejected."""
    return review_store.acceptance_summary()


# --------------------------------------------------------------------------
# Pipeline steps
# --------------------------------------------------------------------------
def _prompt(name: str) -> str:
    """Load a clip prompt, injecting the limits from settings."""
    settings = runtime.settings()
    return prompts.load_prompt(
        name,
        headline_max=settings.headline_max,
        description_max=settings.description_max,
        caption_max=settings.caption_max,
        max_hashtags=MAX_HASHTAGS,
    ).text


def _translate(clip_text: str) -> Translation:
    with current_trace().timed("llm_translate"):
        reply = llm.generate(
            prompts.load_prompt("clips/clip_translate_hi").text,
            json.dumps({"clip_text": clip_text}, ensure_ascii=False),
            json_schema=Translation,
            max_tokens=TRANSLATE_MAX_TOKENS,
        )
    return Translation.model_validate(reply.parsed)


def _canonical_names(
    names: list[str], notices: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Map names to their canonical English spelling via the player database.

    Returns ``(entries, unmatched)``. The drafter still works when the cricket
    database is missing; names are then passed through as typed.
    """
    unique_names = list(dict.fromkeys(name for name in names if name))
    if not unique_names:
        return [], []
    try:
        index = load_player_index()
    except AppError:
        notices.append("The player database is unavailable, so names were not checked.")
        return [
            {"mention": n, "name": n, "scorecard_name": None, "matched": False}
            for n in unique_names
        ], []

    entries: list[dict[str, Any]] = []
    unmatched: list[str] = []
    for name in unique_names:
        resolution = index.resolve(name)
        if resolution.status == "resolved" and resolution.player is not None:
            entries.append(
                {
                    "mention": name,
                    "name": resolution.player.full_name,
                    "scorecard_name": resolution.player.name,
                    "matched": True,
                }
            )
        else:
            entries.append(
                {"mention": name, "name": name, "scorecard_name": None, "matched": False}
            )
            unmatched.append(name)
    return entries, unmatched


def _verified_stats(request: DraftRequest, notices: list[str]) -> list[dict[str, Any]]:
    """Fetch at most one database-backed number for the first named player."""
    if not request.verify_stats:
        return []
    context = request.context
    if not context.players or not context.event_type:
        notices.append(
            "No verified stat was added: name a player and choose an event type "
            "(six, four, wicket, fifty or hundred)."
        )
        return []
    try:
        stat = verified_stat(context.players[0], context.event_type)
    except AppError as exc:
        logger.warning("verified stat unavailable: %s", exc.code)
        notices.append("No verified stat was added: the cricket database is unavailable.")
        return []
    if stat is None:
        notices.append(
            f"No verified stat was found for {context.players[0]} ({context.event_type})."
        )
        return []
    return [
        {
            "player": stat.player,
            "label": stat.label,
            "value": stat.value,
            "text": stat.text,
            "as_of": stat.as_of,
            "sql": stat.sql,
        }
    ]


def _build_items(drafted: ClipDraft) -> list[dict[str, Any]]:
    """Flatten the model's reply into working items with stable ids."""
    items: list[dict[str, Any]] = []
    for field_name, key in _REPLY_KEYS.items():
        candidates = [c for c in getattr(drafted, key) if c.text.strip()][:ITEMS_PER_FIELD]
        if not candidates:
            raise LLMBadOutput(detail=f"The model returned no {key}.")
        for number, candidate in enumerate(candidates, start=1):
            items.append(
                {
                    "id": f"{_ID_PREFIX[field_name]}{number}",
                    "field": field_name,
                    "text": candidate.text,
                    "angle": normalize(candidate.angle)[:40],
                    "facts_used": [normalize(f)[:200] for f in candidate.facts_used[:8]],
                    "repairs": 0,
                }
            )
    return items


def _check_sources(stored: dict[str, Any]) -> Sources:
    """Collect everything a draft may legitimately draw facts from."""
    context = stored.get("context") or {}
    texts = [str(stored.get("clip_text") or ""), str(stored.get("gloss") or "")]
    for value in context.values():
        if isinstance(value, list):
            texts.extend(str(entry) for entry in value)
        else:
            texts.append(str(value))
    verified = stored.get("verified") or []
    texts.extend(str(stat["text"]) for stat in verified)

    allowed_numbers = [str(stat["value"]) for stat in verified]
    # Scorers write "17.4" for the fourth ball of the 18th over.
    over = _OVER_NOTATION.match(str(context.get("over") or ""))
    if over:
        allowed_numbers.append(str(int(over.group(1)) + 1))

    allowed_terms: list[str] = []
    for entry in stored.get("canonical") or []:
        allowed_terms.extend(str(v) for v in (entry.get("name"), entry.get("scorecard_name")) if v)
    # A team named in any form supports every other form ("KKR" for
    # "Kolkata Knight Riders").
    allowed_terms.extend(
        terms_for_teams_in(texts, runtime.settings().seed_dir / "team_aliases.csv")
    )
    return Sources(
        texts=tuple(t for t in texts if t),
        allowed_numbers=tuple(allowed_numbers),
        allowed_terms=tuple(allowed_terms),
    )


def _repair_loop(
    items: list[dict[str, Any]],
    sources_payload: dict[str, Any],
    sources: Sources,
    notices: list[str],
) -> dict[str, ItemCheck]:
    """Validate every item and send failures back to the model, at most twice.

    All failing items go in one call per round. That keeps a draft to a
    handful of model calls in the worst case, which matters on a free tier
    with a per-minute request limit.
    """
    field_limits = limits()

    def check(item: dict[str, Any]) -> ItemCheck:
        return check_item(item["field"], item["text"], limits=field_limits, sources=sources)

    checks = {item["id"]: check(item) for item in items}
    for _ in range(MAX_REPAIR_ROUNDS):
        failing = [item for item in items if not checks[item["id"]].ok]
        if not failing:
            break
        try:
            replacements = _repair_call(
                sources_payload, [(item, checks[item["id"]].problems, "") for item in failing]
            )
        except LLMError as exc:
            # The draft is still useful; the editor fixes what the model could not.
            logger.warning("clip repair unavailable: %s", exc.code)
            notices.append(
                "Automatic repair was unavailable, so some items are marked as needing an edit."
            )
            break
        current_trace().bump("repair_rounds")
        for item in failing:
            item["repairs"] += 1
            if item["id"] in replacements:
                item["text"] = replacements[item["id"]]
                checks[item["id"]] = check(item)
    return checks


def _repair_call(
    sources_payload: dict[str, Any],
    entries: list[tuple[dict[str, Any], tuple[Problem, ...], str]],
) -> dict[str, str]:
    """Ask the model to rewrite specific items. Returns ``{item_id: new_text}``."""
    field_limits = limits()
    payload = {
        "sources": sources_payload,
        "items": [
            {
                "id": item["id"],
                "field": item["field"],
                "text": item["text"],
                "max": field_limits[item["field"]],
                "problems": [problem.for_repair() for problem in problems],
                "note": note,
            }
            for item, problems, note in entries
        ],
    }
    with current_trace().timed("llm_repair"):
        reply = llm.generate(
            _prompt("clips/clip_repair"),
            json.dumps(payload, ensure_ascii=False),
            json_schema=RepairResult,
            temperature=REPAIR_TEMPERATURE,
            max_tokens=REPAIR_MAX_TOKENS,
        )
    wanted = {item["id"] for item, _, _ in entries}
    return {
        repaired.id: repaired.text
        for repaired in RepairResult.model_validate(reply.parsed).items
        if repaired.id in wanted and repaired.text.strip()
    }


def _item_response(item: dict[str, Any], check: ItemCheck) -> dict[str, Any]:
    """One candidate as the API returns it."""
    return {
        "id": item["id"],
        "field": item["field"],
        "text": check.text,
        **check.limit.to_dict(),
        "ok": check.ok,
        "status": "ok" if check.ok else "needs_edit",
        "angle": item["angle"],
        "facts_used": item["facts_used"],
        "problems": [problem.message for problem in check.problems],
        "warnings": list(check.warnings),
        "repairs": item["repairs"],
    }


def _csv_safe(text: str) -> str:
    """Neutralise spreadsheet formula injection in an exported cell.

    A caption that begins with "=" or "@" would be executed as a formula when
    the CSV is opened in a spreadsheet. Prefixing an apostrophe makes the
    program treat the cell as text.
    """
    return "'" + text if text.startswith(_CSV_FORMULA_PREFIXES) else text
