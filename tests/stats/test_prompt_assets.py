"""Drift tests for the files the SQL prompt is assembled from.

Prompts are data, not code, so nothing would fail if a few-shot example used a
column that was later renamed. These tests run every example and compare the
documented schema with the live views.
"""

from __future__ import annotations

import re

import pytest
import yaml

from app.config import REPO_ROOT
from app.core import db
from app.core.validators.sql_guard import guard
from app.features.stats.schema_docs import view_columns

PROMPTS = REPO_ROOT / "prompts" / "stats"
_SQL_BLOCK = re.compile(r"```sql\n(.*?)```", re.DOTALL)
FEWSHOT_SQL = _SQL_BLOCK.findall((PROMPTS / "sql_fewshot.md").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _wired(wired):
    """These tests run SQL against the fixture database."""


def test_there_are_enough_examples():
    assert len(FEWSHOT_SQL) >= 10


@pytest.mark.parametrize(
    "sql", FEWSHOT_SQL, ids=[f"example_{i + 1}" for i in range(len(FEWSHOT_SQL))]
)
def test_every_fewshot_example_passes_the_guard_and_runs(sql):
    result = db.run_query(guard(sql, max_rows=200))
    assert result.columns  # it ran; names from real IPL may return no rows here


def test_documented_columns_match_the_live_views():
    documented = view_columns()
    for view, columns in documented.items():
        live = db.run_internal(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position",
            [view],
        ).rows
        live_columns = {str(name): str(dtype) for name, dtype in live}
        assert set(columns) == set(live_columns), f"{view}: schema.yaml and views.sql disagree"
        for name, dtype in columns.items():
            assert live_columns[name].startswith(dtype), (
                f"{view}.{name}: {dtype} vs {live_columns[name]}"
            )


def test_example_questions_file_is_well_formed():
    data = yaml.safe_load((PROMPTS / "examples.yaml").read_text(encoding="utf-8"))
    assert all(isinstance(q, str) and q.strip() for q in data["examples"])
