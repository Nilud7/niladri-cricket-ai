"""Validation rules for clip copy.

Every candidate headline, description and caption passes through
:func:`check_item`, whether it came from the model or from an editor's
keyboard. The result separates two kinds of finding:

* **problems** are hard failures. An item with a problem is never marked
  ready, cannot be approved, and (for model output) triggers a repair call.
* **warnings** are advisory. They flag things a human should look at, such as
  a number that does not appear in the clip, without blocking approval.

Nothing here shortens or rewrites text. Fixing is the model's or the editor's
job; this module only reports.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.validators.grounding import check_grounding
from app.core.validators.text_limits import LimitResult, check_length, normalize
from app.features.clips.language import contains_devanagari

MAX_HASHTAGS = 2
# Line feed, carriage return, vertical tab, form feed, next line, and the
# Unicode line and paragraph separators (written as numbers so that no
# invisible character sits in this file).
_LINE_BREAK_CODES = (0x0A, 0x0D, 0x0B, 0x0C, 0x85, 0x2028, 0x2029)
_LINE_BREAK = re.compile("[" + "".join(re.escape(chr(c)) for c in _LINE_BREAK_CODES) + "]")
_HASHTAG = re.compile(r"(?<!\w)#\w+")
_URL = re.compile(
    r"https?://[^\s]+|www\.[^\s]+|\b[a-z0-9-]+\.(?:com|in|org|net|co|tv|io|app|live)\b(?:/[^\s]*)?",
    re.IGNORECASE,
)
# Words that oversell. Flagged only when the input itself does not use them.
_HYPE_TERMS = (
    "unbelievable",
    "shocking",
    "insane",
    "you won't believe",
    "you wont believe",
    "mind-blowing",
    "jaw-dropping",
    "destroys",
    "humiliates",
)


@dataclass(frozen=True)
class Problem:
    """One hard failure, in a form both people and the repair prompt can use."""

    code: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)

    def for_repair(self) -> dict[str, Any]:
        """Structured feedback for the model (numbers, not prose)."""
        return {"code": self.code, **self.data}


@dataclass(frozen=True)
class ItemCheck:
    """Everything known about one piece of copy after validation."""

    text: str  # normalised text: what is counted, stored and exported
    limit: LimitResult
    problems: tuple[Problem, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class Sources:
    """The material a piece of copy is allowed to draw on."""

    texts: tuple[str, ...]  # clip text, gloss, context values, verified stat sentences
    allowed_numbers: tuple[str, ...] = ()
    allowed_terms: tuple[str, ...] = ()

    @property
    def joined(self) -> str:
        return "\n".join(self.texts)


def urls_in(text: str) -> set[str]:
    """Links found in ``text``, lower-cased and without trailing punctuation."""
    return {match.rstrip(".,;:!?)").lower() for match in _URL.findall(text)}


def check_item(
    field_name: str, raw_text: str, *, limits: Mapping[str, int], sources: Sources
) -> ItemCheck:
    """Validate one piece of copy for the given field.

    Args:
        field_name: ``"headline"``, ``"description"`` or ``"caption"``.
        raw_text: The text exactly as produced or typed.
        limits: Character limits per field, from settings.
        sources: What the text may draw facts from; drives the warnings.
    """
    text = normalize(raw_text)
    limit = check_length(raw_text, limits[field_name])
    problems: list[Problem] = []

    if not text:
        problems.append(Problem("empty", "The text is empty."))
    if not limit.ok:
        problems.append(
            Problem(
                "too_long",
                f"{limit.length} characters; the maximum is {limit.max}. "
                f"Shorten by at least {limit.over_by}.",
                {"length": limit.length, "max": limit.max, "shorten_by_at_least": limit.over_by},
            )
        )
    # Checked on the raw text: normalisation would hide a line break by
    # turning it into a space, and the rule is that it must not be there.
    if field_name == "headline" and _LINE_BREAK.search(raw_text.strip()):
        problems.append(Problem("line_break", "A headline must be a single line."))
    if contains_devanagari(text):
        problems.append(Problem("devanagari", "The text must be in English only."))
    hashtags = _HASHTAG.findall(text)
    if field_name == "caption" and len(hashtags) > MAX_HASHTAGS:
        problems.append(
            Problem(
                "too_many_hashtags",
                f"{len(hashtags)} hashtags; at most {MAX_HASHTAGS} are allowed.",
                {"max_hashtags": MAX_HASHTAGS},
            )
        )
    foreign_urls = urls_in(text) - urls_in(sources.joined)
    if foreign_urls:
        problems.append(
            Problem("url_not_in_input", "The text contains a link that is not in the input.")
        )

    return ItemCheck(
        text=text,
        limit=limit,
        problems=tuple(problems),
        warnings=tuple(_warnings(field_name, text, hashtags, sources)),
    )


def _warnings(field_name: str, text: str, hashtags: list[str], sources: Sources) -> Iterable[str]:
    if field_name != "caption" and hashtags:
        yield f"Hashtags are unusual in a {field_name}."
    report = check_grounding(
        text,
        sources.texts,
        allowed_numbers=sources.allowed_numbers,
        allowed_terms=sources.allowed_terms,
    )
    yield from report.warnings()
    lowered = text.casefold()
    source_text = sources.joined.casefold()
    for term in _HYPE_TERMS:
        if term in lowered and term not in source_text:
            yield f"'{term}' is hype the input does not use."
