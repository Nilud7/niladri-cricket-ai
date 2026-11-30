"""Tests for language detection and the per-field copy rules."""

from __future__ import annotations

import pytest

from app.features.clips.language import contains_devanagari, detect_language
from app.features.clips.rules import Sources, check_item
from tests.helpers import CLIP_TEXT, HINDI_CLIP

LIMITS = {"headline": 65, "description": 180, "caption": 280}
SOURCES = Sources(texts=(CLIP_TEXT,))


def codes(field: str, text: str, sources: Sources = SOURCES) -> list[str]:
    return [p.code for p in check_item(field, text, limits=LIMITS, sources=sources).problems]


def warnings(field: str, text: str) -> list[str]:
    return list(check_item(field, text, limits=LIMITS, sources=SOURCES).warnings)


@pytest.mark.parametrize(
    ("text", "language"),
    [(CLIP_TEXT, "en"), (HINDI_CLIP, "hi"), ("Kohli का छक्का", "hi"), ("Kohli hits a six। ", "en")],
)
def test_detect_language(text, language):
    assert detect_language(text) == language


def test_override_wins_over_detection():
    assert detect_language(HINDI_CLIP, "en") == "en"


def test_danda_does_not_make_text_hindi_but_fails_english_only_copy():
    # Detection ignores punctuation; the English-only rule does not.
    assert detect_language("Six for Mehta। Fifty up।") == "en"
    assert contains_devanagari("Six!।")


def test_clean_headline_passes():
    assert codes("headline", "Mehta reaches fifty with a six") == []


def test_headline_limit_is_exact():
    assert codes("headline", "a" * 65) == []
    assert codes("headline", "a" * 66) == ["too_long"]


def test_too_long_problem_carries_numbers_for_the_repair_prompt():
    problem = check_item("headline", "a" * 70, limits=LIMITS, sources=SOURCES).problems[0]
    assert problem.for_repair() == {
        "code": "too_long",
        "length": 70,
        "max": 65,
        "shorten_by_at_least": 5,
    }


@pytest.mark.parametrize(
    ("field", "text", "code"),
    [
        ("headline", "", "empty"),
        ("headline", "Mehta hits\na six", "line_break"),
        ("caption", "Mehta का छक्का", "devanagari"),
        ("caption", "Fifty! #a #b #c", "too_many_hashtags"),
        ("caption", "Watch at https://evil.example/x", "url_not_in_input"),
    ],
)
def test_hard_rules(field, text, code):
    assert code in codes(field, text)


def test_line_breaks_are_allowed_outside_headlines():
    assert "line_break" not in codes("caption", "Six!\nFifty for Mehta.")


def test_two_hashtags_are_fine_in_a_caption():
    assert codes("caption", "Fifty for Rohan Mehta #cricket #fifty") == []


def test_invented_numbers_and_names_are_warnings_not_failures():
    found = warnings("description", "Rohan Mehta hits 9 sixes as Arjun Kapoor watches.")
    joined = " ".join(found)
    assert "9" in joined and "Kapoor" in joined
    assert codes("description", "Rohan Mehta hits 9 sixes as Arjun Kapoor watches.") == []


def test_hype_terms_not_in_the_input_are_flagged():
    assert any("hype" in w for w in warnings("headline", "Mehta's insane six brings up fifty"))


def test_hashtags_in_a_headline_are_a_warning():
    assert any("Hashtags" in w for w in warnings("headline", "Mehta fifty #cricket"))
