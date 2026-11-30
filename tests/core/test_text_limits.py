"""Character counting: the rule every clip limit rests on."""

from __future__ import annotations

import pytest

from app.core.validators.text_limits import (
    check_length,
    length_of,
    normalize,
    suggest_trim,
    validate_fields,
)

# Built with chr() so that no invisible character sits in this source file.
ZERO_WIDTH_SPACE = chr(0x200B)
ZERO_WIDTH_JOINER = chr(0x200D)
NO_BREAK_SPACE = chr(0xA0)
LINE_SEPARATOR = chr(0x2028)
BYTE_ORDER_MARK = chr(0xFEFF)
COMBINING_ACUTE = chr(0x301)


def test_exactly_at_the_limit_passes_and_one_over_fails():
    at_limit = check_length("x" * 65, 65)
    assert at_limit.ok and at_limit.length == 65 and at_limit.over_by == 0
    over = check_length("x" * 66, 65)
    assert not over.ok and over.length == 66 and over.over_by == 1


def test_over_by_reports_the_exact_excess():
    assert check_length("x" * 72, 65).over_by == 7


def test_surrounding_whitespace_does_not_count():
    assert length_of("   hello   ") == 5
    assert length_of("\n\thello\r\n") == 5


def test_runs_of_whitespace_collapse_to_one_space():
    assert normalize("a  \t b\n\nc") == "a b c"
    assert normalize(f"a{NO_BREAK_SPACE}{NO_BREAK_SPACE}b") == "a b"
    assert normalize(f"a{LINE_SEPARATOR}b") == "a b"


def test_invisible_characters_are_removed():
    assert normalize(f"a{ZERO_WIDTH_SPACE}b") == "ab"
    assert normalize(f"{BYTE_ORDER_MARK}ab") == "ab"
    assert normalize("a\x00b\x07c") == "abc"


def test_combining_marks_are_composed_before_counting():
    # "e" + combining acute becomes one code point under NFC.
    assert length_of("e" + COMBINING_ACUTE) == 1
    assert length_of("caf" + "e" + COMBINING_ACUTE) == 4


def test_devanagari_counts_each_code_point():
    # Three consonants plus two vowel signs: five code points, not three "letters".
    assert length_of("कोहली") == 5
    assert length_of("विराट कोहली") == 11


def test_emoji_outside_the_basic_plane_counts_once():
    assert length_of("six 🏏") == 5


def test_joined_emoji_counts_every_code_point():
    # Documented behaviour: a family emoji is several code points joined by
    # zero-width joiners, and each one counts.
    family = "👨" + ZERO_WIDTH_JOINER + "👩" + ZERO_WIDTH_JOINER + "👧"
    assert length_of(family) == 5


def test_normalisation_is_idempotent():
    messy = f"  a{ZERO_WIDTH_SPACE}  b\n c{NO_BREAK_SPACE} "
    assert normalize(normalize(messy)) == normalize(messy)


def test_non_positive_limit_is_a_configuration_error():
    with pytest.raises(ValueError):
        check_length("x", 0)


def test_validate_fields_checks_each_field_against_its_own_limit():
    results = validate_fields(
        {"headline": "x" * 66, "caption": "x" * 66}, {"headline": 65, "caption": 280}
    )
    assert not results["headline"].ok
    assert results["caption"].ok


def test_validate_fields_refuses_a_field_without_a_limit():
    with pytest.raises(KeyError):
        validate_fields({"title": "x"}, {"headline": 65})


def test_suggest_trim_returns_none_when_text_fits():
    assert suggest_trim("short enough", 65) is None


def test_suggest_trim_cuts_at_a_word_boundary_and_is_marked_as_a_suggestion():
    text = "Kohli smashes a huge six over long-on to seal the chase in style"
    suggestion = suggest_trim(text, 30)
    assert suggestion is not None
    assert suggestion.is_suggestion
    assert suggestion.text == "Kohli smashes a huge six over"
    assert suggestion.length <= 30
    assert text.startswith(suggestion.text)


def test_suggest_trim_drops_trailing_punctuation():
    suggestion = suggest_trim("One two three, four five six", 15)
    assert suggestion is not None
    assert suggestion.text == "One two three"


def test_suggest_trim_hard_cuts_a_single_long_word():
    suggestion = suggest_trim("x" * 80, 65)
    assert suggestion is not None and suggestion.length == 65


def test_check_length_never_changes_the_text_it_was_given():
    original = "x" * 100
    check_length(original, 65)
    assert original == "x" * 100
