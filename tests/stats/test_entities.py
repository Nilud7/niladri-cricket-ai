"""Tests for the deterministic resolver that runs before any model call."""

from __future__ import annotations

import pytest

from app.features.stats.entities import resolve


@pytest.fixture(autouse=True)
def _wired(wired):
    """Every test here reads the player index and reference data from the fixture."""


def filters(question: str) -> list[str]:
    return [f.sql for f in resolve(question).filters]


def test_full_name_resolves_to_the_scorecard_name():
    context = resolve("Rohan Mehta strike rate")
    assert [p.player.name for p in context.players] == ["RD Mehta"]
    assert not context.needs_clarification


def test_scorecard_name_and_possessive_also_resolve():
    assert [p.player.name for p in resolve("RD Mehta's runs").players] == ["RD Mehta"]


def test_surname_shared_by_two_players_needs_clarification():
    context = resolve("How many runs has Verma scored?")
    assert context.needs_clarification
    message, candidates = context.clarification()
    assert "More than one player" in message
    names = sorted(c["name"] for c in candidates)
    assert names == ["AK Verma", "S Verma"]
    # Clicking a candidate rewrites the question with the exact name.
    assert all(c["question"] == f"How many runs has {c['name']} scored?" for c in candidates)


def test_shared_scorecard_name_is_ambiguous_not_guessed():
    context = resolve("V Rao sixes")
    assert context.needs_clarification
    _, candidates = context.clarification()
    assert sorted(c["name"] for c in candidates) == ["V Rao (1)", "V Rao (2)"]


def test_misspelling_gives_a_suggestion_but_never_resolves():
    context = resolve("Mehtaa strike rate")
    assert context.needs_clarification
    assert not context.players
    message, candidates = context.clarification()
    assert "Did you mean" in message
    assert "RD Mehta" in [c["name"] for c in candidates]


def test_misspelt_surname_after_a_unique_first_name_is_disclosed():
    # "Rohan" alone identifies one player; the near-miss surname points at the
    # same person, so no question is asked, but the reading is shown.
    context = resolve("Rohan Mehtaa strike rate")
    assert [p.player.name for p in context.players] == ["RD Mehta"]
    assert any("Mehtaa" in note for note in context.assumptions)


def test_left_arm_spin_does_not_also_trigger_plain_spin():
    assert filters("runs against left-arm spin") == [
        "bowling_arm = 'left' AND bowling_category = 'spin'"
    ]


@pytest.mark.parametrize(
    ("phrase", "sql"),
    [
        ("in the powerplay", "phase = 'powerplay'"),
        ("at the death", "phase = 'death'"),
        ("against off-spinners", "bowling_style = 'offbreak'"),
        ("versus pacers", "bowling_category = 'pace'"),
        ("when chasing", "innings_no = 2"),
        ("left-handers", "batting_hand = 'left'"),
        ("in overs 7-10", "over_no BETWEEN 7 AND 10"),
        ("in the 18th over", "over_no = 18"),
    ],
)
def test_phrase_rules(phrase, sql):
    assert sql in filters(f"total runs {phrase}")


def test_years_inside_the_data_range_become_filters():
    found = " ".join(filters("most runs since 2024"))
    assert "match_year" in found and "2024" in found


def test_numbers_outside_the_year_range_are_not_years():
    assert not any("match_year" in sql for sql in filters("who scored 2000 runs"))


def test_team_alias_resolves_to_the_full_name():
    context = resolve("Falcons batting in the powerplay")
    assert [t.team_names for t in context.teams] == [("Northern Falcons",)]


def test_common_words_are_not_treated_as_names():
    context = resolve("Who has the best economy rate in the death overs?")
    assert not context.needs_clarification
    assert not context.players


def test_payload_gives_the_model_exact_names_and_coverage():
    payload = resolve("Rohan Mehta in the powerplay").to_payload()
    assert payload["players"] == [{"mention": "Rohan Mehta", "name": "RD Mehta"}]
    assert any("2023" in note and "2024" in note for note in payload["notes"])


def test_hidden_matches_are_mentioned_when_the_list_is_capped(monkeypatch):
    monkeypatch.setattr("app.core.names.MAX_CANDIDATES", 1)
    message, candidates = resolve("How many runs has Verma scored?").clarification()
    assert len(candidates) == 1
    assert "1 more share the name" in message and "type the full name" in message


def test_no_hidden_note_when_every_match_is_shown():
    message, _ = resolve("How many runs has Verma scored?").clarification()
    assert "more share the name" not in message
