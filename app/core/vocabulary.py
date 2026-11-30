"""Shared word list: ordinary English and cricket vocabulary.

The list lives in ``common_words.txt`` next to this module so that it can be
edited without touching code. See that file for how it is used.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_WORDS_FILE = Path(__file__).resolve().parent / "common_words.txt"


@lru_cache(maxsize=1)
def common_words() -> frozenset[str]:
    """Return the vocabulary as a set of case-folded words (loaded once)."""
    words: set[str] = set()
    for line in _WORDS_FILE.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#"):
            continue
        words.update(word.casefold() for word in line.split())
    return frozenset(words)


def is_common_word(token: str) -> bool:
    """True when ``token`` is everyday vocabulary rather than a likely name."""
    return token.casefold() in common_words()
