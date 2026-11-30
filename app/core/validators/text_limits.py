"""Character-limit checks shared by the clip drafter, its API and its UI.

The counting rule, stated once
------------------------------
The *length* of a text is the number of Unicode code points in its
*normalized* form. Normalization (:func:`normalize`) does three things:

1. applies Unicode NFC, so "e" + combining acute and the precomposed "é"
   count the same;
2. removes invisible control characters (C0/C1 controls, zero-width space,
   word joiner, byte-order mark) that an editor cannot see or delete;
3. collapses every run of whitespace, including line breaks, into one space
   and trims both ends.

Consequences worth knowing: an emoji built from several code points (a family
emoji joined with zero-width joiners, a flag) counts as several characters,
and a Devanagari syllable counts each consonant and vowel sign separately.
Platforms that count differently (weighted or grapheme-based) need their own
limit set via configuration.

``app/static/common.js`` implements the same rule from the same table of code
points; ``tests/clips/test_js_parity.py`` proves the two agree.

Nothing in this module ever shortens text on its own. :func:`suggest_trim`
returns a clearly marked proposal that a human must accept.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

# Code points, written as numbers so nothing invisible hides in this file.
# A (low, high) pair is an inclusive range. app/static/common.js holds the
# same two tables; keep them identical.
_WHITESPACE_CODES: tuple[int | tuple[int, int], ...] = (
    0x09,  # tab
    0x0A,  # line feed
    0x0B,  # vertical tab
    0x0C,  # form feed
    0x0D,  # carriage return
    0x20,  # space
    0x85,  # next line
    0xA0,  # no-break space
    0x1680,  # ogham space mark
    (0x2000, 0x200A),  # en quad .. hair space
    0x2028,  # line separator
    0x2029,  # paragraph separator
    0x202F,  # narrow no-break space
    0x205F,  # medium mathematical space
    0x3000,  # ideographic space
)
_INVISIBLE_CODES: tuple[int | tuple[int, int], ...] = (
    (0x00, 0x08),  # C0 controls before tab
    (0x0E, 0x1F),  # C0 controls after carriage return
    (0x7F, 0x84),  # delete and C1 controls before next line
    (0x86, 0x9F),  # C1 controls after next line
    0x200B,  # zero-width space
    0x2060,  # word joiner
    0xFEFF,  # byte-order mark / zero-width no-break space
)


def _char_class(codes: tuple[int | tuple[int, int], ...]) -> str:
    """Build a regex character class such as ``[\\x09\\x0a...]`` from code points."""
    parts = []
    for code in codes:
        if isinstance(code, tuple):
            parts.append(f"{re.escape(chr(code[0]))}-{re.escape(chr(code[1]))}")
        else:
            parts.append(re.escape(chr(code)))
    return "[" + "".join(parts) + "]"


_WHITESPACE_RUN = re.compile(_char_class(_WHITESPACE_CODES) + "+")
_INVISIBLE_CHARS = re.compile(_char_class(_INVISIBLE_CODES))
_TRAILING_PUNCTUATION = " ,;:-" + chr(0x2013) + chr(0x2014)  # plus en dash and em dash


@dataclass(frozen=True)
class LimitResult:
    """Outcome of checking one text against one limit."""

    ok: bool
    length: int
    max: int
    over_by: int

    def to_dict(self) -> dict[str, int | bool]:
        return {"ok": self.ok, "length": self.length, "max": self.max, "over_by": self.over_by}


@dataclass(frozen=True)
class TrimSuggestion:
    """A proposed shorter text. Always a suggestion, never applied automatically."""

    text: str
    length: int
    is_suggestion: bool = True


def normalize(text: str) -> str:
    """Return the canonical form used for counting and storage."""
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE_CHARS.sub("", text)
    return _WHITESPACE_RUN.sub(" ", text).strip(" ")


def length_of(text: str) -> int:
    """Number of Unicode code points after normalization."""
    return len(normalize(text))


def check_length(text: str, max_chars: int) -> LimitResult:
    """Compare a text's normalized length with ``max_chars``.

    Raises:
        ValueError: If ``max_chars`` is not positive (a configuration bug).
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    length = length_of(text)
    over_by = max(0, length - max_chars)
    return LimitResult(ok=over_by == 0, length=length, max=max_chars, over_by=over_by)


def validate_fields(fields: Mapping[str, str], limits: Mapping[str, int]) -> dict[str, LimitResult]:
    """Check several named fields at once.

    Raises:
        KeyError: If a field has no configured limit; silently skipping it
            would let unchecked text through.
    """
    results: dict[str, LimitResult] = {}
    for name, text in fields.items():
        if name not in limits:
            raise KeyError(f"no character limit configured for field {name!r}")
        results[name] = check_length(text, limits[name])
    return results


def suggest_trim(text: str, max_chars: int) -> TrimSuggestion | None:
    """Propose a version cut at a word boundary, or ``None`` if it already fits."""
    normalized = normalize(text)
    if len(normalized) <= max_chars:
        return None
    cut = normalized[:max_chars]
    # Avoid ending mid-word when there is an earlier space to fall back to.
    if normalized[max_chars] != " " and " " in cut:
        cut = cut[: cut.rindex(" ")]
    cut = cut.rstrip(_TRAILING_PUNCTUATION)
    return TrimSuggestion(text=cut, length=len(cut))
