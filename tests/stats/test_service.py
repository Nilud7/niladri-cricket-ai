"""End-to-end tests of the stats pipeline with a scripted model.

The fake provider is strict: any model call that was not scripted fails the
test, so these tests also pin down *how many* calls each path makes.
"""

from __future__ import annotations

import pytest

from app import runtime
from app.core.errors import GuardRejected, InvalidInput, LLMUnavailable, Unanswerable
from app.core.llm import LLMClient
from app.features.stats import answer as answers
from app.features.stats import service
from tests.helpers import (
    STRIKE_RATE_SQL,
    TOP_SCORERS_SQL,
    answer_reply,
    clarify_reply,
    sql_reply,
    unanswerable_reply,
)


@pytest.fixture(autouse=True)
def _wired(wired):
    """Service-level tests need runtime wiring but no Flask app."""


def ask(question: str):
    return service.ask(question, use_cache=False)


def test_single_row_answer_needs_one_model_call(fake):
    fake.queue(sql_reply(STRIKE_RATE_SQL))
    result = ask("Rohan Mehta strike rate")
    assert result["status"] == "ok"
    assert result["rows"] == [[169.44, 61, 36]]
    assert "169.44" in result["answer"]
    assert "LIMIT" in result["sql"]  # the guard added a row cap
    assert result["llm"]["calls"] == 1
    assert len(fake.calls) == 1 and fake.pending == 0


def test_the_model_receives_the_resolved_name(fake):
    fake.queue(sql_reply(STRIKE_RATE_SQL))
    ask("Rohan Mehta strike rate")
    assert '"name": "RD Mehta"' in fake.calls[0].user


def test_multi_row_answer_is_summarised_with_a_second_call(fake):
    fake.queue(
        sql_reply(TOP_SCORERS_SQL),
        answer_reply("T Okafor leads with 98 runs.", [{"label": "Runs", "value": "98"}]),
    )
    result = ask("Top run scorers")
    assert result["status"] == "ok"
    assert [row[0] for row in result["rows"]] == ["T Okafor", "V Rao (2)", "O Bennett"]
    assert result["answer"] == "T Okafor leads with 98 runs."
    assert not any("could not be matched" in c for c in result["caveats"])
    assert len(fake.calls) == 2


def test_caveats_do_not_repeat_assumptions(fake):
    fake.queue(
        sql_reply(TOP_SCORERS_SQL, assumptions=["Showing the top 10."]),
        answer_reply("T Okafor leads with 98 runs.", caveats=["showing the top 10"]),
    )
    result = ask("Top run scorers")
    assert "Showing the top 10." in result["assumptions"]
    assert not any("top 10" in c.lower() for c in result["caveats"])


def test_invented_numbers_in_the_summary_are_flagged(fake):
    fake.queue(sql_reply(TOP_SCORERS_SQL), answer_reply("T Okafor leads with 140 runs."))
    result = ask("Top run scorers")
    assert any("140" in caveat and "Trust the table" in caveat for caveat in result["caveats"])


def test_summary_failure_falls_back_to_the_table(fake):
    # One call plus the configured retries, all failing.
    fake.queue(sql_reply(TOP_SCORERS_SQL), *[LLMUnavailable("down")] * 4)
    result = ask("Top run scorers")
    assert result["status"] == "ok"
    assert result["rows"]
    assert any("unavailable" in c.lower() for c in result["caveats"])


def test_guard_rejection_is_repaired_once(fake):
    fake.queue(
        sql_reply("DELETE FROM v_balls"),
        sql_reply(STRIKE_RATE_SQL),
    )
    result = ask("Rohan Mehta strike rate")
    assert result["status"] == "ok"
    assert result["llm"]["repairs"] == 1 and result["llm"]["guard_rejections"] == 1
    # The repair call shows the model its SQL and the guard's reason.
    repair = fake.calls[1].user
    assert "DELETE FROM v_balls" in repair and '"error_source": "guard"' in repair


def test_a_second_guard_rejection_is_not_repaired_again(fake):
    fake.queue(sql_reply("DROP TABLE v_balls"), sql_reply("SELECT * FROM players"))
    with pytest.raises(GuardRejected):
        ask("Rohan Mehta strike rate")
    assert len(fake.calls) == 2


def test_database_error_is_repaired(fake):
    fake.queue(
        sql_reply("SELECT no_such_column FROM v_balls"),
        sql_reply(STRIKE_RATE_SQL),
    )
    result = ask("Rohan Mehta strike rate")
    assert result["status"] == "ok"
    assert '"error_source": "database"' in fake.calls[1].user


def test_never_more_than_three_model_calls(fake):
    # Guard failure -> repair -> database failure -> repair would be a fourth
    # call with the summary; the budget stops it at three.
    fake.queue(
        sql_reply("DELETE FROM v_balls"),
        sql_reply("SELECT no_such_column FROM v_balls"),
        sql_reply(TOP_SCORERS_SQL),
    )
    result = ask("Top run scorers")
    assert result["status"] == "ok"
    assert len(fake.calls) == service.MAX_LLM_CALLS
    assert any("model-call limit" in c for c in result["caveats"])


def test_unanswerable_question_raises(fake):
    fake.queue(unanswerable_reply("The data has no ball-speed information."))
    with pytest.raises(Unanswerable) as error:
        ask("Fastest ball bowled")
    assert "ball-speed" in error.value.message


def test_model_can_ask_for_clarification(fake):
    fake.queue(clarify_reply("Which season do you mean?"))
    result = ask("Who was best")
    assert result["status"] == "needs_clarification"
    assert result["clarifying_question"] == "Which season do you mean?"


