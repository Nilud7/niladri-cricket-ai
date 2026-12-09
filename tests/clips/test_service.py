"""Tests for the clip drafting, review and export service."""

from __future__ import annotations

import csv
import io

import pytest

from app.core.errors import InvalidInput, LLMUnavailable, NotFound
from app.features.clips import service
from tests.helpers import (
    CLIP_TEXT,
    HINDI_CLIP,
    HINDI_GLOSS,
    draft_reply,
    translation_reply,
)

LONG_HEADLINE = "Rohan Mehta clears long-on in the eighteenth over to bring up a fine fifty"


@pytest.fixture(autouse=True)
def _wired(wired):
    """Service tests use the fixture database and a scripted model."""


def draft_clip(fake, **overrides):
    fake.queue(overrides.pop("reply", draft_reply()))
    body = {"clip_text": CLIP_TEXT, **overrides}
    return service.draft(body)


def all_items(result):
    return [*result["headlines"], *result["descriptions"], *result["captions"]]


def test_english_clip_drafts_in_one_call(fake):
    result = draft_clip(fake)
    assert result["language"] == "en" and result["gloss"] is None
    assert len(result["headlines"]) == 3
    assert [i["id"] for i in result["headlines"]] == ["h1", "h2", "h3"]
    assert all(item["ok"] for item in all_items(result))
    assert len(fake.calls) == 1
    assert len(result["clip_id"]) == 32


def test_limits_come_from_settings_and_reach_the_prompt(fake):
    draft_clip(fake)
    system = fake.calls[0].system
    assert "65" in system and "180" in system and "280" in system


def test_hindi_clip_is_translated_first(fake):
    fake.queue(translation_reply(), draft_reply())
    result = service.draft({"clip_text": HINDI_CLIP})
    assert result["language"] == "hi"
    assert result["gloss"] == HINDI_GLOSS
    assert len(fake.calls) == 2
    # The drafting call sees the gloss and the canonical name from the database.
    assert HINDI_GLOSS in fake.calls[1].user
    assert result["canonical_names"][0]["scorecard_name"] == "RD Mehta"
    assert result["low_confidence"] is False


def test_unknown_hindi_name_is_low_confidence(fake):
    fake.queue(translation_reply(players=["Kumar Sangwan"]), draft_reply())
    result = service.draft({"clip_text": HINDI_CLIP})
    assert result["low_confidence"] is True
    assert any("Kumar Sangwan" in n for n in result["notices"])


def test_over_limit_item_is_repaired(fake):
    fake.queue(
        draft_reply(headlines=[LONG_HEADLINE, "Mehta reaches fifty", "Six brings up Mehta fifty"]),
        {"items": [{"id": "h1", "text": "Mehta clears long-on for fifty"}]},
    )
    result = service.draft({"clip_text": CLIP_TEXT})
    h1 = result["headlines"][0]
    assert h1["text"] == "Mehta clears long-on for fifty" and h1["ok"] and h1["repairs"] == 1
    assert result["llm"]["repair_rounds"] == 1
    # The repair call names the exact problem with numbers.
    assert '"shorten_by_at_least"' in fake.calls[1].user


def test_item_still_failing_after_two_rounds_needs_an_edit(fake):
    fake.queue(
        draft_reply(headlines=[LONG_HEADLINE, "Mehta reaches fifty", "Six brings up Mehta fifty"]),
        {"items": [{"id": "h1", "text": LONG_HEADLINE}]},
        {"items": [{"id": "h1", "text": LONG_HEADLINE}]},
    )
    result = service.draft({"clip_text": CLIP_TEXT})
    h1 = result["headlines"][0]
    assert h1["status"] == "needs_edit" and h1["over_by"] > 0
    assert len(fake.calls) == 3  # draft + two repair rounds, never more


def test_repair_outage_still_returns_the_draft(fake):
    fake.queue(
        draft_reply(headlines=[LONG_HEADLINE, "Mehta reaches fifty", "Six brings up Mehta fifty"]),
        *[LLMUnavailable("down")] * 4,
    )
    result = service.draft({"clip_text": CLIP_TEXT})
    assert result["headlines"][0]["status"] == "needs_edit"
    assert any("repair was unavailable" in n for n in result["notices"])


def test_verified_stat_is_fetched_from_the_database(fake):
    result = draft_clip(
        fake,
        verify_stats=True,
        context={"players": ["Rohan Mehta"], "event_type": "six"},
    )
    stat = result["verified_stats"][0]
    assert stat["value"] == 2 and stat["player"] == "RD Mehta"
    assert stat["text"] in fake.calls[0].user


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"clip_text": ""},
        {"clip_text": "x" * 4001},
        {"clip_text": CLIP_TEXT, "unknown": 1},
        {"clip_text": CLIP_TEXT, "tone": "angry"},
        {"clip_text": "bad\x07bell"},
    ],
)
def test_bad_draft_requests_are_rejected_without_a_call(fake, body):
    with pytest.raises(InvalidInput):
        service.draft(body)
    assert fake.calls == []


