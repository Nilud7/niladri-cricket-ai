"""Grounding checks: does generated text stay inside the facts it was given?

These are deliberately simple, deterministic checks. They do not prove a text
is true; they flag the three things a language model most often invents:

* a **number** that appears nowhere in the sources,
* a **capitalised name** that appears nowhere in the sources,
* a **quotation** that is not a verbatim passage of the sources.

Results are advisory warnings shown to a human reviewer. False alarms are
acceptable; silently passing an invented score is not.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from app.core.vocabulary import is_common_word

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
# "1,234" -> "1234" (only when the comma is a thousands separator).
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
# Format names contain digits that are not statistics.
_FORMAT_TOKENS = re.compile(r"\b(?:T20I?s?|U-?19|ODIs?)\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_](?:[^\W_]|['’.\-](?=[^\W_]))*", re.UNICODE)
_POSSESSIVE = re.compile(r"['\u2019]s$")
_QUOTED = re.compile(r"[\"“]([^\"“”]{3,})[\"”]")
# Hashtags are tags, not claims: "#IPL2025" or "#TATAIPL" names nobody.
_HASHTAG = re.compile(r"(?<!\w)#\w+")
_SENTENCE_STOPS = ".!?…:"
# Skipped when looking back for the end of the previous sentence.
_OPENING_MARKS = "\"'“”‘’([{«"

# Ordinary words that clip copy often opens a sentence with ("Check out...",
# "Relive the over"). A sentence-initial capital says nothing about whether a
# word is a name, so these, words in common_words.txt and words the input
# uses in lower case all count as ordinary there. Anything else, such as a
# player's surname, is still checked.
_SENTENCE_OPENERS = frozenset(
    [
        "check",
        "catch",
        "relive",
        "rewind",
        "replay",
        "revisit",
        "enjoy",
        "witness",
        "look",
        "listen",
        "join",
        "follow",
        "grab",
        "stream",
        "tune",
        "meet",
        "take",
        "get",
        "keep",
        "cheer",
        "vote",
        "share",
        "drop",
        "comment",
        "tag",
        "guess",
        "spot",
        "imagine",
        "remember",
        "behold",
        "presenting",
        "introducing",
        "here's",
        "there's",
        "that's",
        "it's",
        "let's",
        "don't",
    ]
)

# Words that stand for a number in cricket copy. Only applied to *sources*, so
# "brings up his fifty" supports a draft that says "50".
_NUMBER_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "hundred": 100,
    "century": 100,
    "ton": 100,
    "half-century": 50,
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "single": 1,
    "double": 2,
    "hat-trick": 3,
    "sixes": 6,
    "fours": 4,
}


@dataclass(frozen=True)
class GroundingReport:
    """Unsupported items found in one piece of generated text."""

    numbers: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    quotes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not (self.numbers or self.names or self.quotes)

    def warnings(self) -> list[str]:
        """Human-readable warnings, one per unsupported item."""
        messages = [f"Number {n} does not appear in the input." for n in self.numbers]
        messages += [f"Name '{n}' does not appear in the input." for n in self.names]
        messages += [f'Quote "{q}" is not a verbatim passage of the input.' for q in self.quotes]
        return messages


def _canonical_number(raw: str) -> str:
    """Normalise a numeric string so '07', '7' and '7.0' compare equal."""
    if "." in raw:
        whole, fraction = raw.split(".", 1)
        fraction = fraction.rstrip("0")
        whole = whole.lstrip("0") or "0"
        return f"{whole}.{fraction}" if fraction else whole
    return raw.lstrip("0") or "0"


def numbers_in(text: str) -> list[str]:
    """Extract the numbers written in ``text`` as canonical strings."""
    cleaned = _FORMAT_TOKENS.sub(" ", text.translate(_DEVANAGARI_DIGITS))
    cleaned = _THOUSANDS.sub("", cleaned)
    return [_canonical_number(match) for match in _NUMBER.findall(cleaned)]


def _words(text: str) -> list[str]:
    return _WORD.findall(text)


def _fold(token: str) -> str:
    """Case-fold a token and trim stray punctuation."""
    return token.casefold().strip(".'\u2019-")


def _split_camel(chunk: str) -> list[str]:
    """Split 'ViratKohli' into ['Virat', 'Kohli']; leaves 'RCB' and 'Kohli' whole."""
    parts: list[str] = []
    start = 0
    for index in range(1, len(chunk)):
        if chunk[index].isupper() and chunk[index - 1].islower():
            parts.append(chunk[start:index])
            start = index
    parts.append(chunk[start:])
    return parts


def _name_parts(word: str) -> list[str]:
    """Break a word into the pieces that could each be a name.

    Handles possessives ("Kohli's"), hyphenated compounds ("Mumbai-based") and
    CamelCase hashtags ("ViratKohli"). Digit-only pieces are dropped because
    numbers are checked separately.
    """
    word = _POSSESSIVE.sub("", word)
    parts: list[str] = []
    for chunk in re.split(r"[-.]", word):
        parts.extend(_split_camel(chunk))
    return [part for part in parts if part and not part.isdigit()]


def _is_supported_name(word: str, supported_terms: set[str]) -> bool:
    """True when every capitalised piece of ``word`` is known or ordinary."""
    for part in _name_parts(word):
        if not part[0].isupper():
            continue  # "based" in "Mumbai-based" is not a name
        folded = _fold(part)
        if folded in supported_terms or is_common_word(folded):
            continue
        return False
    return True


def check_grounding(
    text: str,
    sources: Iterable[str],
    *,
    allowed_numbers: Iterable[str | int | float] = (),
    allowed_terms: Iterable[str] = (),
) -> GroundingReport:
    """Compare generated ``text`` with the material it was allowed to use.

    Args:
        text: The generated copy to check.
        sources: Texts the copy may draw facts from (clip text, gloss, context).
        allowed_numbers: Extra numbers that count as supported (verified stats).
        allowed_terms: Extra names that count as supported (canonical spellings).
    """
    source_text = "\n".join(s for s in sources if s)
    supported_numbers = set(numbers_in(source_text))
    supported_numbers.update(_canonical_number(str(n)) for n in allowed_numbers)
    source_words = _words(source_text)
    for word in source_words:
        value = _NUMBER_WORDS.get(word.casefold())
        if value is not None:
            supported_numbers.add(str(value))

    supported_terms: set[str] = set()
    for word in [*source_words, *(w for term in allowed_terms for w in _words(term))]:
        supported_terms.update(_fold(part) for part in _name_parts(word))

    missing_numbers = _unique(n for n in numbers_in(text) if n not in supported_numbers)
    name_text = _HASHTAG.sub(" ", text)
    lower_case_words = {
        word.casefold() for word in [*source_words, *_words(name_text)] if word.islower()
    }
    missing_names = _unique(
        match.group()
        for match in _WORD.finditer(name_text)
        if match.group()[0].isupper()
        and not _is_supported_name(match.group(), supported_terms)
        and not (
            _starts_sentence(name_text, match.start())
            and _is_ordinary_opener(match.group(), lower_case_words)
        )
    )

    folded_source = _squash(source_text)
    missing_quotes = _unique(
        quote for quote in _QUOTED.findall(text) if _squash(quote) not in folded_source
    )
    return GroundingReport(
        numbers=tuple(missing_numbers),
        names=tuple(missing_names),
        quotes=tuple(missing_quotes),
    )


def _starts_sentence(text: str, start: int) -> bool:
    """True when the word at ``start`` opens the text or a sentence.

    Looks back past spaces, opening quotes and brackets, and symbols such as
    emoji to the previous character that matters.
    """
    for char in reversed(text[:start]):
        if char in "\n\r":
            return True
        if char.isspace() or char in _OPENING_MARKS or unicodedata.category(char)[0] == "S":
            continue
        return char in _SENTENCE_STOPS
    return True


def _is_ordinary_opener(word: str, lower_case_words: set[str]) -> bool:
    """A sentence-initial word that is ordinary once its capital is ignored."""
    folded = _fold(_POSSESSIVE.sub("", word))
    return folded in _SENTENCE_OPENERS or folded in lower_case_words or is_common_word(folded)


def unsupported_numbers(
    text: str, values: Iterable[float | int], *, context: Iterable[str] = ()
) -> list[str]:
    """Numbers in ``text`` that match neither a result value nor the context.

    Used for stats answers: every figure the model quotes must equal a value in
    the result table once that value is rounded to the precision used in the
    text, or must already appear in the question or SQL.
    """
    numeric = [float(v) for v in values]
    context_numbers = set(numbers_in("\n".join(context)))
    missing: list[str] = []
    for number in numbers_in(text):
        if number in context_numbers:
            continue
        decimals = len(number.split(".", 1)[1]) if "." in number else 0
        target = float(number)
        tolerance = 0.5 * 10**-decimals + 1e-9
        if any(abs(value - target) <= tolerance for value in numeric):
            continue
        missing.append(number)
    return _unique(missing)


def _squash(text: str) -> str:
    """Normalise text for verbatim-quote comparison.

    Case, runs of whitespace and punctuation at either end are ignored, so a
    quote that gains a capital letter or a trailing comma when it is moved
    into a sentence still counts as verbatim; the words themselves must match.
    """
    squashed = re.sub(r"\s+", " ", text).strip().casefold()
    return squashed.strip(" .,;:!?'\u2018\u2019")


def _unique(items: Iterable[str]) -> list[str]:
    """De-duplicate while keeping first-seen order."""
    return list(dict.fromkeys(items))