def test_ambiguous_name_is_asked_about_without_any_model_call(fake):
    result = ask("How many runs has Verma scored?")
    assert result["status"] == "needs_clarification"
    assert len(result["candidates"]) == 2
    assert fake.calls == []


def test_empty_result_is_no_data(fake):
    fake.queue(
        sql_reply(
            "SELECT batter, SUM(batter_runs) AS runs FROM v_balls "
            "WHERE batter = 'RD Mehta' AND match_year = 2030 GROUP BY batter"
        )
    )
    result = ask("Rohan Mehta runs")
    assert result["status"] == "no_data"
    assert len(fake.calls) == 1


def test_style_question_with_no_rows_explains_missing_style_data(fake):
    fake.queue(
        sql_reply(
            "SELECT SUM(batter_runs) AS runs FROM v_balls "
            "WHERE batter = 'T Okafor' AND bowling_style = 'left-arm-wrist-spin' "
            "AND match_year = 2030"
        )
    )
    result = ask("T Okafor against left-arm wrist spin")
    assert result["status"] == "no_data"
    assert "style" in result["answer"].lower()


def test_provider_outage_surfaces_as_an_llm_error(fake):
    fake.queue(
        LLMUnavailable("down"),
        LLMUnavailable("down"),
        LLMUnavailable("down"),
        LLMUnavailable("down"),
    )
    with pytest.raises(LLMUnavailable):
        ask("Rohan Mehta strike rate")


@pytest.mark.parametrize("bad", ["", "   ", "x" * 501, 42, None, "bad\x00byte"])
def test_invalid_questions_are_rejected_before_any_call(fake, bad):
    with pytest.raises(InvalidInput):
        service.ask(bad)
    assert fake.calls == []


def test_repeat_question_is_served_from_the_cache(fake):
    fake.queue(sql_reply(STRIKE_RATE_SQL))
    first = service.ask("Rohan Mehta strike rate")
    second = service.ask("  rohan mehta STRIKE RATE?  ")
    assert first["cached"] is False and second["cached"] is True
    assert second["rows"] == first["rows"]
    assert second["llm"]["calls"] == 0
    assert len(fake.calls) == 1


def test_verified_stat_reads_the_database_without_a_model(fake):
    stat = service.verified_stat("Rohan Mehta", "six")
    assert stat is not None
    assert (stat.player, stat.label, stat.value) == ("RD Mehta", "sixes", 2)
    assert "2024-04-14" in stat.text
    assert fake.calls == []


@pytest.mark.parametrize(
    ("player", "situation"),
    [("Verma", "six"), ("Nobody Real", "six"), ("Rohan Mehta", "teleport")],
)
def test_verified_stat_refuses_when_unsure(player, situation):
    assert service.verified_stat(player, situation) is None


def test_examples_and_schema_info_load():
    assert service.example_questions()
    info = service.schema_info()
    assert {v["name"] for v in info["views"]} == {"v_balls", "v_matches", "v_players"}
    assert info["coverage"]["last_year"] == 2024


def test_single_row_answer_names_the_resolved_player(fake):
    fake.queue(
        sql_reply(
            "SELECT SUM(batter_runs) AS runs, COUNT(*) FILTER (WHERE is_batter_ball) AS balls "
            "FROM v_balls WHERE batter = 'RD Mehta'"
        )
    )
    result = ask("Rohan Mehta runs")
    assert result["answer"] == "RD Mehta: runs 61, balls 36."


# --------------------------------------------------------------------------
# Row-count filler (v1.1)
# --------------------------------------------------------------------------
TOP_TEN_SQL = (
    "SELECT batter, SUM(batter_runs) AS runs FROM v_balls "
    "GROUP BY batter ORDER BY runs DESC, batter LIMIT 10"
)


def test_top_ten_answer_has_no_row_count_filler(fake):
    fake.queue(
        sql_reply(TOP_TEN_SQL, assumptions=["Showing the top 10 run scorers."]),
        answer_reply(
            "T Okafor leads with 98 runs, and only the first 10 rows are shown. "
            "The table contains 10 rows.",
            caveats=["Only the first 10 rows are shown."],
        ),
    )
    result = ask("Most runs")
    assert result["answer"] == "T Okafor leads with 98 runs."
    assert not result["truncated"]
    written = " ".join([result["answer"], *result["caveats"]]).casefold()
    assert "the table contains" not in written
    assert "only the first" not in written


def test_the_answer_prompt_no_longer_asks_for_row_counts(fake):
    fake.queue(sql_reply(TOP_TEN_SQL), answer_reply("T Okafor leads with 98 runs."))
    ask("Most runs")
    system, payload = fake.calls[1].system, fake.calls[1].user
    assert "how many rows the table has" not in system
    assert "only the first" not in system
    assert '"truncated"' not in payload


def test_rows_cut_off_by_the_app_still_get_a_caveat(make_settings, fake):
    settings = make_settings(MAX_ROWS="2")
    client = LLMClient(settings, providers={"fake": fake}, sleep=lambda _seconds: None)
    runtime.init(settings, llm_client=client, configure_logs=False)
    fake.queue(
        sql_reply("SELECT batter, SUM(batter_runs) AS runs FROM v_balls GROUP BY batter"),
        answer_reply("T Okafor leads with 98 runs."),
    )
    result = ask("Runs by every batter")
    assert result["truncated"] and result["row_count"] == 2
    assert any("Only the first 2 rows are shown" in caveat for caveat in result["caveats"])


def test_filler_stripping_keeps_real_content():
    strip = answers.strip_row_count_filler
    assert strip("V Kohli: strike rate 178.72. The query returned 12 rows.") == (
        "V Kohli: strike rate 178.72."
    )
    assert strip("Kohli has 10 results with the bat.") == "Kohli has 10 results with the bat."
    assert strip("The table contains 3 rows.") == ""
