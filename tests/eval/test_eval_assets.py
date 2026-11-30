"""Checks on the evaluation sets and the result comparison logic.

The golden set's accuracy can only be measured against the real database and
a real model. What *can* be checked here is that every reference query is
valid, guard-compliant and returns the key columns it promises.
"""

from __future__ import annotations

from collections import Counter

import pytest

from app.core import db
from app.core.validators.sql_guard import guard
from eval.compare import results_match
from eval.run_clips_eval import load_cases as load_clip_cases
from eval.run_stats_eval import load_cases

CASES = load_cases()
WITH_SQL = [c for c in CASES if c.get("reference_sql")]


def test_golden_set_size_and_coverage():
    assert 30 <= len(CASES) <= 40
    assert len({c["id"] for c in CASES}) == len(CASES)
    categories = Counter(c["category"] for c in CASES)
    for needed in ("batter", "bowler", "matchup", "ranking", "clarification", "unanswerable"):
        assert categories[needed] >= 1, needed
    assert any(c["expect"] == "refused" for c in CASES)


@pytest.mark.parametrize("case", WITH_SQL, ids=[c["id"] for c in WITH_SQL])
def test_reference_sql_passes_the_guard_and_returns_its_key_columns(wired, case):
    result = db.run_query(guard(case["reference_sql"], max_rows=200))
    missing = set(case.get("key_columns", [])) - set(result.columns)
    assert not missing, f"key columns not returned: {missing}"


def test_clip_cases_are_balanced():
    cases = load_clip_cases()
    assert len(cases) == 20
    assert sum(1 for c in cases if c.get("expected_language") == "hi") == 10


# --------------------------------------------------------------------------
# results_match
# --------------------------------------------------------------------------
def test_same_values_under_different_column_names_match():
    ok, _ = results_match(["runs"], [[61]], ["total"], [[61]])
    assert ok


def test_extra_columns_are_allowed():
    ok, _ = results_match(["runs"], [[61]], ["batter", "runs", "balls"], [["RD Mehta", 61, 36]])
    assert ok


def test_rounding_differences_within_two_decimals_match():
    ok, _ = results_match(["sr"], [[169.444]], ["sr"], [[169.44]])
    assert ok


def test_wrong_values_fail_with_a_reason():
    ok, reason = results_match(["runs"], [[61]], ["runs"], [[62]])
    assert not ok and "runs" in reason


def test_order_matters_only_when_asked():
    ref = [["A", 3], ["B", 2]]
    flipped = [["B", 2], ["A", 3]]
    assert results_match(["p", "n"], ref, ["p", "n"], flipped)[0]
    assert not results_match(["p", "n"], ref, ["p", "n"], flipped, ordered=True)[0]


def test_key_columns_must_line_up_row_by_row():
    ref = [["A", 3], ["B", 2]]
    mixed = [["A", 2], ["B", 3]]
    assert not results_match(["p", "n"], ref, ["p", "n"], mixed)[0]


# --------------------------------------------------------------------------
# Provider outages are not scored
# --------------------------------------------------------------------------
def test_provider_outage_is_not_scored_and_not_counted(wired, fake, settings):
    from app.core.errors import LLMUnavailable
    from eval.run_stats_eval import evaluate_case, summarise
    from tests.helpers import STRIKE_RATE_SQL, sql_reply

    case = {
        "id": "outage",
        "category": "batter",
        "question": "Rohan Mehta strike rate",
        "expect": "ok",
        "reference_sql": STRIKE_RATE_SQL,
        "key_columns": ["strike_rate"],
    }
    fake.queue(*[LLMUnavailable("down")] * 4)
    down = evaluate_case(case, settings)
    assert down["unscored"] is True and down["passed"] is False

    fake.queue(sql_reply(STRIKE_RATE_SQL))
    ok = evaluate_case({**case, "id": "ok"}, settings)
    assert ok["unscored"] is False and ok["passed"] is True

    payload, markdown = summarise([ok, down], settings)
    metrics = payload["metrics"]
    assert metrics["cases"] == 1 and metrics["execution_accuracy"] == 1.0
    assert metrics["not_scored_provider_unavailable"] == 1
    assert "Not scored, retried on the next run" in markdown and "`outage`" in markdown


# --------------------------------------------------------------------------
# Ties at the cut-off of a top-N ranking
# --------------------------------------------------------------------------
REF_COLUMNS = ["bowler", "wickets"]
REF_ROWS = [["A", 28], ["B", 27], ["C", 27], ["D", 21]]  # D and E are tied on 21


def test_a_different_player_tied_at_the_cut_off_is_accepted():
    actual = [["A", 28], ["B", 27], ["C", 27], ["E", 21]]
    ok, reason = results_match(
        REF_COLUMNS, REF_ROWS, REF_COLUMNS, actual, key_columns=REF_COLUMNS, tied_on="wickets"
    )
    assert ok and "tie" in reason


def test_without_tied_on_the_same_result_fails():
    actual = [["A", 28], ["B", 27], ["C", 27], ["E", 21]]
    ok, _ = results_match(REF_COLUMNS, REF_ROWS, REF_COLUMNS, actual, key_columns=REF_COLUMNS)
    assert not ok


def test_a_wrong_player_above_the_cut_off_still_fails():
    actual = [["A", 28], ["X", 27], ["C", 27], ["D", 21]]
    ok, _ = results_match(
        REF_COLUMNS, REF_ROWS, REF_COLUMNS, actual, key_columns=REF_COLUMNS, tied_on="wickets"
    )
    assert not ok


def test_a_wrong_count_at_the_cut_off_still_fails():
    actual = [["A", 28], ["B", 27], ["C", 27], ["E", 20]]
    ok, _ = results_match(
        REF_COLUMNS, REF_ROWS, REF_COLUMNS, actual, key_columns=REF_COLUMNS, tied_on="wickets"
    )
    assert not ok


def test_every_tied_on_column_is_a_key_column():
    for case in CASES:
        if "tied_on" in case:
            assert case["tied_on"] in case["key_columns"], case["id"]


# --------------------------------------------------------------------------
# The prompt's worked examples must not leak the test questions
# --------------------------------------------------------------------------
def _words(text: str) -> set[str]:
    import re

    return set(re.findall(r"[a-z0-9]+", text.lower())) - {"the", "a", "in", "of", "has", "how"}


def test_fewshot_examples_do_not_overlap_the_golden_set():
    import re

    from app.config import REPO_ROOT

    fewshot = (REPO_ROOT / "prompts" / "stats" / "sql_fewshot.md").read_text(encoding="utf-8")
    examples = re.findall(r"^question: (.+)$", fewshot, re.MULTILINE)
    assert len(examples) >= 10
    for example in examples:
        for case in CASES:
            a, b = _words(example), _words(case["question"])
            overlap = len(a & b) / len(a | b)
            assert overlap < 0.5, f"few-shot {example!r} is too close to {case['id']}"
