"""Database access: read-only enforcement, isolation, row cap and timeout.

These tests exercise the second safety layer on its own, by handing the
executor SQL that would never get past the guard. The point is to prove that
even if the guard had a bug, the connection itself refuses to do harm.
"""

from __future__ import annotations

import pytest

from app.core import db
from app.core.db import Database
from app.core.errors import DatabaseUnavailable, QueryFailed, QueryTimeout
from app.core.validators.sql_guard import GuardedSQL, guard


@pytest.fixture
def database(fixture_db):
    handle = Database(fixture_db, max_rows=50, timeout_s=10)
    yield handle
    handle.close()


def unguarded(sql: str, limit: int = 50) -> GuardedSQL:
    """Wrap raw SQL as if the guard had approved it (tests only)."""
    return GuardedSQL(
        sql=sql, probe_sql=sql, limit=limit, tables=(), limit_injected=False, limit_capped=False
    )


def test_run_query_returns_columns_rows_and_timing(database):
    result = database.run_query(
        guard("SELECT batter, SUM(batter_runs) AS runs FROM v_balls GROUP BY batter", max_rows=5)
    )
    assert result.columns == ["batter", "runs"]
    assert len(result.rows) == 5
    assert result.elapsed_ms >= 0
    assert result.records()[0].keys() == {"batter", "runs"}


def test_truncation_is_reported_exactly(database):
    many = database.run_query(guard("SELECT * FROM v_players", max_rows=5))
    assert many.truncated and len(many.rows) == 5
    # Thirty-three players exist; asking for all of them is not truncation.
    everyone = database.run_query(guard("SELECT * FROM v_players", max_rows=33))
    assert not everyone.truncated and len(everyone.rows) == 33
    # A limit the user wrote themselves is never reported as truncation.
    explicit = database.run_query(guard("SELECT * FROM v_players LIMIT 3", max_rows=50))
    assert not explicit.truncated and len(explicit.rows) == 3


def test_run_query_refuses_a_raw_string(database):
    with pytest.raises(TypeError):
        database.run_query("SELECT 1")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO matches SELECT * FROM matches",
        "UPDATE players SET name = 'x'",
        "DELETE FROM deliveries",
        "DROP TABLE matches",
        "CREATE TABLE scratch (x INTEGER)",
    ],
)
def test_writes_fail_on_the_read_only_connection(database, sql):
    with pytest.raises(QueryFailed) as error:
        database.run_query(unguarded(sql))
    assert "read-only" in (error.value.detail or "").lower()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "COPY (SELECT 1) TO '/tmp/cricket_ai_should_not_exist.csv'",
        "ATTACH '/tmp/cricket_ai_other.duckdb' AS other",
        "INSTALL httpfs",
        "EXPORT DATABASE '/tmp/cricket_ai_export'",
    ],
)
def test_file_and_network_access_is_disabled(database, sql):
    with pytest.raises(QueryFailed):
        database.run_query(unguarded(sql))


@pytest.mark.parametrize(
    "sql", ["SET enable_external_access = true", "SET memory_limit = '64GB'", "SET threads = 64"]
)
def test_configuration_is_locked(database, sql):
    with pytest.raises(QueryFailed) as error:
        database.run_query(unguarded(sql))
    assert "locked" in (error.value.detail or "").lower()


def test_slow_query_is_interrupted(fixture_db):
    impatient = Database(fixture_db, max_rows=10, timeout_s=0.2)
    try:
        # Passes the guard (only an allowlisted view) yet is enormously
        # expensive: a four-way cross join. This is why a timeout is needed.
        slow = guard(
            "SELECT COUNT(*) FROM v_balls a, v_balls b, v_balls c, v_balls d "
            "WHERE (a.batter_runs + b.batter_runs + c.batter_runs + d.batter_runs) % 7 = 3",
            max_rows=10,
        )
        with pytest.raises(QueryTimeout):
            impatient.run_query(slow)
        # The connection must stay usable for the next request.
        assert impatient.run_internal("SELECT 42").rows == [[42]]
    finally:
        impatient.close()


def test_database_errors_keep_only_the_first_line(database):
    with pytest.raises(QueryFailed) as error:
        database.run_query(unguarded("SELECT no_such_column FROM v_balls"))
    assert "\n" not in (error.value.detail or "")
    assert "no_such_column" in (error.value.detail or "")


def test_missing_file_reports_database_unavailable(tmp_path):
    missing = Database(tmp_path / "absent.duckdb", max_rows=10, timeout_s=1)
    assert missing.ping() is False
    with pytest.raises(DatabaseUnavailable):
        missing.run_internal("SELECT 1")


def test_values_are_json_serialisable(database):
    import json

    result = database.run_internal(
        "SELECT match_date, match_year, is_super_over_match, win_by_runs, "
        "CAST(1.5 AS DECIMAL(4, 2)) AS dec, CAST('nan' AS DOUBLE) AS not_a_number "
        "FROM v_matches ORDER BY match_date LIMIT 1"
    )
    row = result.rows[0]
    assert row[0] == "2023-04-05" and row[1] == 2023 and row[2] is False
    assert row[4] == 1.5 and row[5] is None
    json.dumps(result.rows)  # must not raise


def test_internal_queries_bind_parameters(database):
    rows = database.run_internal("SELECT name FROM v_players WHERE name = ?", ["x' OR '1'='1"]).rows
    assert rows == []


def test_version_is_stable_and_content_based(database, fixture_db):
    second = Database(fixture_db, max_rows=10, timeout_s=5)
    try:
        assert database.version() == second.version()
        assert len(database.version()) == 12
    finally:
        second.close()


def test_module_level_api_uses_the_configured_database(wired):
    assert db.get_db().ping()
    result = db.run_query(guard("SELECT COUNT(*) AS n FROM v_matches", max_rows=10))
    assert result.rows == [[3]]
    assert db.run_internal("SELECT COUNT(*) FROM ingest_log").rows == [[3]]


def test_resource_caps_come_from_settings(fixture_db):
    small = Database(fixture_db, max_rows=10, timeout_s=5, memory_limit_mb=128, threads=1)
    try:
        threads, memory = small.run_internal(
            "SELECT current_setting('threads'), current_setting('memory_limit')"
        ).rows[0]
    finally:
        small.close()
    assert int(threads) == 1
    assert "122" in memory or "128" in memory  # DuckDB reports 128 MB as 122.0 MiB
