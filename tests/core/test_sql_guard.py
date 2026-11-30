"""SQL guard: what gets through, what is stopped, and why."""

from __future__ import annotations

import pytest

from app.core.errors import GuardRejected
from app.core.validators.sql_guard import MAX_SQL_CHARS, guard

MAX_ROWS = 200


def rule_for(sql: str) -> str:
    """Return the rule code the guard rejects ``sql`` with."""
    with pytest.raises(GuardRejected) as error:
        guard(sql, max_rows=MAX_ROWS)
    return error.value.rule  # type: ignore[attr-defined]


# ---------------------------------------------------------------- accepted
def test_plain_select_is_accepted_and_reports_its_tables():
    guarded = guard(
        "SELECT batter, SUM(batter_runs) FROM v_balls GROUP BY batter", max_rows=MAX_ROWS
    )
    assert guarded.tables == ("v_balls",)


def test_cte_is_accepted():
    guarded = guard(
        "WITH scores AS (SELECT match_id, SUM(batter_runs) AS runs FROM v_balls GROUP BY match_id) "
        "SELECT COUNT(*) FROM scores WHERE runs >= 50",
        max_rows=MAX_ROWS,
    )
    assert guarded.tables == ("v_balls",)


def test_joins_subqueries_and_all_three_views_are_accepted():
    guarded = guard(
        "SELECT p.full_name, COUNT(*) FROM v_balls b JOIN v_players p ON p.name = b.batter "
        "WHERE b.match_id IN (SELECT match_id FROM v_matches WHERE match_year = 2024) "
        "GROUP BY p.full_name",
        max_rows=MAX_ROWS,
    )
    assert guarded.tables == ("v_balls", "v_matches", "v_players")


def test_duckdb_specific_syntax_survives_the_round_trip():
    guarded = guard(
        "SELECT batter, COUNT(*) FILTER (WHERE is_four) AS fours FROM v_balls "
        "WHERE venue ILIKE '%oval%' GROUP BY batter "
        "QUALIFY ROW_NUMBER() OVER (ORDER BY fours DESC) <= 3",
        max_rows=MAX_ROWS,
    )
    assert "FILTER" in guarded.sql and "ILIKE" in guarded.sql and "QUALIFY" in guarded.sql


def test_view_names_are_matched_case_insensitively():
    assert guard('SELECT * FROM "V_BALLS"', max_rows=MAX_ROWS).tables == ("v_balls",)


# ------------------------------------------------------------------ limits
def test_limit_is_injected_when_absent():
    guarded = guard("SELECT * FROM v_balls", max_rows=MAX_ROWS)
    assert guarded.limit == MAX_ROWS and guarded.limit_injected and not guarded.limit_capped
    assert guarded.sql.rstrip().endswith("LIMIT 200")
    # The executed statement asks for one extra row to detect truncation.
    assert guarded.probe_sql.rstrip().endswith("LIMIT 201")


def test_limit_is_capped_when_too_large():
    guarded = guard("SELECT * FROM v_balls LIMIT 5000", max_rows=MAX_ROWS)
    assert guarded.limit == MAX_ROWS and guarded.limit_capped and not guarded.limit_injected
    assert "5000" not in guarded.sql


def test_a_smaller_limit_is_kept_as_written():
    guarded = guard("SELECT * FROM v_balls LIMIT 10 OFFSET 5", max_rows=MAX_ROWS)
    assert guarded.limit == 10 and not guarded.limit_injected and not guarded.limit_capped
    # No extra probe row: the user asked for exactly ten.
    assert "LIMIT 10" in guarded.probe_sql and "LIMIT 11" not in guarded.probe_sql
    assert "OFFSET 5" in guarded.sql


def test_a_non_literal_limit_is_replaced_by_the_cap():
    guarded = guard("SELECT * FROM v_balls LIMIT 10 + 5000", max_rows=MAX_ROWS)
    assert guarded.limit == MAX_ROWS


# ------------------------------------------------- statements that are not SELECT
@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE matches",
        "DELETE FROM matches",
        "UPDATE matches SET winner = 'x'",
        "INSERT INTO matches SELECT * FROM matches",
        "CREATE TABLE x AS SELECT 1",
        "COPY (SELECT * FROM v_balls) TO 'out.csv'",
        "PRAGMA database_list",
        "ATTACH 'other.db' AS other",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET memory_limit = '10GB'",
        "EXPORT DATABASE 'dump'",
        "DESCRIBE matches",
        "SHOW TABLES",
        "CALL pragma_table_info('matches')",
        "CHECKPOINT",
        "(SELECT * FROM v_balls)",
        "SELECT * FROM v_balls UNION ALL SELECT * FROM v_balls",
    ],
)
def test_anything_but_a_single_select_is_rejected(sql):
    assert rule_for(sql) in {"not_select", "forbidden_statement", "syntax"}


