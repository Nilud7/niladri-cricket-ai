"""Hindi/English detection by script, with no external library.

Hindi is written in Devanagari, a script with its own Unicode block, so the
language of a clip can be told apart from English by counting characters.
A threshold (rather than "any Devanagari at all") lets an English transcript
that quotes one Hindi word stay on the English path, and lets Hindi commentary
that borrows English words ("six", "over") stay on the Hindi path.
"""

from __future__ import annotations

from typing import Literal

Language = Literal["hi", "en"]

HINDI_THRESHOLD = 0.3
# Devanagari (U+0900-U+097F) and Devanagari Extended (U+A8E0-U+A8FF).
_DEVANAGARI_RANGES = ((0x0900, 0x097F), (0xA8E0, 0xA8FF))
# Danda and double danda are punctuation shared with other scripts; digits are
# not evidence of language either.
_DEVANAGARI_NON_LETTERS = frozenset(range(0x0964, 0x0970))


def is_devanagari(char: str) -> bool:
    """True for a Devanagari letter, vowel sign or other script mark."""
    code = ord(char)
    if code in _DEVANAGARI_NON_LETTERS:
        return False
    return any(low <= code <= high for low, high in _DEVANAGARI_RANGES)


def contains_devanagari(text: str) -> bool:
    """True if any Devanagari character (including digits) is present.

    Used to enforce "English only" on generated copy, where even a single
    Devanagari digit is a failure.
    """
    return any(low <= ord(ch) <= high for ch in text for low, high in _DEVANAGARI_RANGES)


def devanagari_ratio(text: str) -> float:
    """Share of script characters that are Devanagari (0.0 when there are none)."""
    devanagari = sum(1 for ch in text if is_devanagari(ch))
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    total = devanagari + latin
    return devanagari / total if total else 0.0


def detect_language(text: str, override: str = "auto") -> Language:
    """Return ``"hi"`` or ``"en"`` for a clip.

    Args:
        text: The clip text.
        override: ``"hi"`` or ``"en"`` to force a language, ``"auto"`` to detect.
    """
    if override in ("hi", "en"):
        return override  # type: ignore[return-value]
    return "hi" if devanagari_ratio(text) >= HINDI_THRESHOLD else "en"
