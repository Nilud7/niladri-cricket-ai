"""Grounding checks: numbers, names and quotes must trace back to the input."""

from __future__ import annotations

from app.config import REPO_ROOT
from app.core.teams import terms_for_teams_in
from app.core.validators.grounding import check_grounding, numbers_in, unsupported_numbers

SOURCE = "Rohan Mehta hits a six over long-on in the 18th over to bring up his fifty."


def test_text_that_reuses_the_input_is_clean():
    report = check_grounding("Mehta reaches fifty with a six in the 18th over", [SOURCE])
    assert report.ok and report.warnings() == []


def test_an_invented_number_is_flagged():
    report = check_grounding("Mehta smashes 72 off 31 balls", [SOURCE])
    assert report.numbers == ("72", "31")
    assert "Number 72 does not appear in the input." in report.warnings()


def test_number_words_in_the_input_support_digits_in_the_copy():
    # "fifty" and "six" in the source allow "50" and "6" in the draft.
    assert check_grounding("Mehta brings up his 50 with a 6", [SOURCE]).numbers == ()


def test_thousands_separators_and_leading_zeros_do_not_matter():
    assert numbers_in("1,234 runs in 07 games at 45.50") == ["1234", "7", "45.5"]
    assert check_grounding("He has 1234 runs", ["he has 1,234 runs"]).numbers == ()


def test_devanagari_digits_in_the_input_count_as_numbers():
    assert check_grounding("2 wickets in the 19th over", ["१९वें ओवर में २ विकेट"]).numbers == ()


def test_format_names_are_not_treated_as_statistics():
    assert numbers_in("A T20 classic and a T20I record") == []


def test_an_invented_name_is_flagged():
    report = check_grounding("Mehta outshines Kohli at the Wankhede", [SOURCE])
    assert report.names == ("Kohli", "Wankhede")


def test_capitalised_everyday_words_are_not_names():
    report = check_grounding("Watch: Huge Six From Mehta Over Long-on", [SOURCE])
    assert report.names == ()


def test_possessives_hyphens_and_hashtags_are_understood():
    assert check_grounding("Mehta's fifty #RohanMehta", [SOURCE]).names == ()
    assert check_grounding("Kohli seals it", [SOURCE]).names == ("Kohli",)
    assert check_grounding("A Mehta-led chase", [SOURCE]).names == ()


def test_allowed_terms_and_numbers_extend_the_sources():
    report = check_grounding(
        "Rohan Mehta (RD Mehta) now has 2 sixes",
        [SOURCE],
        allowed_numbers=[2],
        allowed_terms=["RD Mehta"],
    )
    assert report.ok


def test_a_quote_must_be_verbatim():
    source = 'The captain said "we kept it simple" after the win.'
    assert check_grounding('"We kept it simple," he said', [source]).quotes == ()
    invented = check_grounding('"This is our greatest win," he said', [source])
    assert invented.quotes == ("This is our greatest win,",)


def test_duplicates_are_reported_once():
    report = check_grounding("72 and 72 again, Kohli and Kohli", [SOURCE])
    assert report.numbers == ("72",) and report.names == ("Kohli",)


# --- numbers in a stats answer versus the result table ----------------------
def test_figures_copied_from_the_table_are_supported():
    values = [142.857, 1250, 875]
    assert unsupported_numbers("Strike rate 142.86 from 1250 runs off 875 balls", values) == []


def test_rounding_to_the_precision_used_in_the_text_is_allowed():
    assert unsupported_numbers("about 143", [142.857]) == []
    assert unsupported_numbers("142.9", [142.857]) == []
    assert unsupported_numbers("142.5", [142.857]) == ["142.5"]


def test_numbers_from_the_question_or_sql_are_allowed():
    missing = unsupported_numbers(
        "The top 10 in 2023 scored 600 or more", [612, 600], context=["Top 10 run scorers in 2023"]
    )
    assert missing == []


def test_an_invented_figure_is_reported():
    assert unsupported_numbers("He averages 55.3", [41.2, 3000]) == ["55.3"]


# --------------------------------------------------------------------------
# False positives fixed in v1.1
# --------------------------------------------------------------------------
SEED_ALIASES = REPO_ROOT / "data" / "seed" / "team_aliases.csv"
KKR_SOURCE = "Rohan Mehta hits a six for Kolkata Knight Riders to bring up his fifty."


def test_a_team_abbreviation_is_grounded_by_the_full_name():
    terms = terms_for_teams_in([KKR_SOURCE], SEED_ALIASES)
    assert "kkr" in terms and "Kolkata Knight Riders" in terms
    report = check_grounding("KKR's Mehta reaches fifty", [KKR_SOURCE], allowed_terms=terms)
    assert report.names == ()


def test_a_full_name_is_grounded_by_the_abbreviation():
    terms = terms_for_teams_in(["CSK need 12 off the last over"], SEED_ALIASES)
    report = check_grounding(
        "Chennai Super Kings need 12", ["CSK need 12 off the last over"], allowed_terms=terms
    )
    assert report.names == ()


def test_a_team_the_clip_does_not_mention_is_still_flagged():
    terms = terms_for_teams_in([KKR_SOURCE], SEED_ALIASES)
    report = check_grounding("Mehta sinks CSK", [KKR_SOURCE], allowed_terms=terms)
    assert report.names == ("CSK",)


def test_hashtags_are_not_checked_as_names():
    report = check_grounding("Mehta's fifty #IPL2025 #TATAIPL #T20Cricket", [SOURCE])
    assert report.names == ()


def test_a_name_outside_a_hashtag_is_still_flagged():
    report = check_grounding("Kohli watches Mehta's fifty #IPL2025", [SOURCE])
    assert report.names == ("Kohli",)


def test_ordinary_words_opening_a_sentence_are_not_names():
    report = check_grounding("Check out Mehta's fifty. Relive the six! What a hit.", [SOURCE])
    assert report.names == ()
    # Also after an emoji or an opening quote.
    assert check_grounding("🔥 Catch the six. “Relive it", [SOURCE]).names == ()


def test_a_real_name_opening_a_sentence_is_still_flagged():
    report = check_grounding("Mehta reaches fifty. Kohli applauds.", [SOURCE])
    assert report.names == ("Kohli",)
    assert check_grounding("Kohli applauds Mehta", [SOURCE]).names == ("Kohli",)


def test_an_opener_word_in_mid_sentence_is_still_checked():
    # "Check" is only excused where a capital tells us nothing.
    assert check_grounding("Mehta and Check", [SOURCE]).names == ("Check",)