def test_two_statements_are_rejected():
    assert rule_for("SELECT 1; DROP TABLE matches") == "multiple_statements"


def test_a_second_statement_hidden_after_a_comment_is_rejected():
    assert rule_for("SELECT * FROM v_balls -- looks harmless\n; DROP TABLE matches") == (
        "multiple_statements"
    )


def test_a_statement_inside_a_comment_is_never_executed():
    # The DROP is only a comment here, so the query is safe; and because the
    # executed SQL is regenerated from the parsed tree, the comment is gone.
    guarded = guard("SELECT 1 AS one /* ; DROP TABLE matches */ FROM v_balls", max_rows=MAX_ROWS)
    assert "DROP" not in guarded.sql and "DROP" not in guarded.probe_sql
    assert "--" not in guarded.sql and "/*" not in guarded.sql


def test_select_into_is_rejected():
    assert rule_for("SELECT * INTO copy_of_balls FROM v_balls") in {
        "forbidden_statement",
        "table_not_allowed",
    }


# ------------------------------------------------------------ table allowlist
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM matches",
        "SELECT * FROM deliveries",
        "SELECT * FROM players",
        "SELECT * FROM ingest_log",
        "SELECT * FROM v_balls WHERE batter IN (SELECT name FROM players)",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM main.v_balls",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM '/etc/passwd'",
        'SELECT * FROM "data.csv"',
        "FROM matches",
    ],
)
def test_only_the_three_views_may_be_read(sql):
    assert rule_for(sql) == "table_not_allowed"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM read_parquet('s3://bucket/file.parquet')",
        "SELECT * FROM read_json('file.json')",
        "SELECT * FROM glob('/home/*')",
        "SELECT * FROM duckdb_tables()",
        "SELECT * FROM pragma_table_info('matches')",
        "SELECT * FROM query_table('matches')",
        "SELECT * FROM query('SELECT * FROM matches')",
        "SELECT * FROM range(1000000000)",
        "SELECT * FROM v_balls, read_csv('x.csv')",
    ],
)
def test_table_functions_are_rejected(sql):
    assert rule_for(sql) == "table_function"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT getenv('HOME') FROM v_balls",
        "SELECT current_setting('access_mode') FROM v_balls",
        "SELECT unnest(range(1000000000)) FROM v_balls",
        "SELECT read_text('/etc/passwd') FROM v_balls",
    ],
)
def test_denied_scalar_functions_are_rejected(sql):
    assert rule_for(sql) == "function_denied"


# --------------------------------------------------------------- CTE rules
def test_recursive_cte_is_rejected():
    assert rule_for(
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r) SELECT * FROM r"
    ) in {"recursive_cte", "not_select"}


@pytest.mark.parametrize("name", ["matches", "deliveries", "players", "v_balls", "duckdb_x"])
def test_a_cte_may_not_shadow_a_real_table(name):
    # Otherwise a reference outside the CTE's scope would reach the base table.
    assert rule_for(f"WITH {name} AS (SELECT 1 AS x) SELECT * FROM {name}") == "cte_name"


# ------------------------------------------------------------- other rules
def test_query_parameters_are_rejected():
    assert rule_for("SELECT * FROM v_balls WHERE batter = ?") == "parameter"
    assert rule_for("SELECT * FROM v_balls WHERE batter = $1") == "parameter"


@pytest.mark.parametrize("sql", ["", "   ", ";;", "SELEC * FRM v_balls"])
def test_empty_or_unparseable_sql_is_rejected(sql):
    assert rule_for(sql) in {"empty", "syntax", "multiple_statements", "not_select"}


def test_overlong_sql_is_rejected():
    assert (
        rule_for("SELECT 1 FROM v_balls WHERE batter = '" + "x" * MAX_SQL_CHARS + "'") == "too_long"
    )


def test_rejection_message_is_suitable_for_a_repair_prompt():
    with pytest.raises(GuardRejected) as error:
        guard("SELECT * FROM deliveries", max_rows=MAX_ROWS)
    assert "v_balls" in (error.value.detail or "")
    assert error.value.http_status == 422
