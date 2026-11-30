"""Tests for the data-quality script (``scripts/qa_db.py``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import duckdb

from app.core.db import Database
from scripts.qa_db import FAIL, PASS, coverage_report, main, run_checks


def test_every_check_passes_on_the_fixture(fixture_db):
    database = Database(fixture_db, max_rows=50, timeout_s=30)
    try:
        checks = run_checks(database)
        report = coverage_report(database)
    finally:
        database.close()
    failing = [c for c in checks if c.status == FAIL]
    assert not failing, failing
    assert sum(c.status == PASS for c in checks) >= 6
    assert any("match" in line.lower() for line in report)


def test_a_corrupted_total_is_caught(fixture_db, tmp_path):
    # Copy the fixture and inflate one delivery: the innings total no longer
    # agrees with Cricsheet's chase target, which the loader never uses.
    broken = tmp_path / "broken.duckdb"
    shutil.copy(fixture_db, broken)
    with duckdb.connect(str(broken)) as con:
        con.execute(
            "UPDATE deliveries SET total_runs = total_runs + 50, batter_runs = batter_runs + 50, "
            "runs_conceded = runs_conceded + 50 "
            "WHERE match_id = '900001' AND innings_no = 1 AND over_no = 2 AND ball_in_over = 1"
        )
    database = Database(broken, max_rows=50, timeout_s=30)
    try:
        checks = {c.name: c for c in run_checks(database, mismatch_tolerance=0.0)}
    finally:
        database.close()
    assert any(c.status == FAIL for c in checks.values())


def test_cli_exit_codes(fixture_db, tmp_path, capsys):
    assert main(["--db", str(fixture_db)]) == 0
    assert "Result: OK" in capsys.readouterr().out
    assert main(["--db", str(Path(tmp_path / "missing.duckdb"))]) == 1