def test_validate_reports_length_and_suggests_a_trim():
    result = service.validate({"field": "headline", "text": LONG_HEADLINE})
    assert result["ok"] is False and result["over_by"] == len(LONG_HEADLINE) - 65
    assert result["suggestion"] and len(result["suggestion"]) <= 65


def test_regenerate_replaces_one_item(fake):
    clip = draft_clip(fake)
    fake.queue({"items": [{"id": "c2", "text": "Rohan Mehta, fifty, with a six over long-on."}]})
    result = service.regenerate(
        {"clip_id": clip["clip_id"], "field": "caption", "item_id": "c2", "note": "shorter"}
    )
    assert result["item"]["text"].startswith("Rohan Mehta, fifty")
    assert '"note": "shorter"' in fake.calls[-1].user


def test_regenerate_rejects_a_field_mismatch(fake):
    clip = draft_clip(fake)
    with pytest.raises(NotFound):
        service.regenerate({"clip_id": clip["clip_id"], "field": "headline", "item_id": "c1"})


def test_review_revalidates_approvals_on_the_server(fake):
    clip = draft_clip(fake)
    result = service.review(
        {
            "clip_id": clip["clip_id"],
            "decisions": [
                {"item_id": "h1", "text": "Mehta reaches fifty", "outcome": "approved"},
                {"item_id": "h2", "text": LONG_HEADLINE, "outcome": "approved"},
                {"item_id": "c1", "text": "anything", "outcome": "rejected"},
            ],
        }
    )
    assert result["saved"] == 2
    assert result["invalid"] == ["h2"]
    assert "maximum is 65" in result["invalid_details"]["h2"][0]


def test_duplicate_decisions_are_refused(fake):
    clip = draft_clip(fake)
    decision = {"item_id": "h1", "text": "Mehta reaches fifty", "outcome": "approved"}
    with pytest.raises(InvalidInput):
        service.review({"clip_id": clip["clip_id"], "decisions": [decision, decision]})


def test_unknown_clip_is_not_found():
    with pytest.raises(NotFound):
        service.review(
            {
                "clip_id": "0" * 32,
                "decisions": [{"item_id": "h1", "text": "x", "outcome": "approved"}],
            }
        )


def test_export_contains_only_approved_items_and_is_formula_safe(fake):
    clip = draft_clip(fake)
    service.review(
        {
            "clip_id": clip["clip_id"],
            "decisions": [
                {"item_id": "h1", "text": "Mehta reaches fifty", "outcome": "approved"},
                {"item_id": "c1", "text": "=HYPERLINK(1)", "outcome": "approved"},
                {"item_id": "d1", "text": "anything", "outcome": "rejected"},
            ],
        }
    )
    body, mimetype = service.export(clip["clip_id"], "csv")
    assert mimetype == "text/csv"
    rows = list(csv.DictReader(io.StringIO(body)))
    assert {row["item_id"] for row in rows} == {"h1", "c1"}
    caption = next(row for row in rows if row["item_id"] == "c1")
    assert caption["text"] == "'=HYPERLINK(1)"

    body, _ = service.export(clip["clip_id"], "json")
    assert '"h1"' in body and '"d1"' not in body


def test_editing_then_approving_counts_as_edited(fake):
    clip = draft_clip(fake)
    service.review(
        {
            "clip_id": clip["clip_id"],
            "decisions": [
                {"item_id": "h1", "text": clip["headlines"][0]["text"], "outcome": "approved"},
                {"item_id": "h2", "text": "Mehta reaches fifty in style", "outcome": "approved"},
                {"item_id": "h3", "text": "x", "outcome": "rejected"},
            ],
        }
    )
    stats = service.review_stats()
    assert stats["approved_unchanged"] == 1
    assert stats["approved_edited"] == 1
    assert stats["rejected"] == 1


@pytest.mark.parametrize(("clip_id", "fmt"), [("0" * 32, "xml"), ("../../etc", "json")])
def test_export_rejects_bad_arguments(clip_id, fmt):
    with pytest.raises((InvalidInput, NotFound)):
        service.export(clip_id, fmt)


def test_team_aliases_of_teams_in_the_clip_count_as_sources():
    # The fixture alias file maps "NF" to Northern Falcons and "CK" to Coastal Kings.
    sources = service._check_sources({"clip_text": "Northern Falcons win by 5 runs"})
    assert "nf" in sources.allowed_terms
    assert "ck" not in sources.allowed_terms
