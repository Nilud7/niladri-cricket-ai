"""Data-quality checks and coverage report for the built database.

Run from the repository root::

    python -m scripts.qa_db                # checks data/cricket.duckdb
    python -m scripts.qa_db --db /tmp/fixture.duckdb

Exit code 0 means every check passed (warnings allowed); 1 means at least one
check failed. The loader is only trusted because this script can disagree with
it: the run totals are compared with Cricsheet's own chase targets and winning
margins, which the loader does not use to compute anything.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings
from app.core.db import Database
from app.core.errors import AppError

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
# Real scorecards contain a handful of oddities (penalty runs awarded between
# innings, targets revised without a method flag). A small mismatch rate is
# reported as a warning; anything larger points at a loader bug.
DEFAULT_MISMATCH_TOLERANCE = 0.01


@dataclass(frozen=True)
class Check:
    """Outcome of one data-quality rule."""

    name: str
    status: str
    detail: str


def _scalar(database: Database, sql: str) -> int:
    return int(database.run_internal(sql).rows[0][0] or 0)


def _zero_check(database: Database, name: str, sql: str, what: str) -> Check:
    """A rule that passes when the query counts zero offending rows."""
    count = _scalar(database, sql)
    return Check(name, PASS if count == 0 else FAIL, f"{count} {what}")


def run_checks(
    database: Database, *, mismatch_tolerance: float = DEFAULT_MISMATCH_TOLERANCE
) -> list[Check]:
    """Run every rule and return the results in a stable order."""
    checks: list[Check] = []

    matches = _scalar(database, "SELECT count(*) FROM matches")
    deliveries = _scalar(database, "SELECT count(*) FROM deliveries")
    checks.append(
        Check(
            "database has data",
            PASS if matches and deliveries else FAIL,
            f"{matches} matches, {deliveries} deliveries",
        )
    )
    checks.append(
        _zero_check(
            database,
            "every delivery belongs to a match",
            "SELECT count(*) FROM deliveries AS d "
            "WHERE d.match_id IS NULL OR d.match_id NOT IN (SELECT match_id FROM matches)",
            "deliveries with a missing or unknown match_id",
        )
    )
    checks.append(
        _zero_check(
            database,
            "every player id exists in players",
            "SELECT count(*) FROM deliveries AS d WHERE "
            "d.batter_id NOT IN (SELECT player_id FROM players) "
            "OR d.bowler_id NOT IN (SELECT player_id FROM players) "
            "OR d.non_striker_id NOT IN (SELECT player_id FROM players) "
            "OR (d.player_out_id IS NOT NULL "
            "    AND d.player_out_id NOT IN (SELECT player_id FROM players))",
            "deliveries referencing an unknown player",
        )
    )
    checks.append(
        _zero_check(
            database,
            "player names are unique",
            "SELECT count(*) - count(DISTINCT name) FROM players",
            "duplicate scorecard names",
        )
    )
    checks.append(
        _zero_check(
            database,
            "derived columns are self-consistent",
            "SELECT count(*) FROM deliveries WHERE "
            "total_runs <> batter_runs + extras_wides + extras_noballs + extras_byes "
            "             + extras_legbyes + extras_penalty "
            "OR runs_conceded <> batter_runs + extras_wides + extras_noballs "
            "OR is_legal_ball <> (extras_wides = 0 AND extras_noballs = 0) "
            "OR is_batter_ball <> (extras_wides = 0) "
            "OR (is_bowler_wicket AND NOT is_wicket) "
            "OR (is_dot AND (NOT is_legal_ball OR total_runs <> 0)) "
            "OR (NOT is_super_over AND phase IS DISTINCT FROM CASE "
            "      WHEN over_no <= 6 THEN 'powerplay' WHEN over_no <= 15 THEN 'middle' "
            "      ELSE 'death' END) "
            "OR (is_super_over AND phase IS NOT NULL) "
            "OR over_no < 1 OR ball_in_over < 1",
            "deliveries breaking a derived-column identity",
        )
    )
    checks.append(
        _zero_check(
            database,
            "v_balls excludes exactly the super overs",
            "SELECT abs((SELECT count(*) FROM v_balls) "
            "- (SELECT count(*) FROM deliveries WHERE NOT is_super_over))",
            "rows of difference between v_balls and non-super-over deliveries",
        )
    )
    checks.append(_legal_ball_check(database))
    checks.append(_target_check(database, mismatch_tolerance))
    checks.append(_margin_check(database, mismatch_tolerance))
    return checks


def _legal_ball_check(database: Database) -> Check:
    """No regulation innings may contain more than 120 legal balls.

    Cricsheet records the occasional over the umpires miscounted; an innings
    carrying that flag may legitimately run to 121 balls and is only warned on.
    """
    rows = database.run_internal(
        "SELECT d.match_id, d.innings_no, count(*) FILTER (WHERE d.is_legal_ball) AS legal, "
        "       any_value(i.miscounted_overs) AS miscounted "
        "FROM deliveries AS d JOIN innings AS i USING (match_id, innings_no) "
        "WHERE NOT d.is_super_over GROUP BY d.match_id, d.innings_no HAVING legal > 120 "
        "ORDER BY d.match_id, d.innings_no"
    ).rows
    unexplained = [r for r in rows if not r[3]]
    explained = [r for r in rows if r[3]]
    name = "no innings exceeds 120 legal balls"
    if unexplained:
        sample = ", ".join(f"{r[0]}#{r[1]}={r[2]}" for r in unexplained[:5])
        return Check(name, FAIL, f"{len(unexplained)} innings over the limit ({sample})")
    if explained:
        return Check(name, WARN, f"{len(explained)} innings exceed 120 due to miscounted overs")
    return Check(name, PASS, "0 innings over the limit")


_INNINGS_TOTALS = (
    "WITH totals AS ("
    "  SELECT d.match_id, d.innings_no, "
    "         sum(d.total_runs) + any_value(i.penalty_runs_pre + i.penalty_runs_post) AS runs "
    "  FROM deliveries AS d JOIN innings AS i USING (match_id, innings_no) "
    "  WHERE NOT d.is_super_over GROUP BY d.match_id, d.innings_no) "
)


def _rate_check(name: str, eligible: int, mismatches: list[list], tolerance: float) -> Check:
    if eligible == 0:
        return Check(name, WARN, "no eligible matches to compare")
    rate = len(mismatches) / eligible
    sample = ", ".join(str(row[0]) for row in mismatches[:8])
    detail = f"{len(mismatches)} of {eligible} matches differ" + (f" ({sample})" if sample else "")
    if not mismatches:
        return Check(name, PASS, detail)
    return Check(name, WARN if rate <= tolerance else FAIL, detail)


def _target_check(database: Database, tolerance: float) -> Check:
    """First-innings total + 1 must equal the chase target Cricsheet published."""
    base = (
        _INNINGS_TOTALS + "SELECT m.match_id, first.runs, chase.target_runs "
        "FROM matches AS m "
        "JOIN totals AS first ON first.match_id = m.match_id AND first.innings_no = 1 "
        "JOIN innings AS chase ON chase.match_id = m.match_id AND chase.innings_no = 2 "
        "WHERE m.method IS NULL AND chase.target_runs IS NOT NULL AND NOT chase.is_super_over"
    )
    eligible = _scalar(database, f"SELECT count(*) FROM ({base})")  # noqa: S608 - constant SQL
    mismatches = database.run_internal(
        f"SELECT * FROM ({base}) WHERE runs + 1 <> target_runs ORDER BY 1"  # noqa: S608
    ).rows
    return _rate_check("innings totals match Cricsheet targets", eligible, mismatches, tolerance)


def _margin_check(database: Database, tolerance: float) -> Check:
    """For wins by runs, our two innings totals must reproduce the margin."""
    base = (
        _INNINGS_TOTALS + "SELECT m.match_id, first.runs - second.runs AS margin, m.win_by_runs "
        "FROM matches AS m "
        "JOIN totals AS first ON first.match_id = m.match_id AND first.innings_no = 1 "
        "JOIN totals AS second ON second.match_id = m.match_id AND second.innings_no = 2 "
        "WHERE m.method IS NULL AND m.result = 'win' AND m.win_by_runs IS NOT NULL"
    )
    eligible = _scalar(database, f"SELECT count(*) FROM ({base})")  # noqa: S608 - constant SQL
    mismatches = database.run_internal(
        f"SELECT * FROM ({base}) WHERE margin <> win_by_runs ORDER BY 1"  # noqa: S608
    ).rows
    return _rate_check("winning margins match our totals", eligible, mismatches, tolerance)


def coverage_report(database: Database, *, missing_top: int = 15) -> list[str]:
    """Human-readable coverage summary: volume by season and attribute coverage."""
    lines: list[str] = []
    span = database.run_internal(
        "SELECT min(match_date), max(match_date), count(*), count(DISTINCT competition) "
        "FROM matches"
    ).rows[0]
    lines.append(f"Matches: {span[2]} across {span[3]} competition(s), {span[0]} to {span[1]}")

    lines.append("Rows per season:")
    seasons = database.run_internal(
        "SELECT m.competition, m.season, count(DISTINCT m.match_id) AS matches, count(*) AS balls "
        "FROM matches AS m JOIN deliveries AS d USING (match_id) "
        "GROUP BY m.competition, m.season ORDER BY m.competition, min(m.match_date)"
    ).rows
    for competition, season, match_count, balls in seasons:
        lines.append(f"  {competition} {season}: {match_count} matches, {balls} deliveries")

    coverage = database.run_internal(
        "SELECT count(*), "
        "count(*) FILTER (WHERE bowling_style IS NOT NULL), "
        "count(*) FILTER (WHERE bowling_category IS NOT NULL), "
        "count(*) FILTER (WHERE batting_hand IS NOT NULL) FROM v_balls"
    ).rows[0]
    total = coverage[0] or 1
    lines.append(f"Balls with known bowler style   : {coverage[1] / total:6.1%}")
    lines.append(f"Balls with known bowler category: {coverage[2] / total:6.1%}")
    lines.append(f"Balls with known batting hand   : {coverage[3] / total:6.1%}")

    players = database.run_internal(
        "SELECT count(*), count(*) FILTER (WHERE bowling_style IS NOT NULL OR "
        "batting_hand IS NOT NULL) FROM players"
    ).rows[0]
    lines.append(f"Players with any seeded attribute: {players[1]} of {players[0]}")

    if missing_top > 0:
        lines.append(f"Most-used bowlers without a bowling style (top {missing_top}):")
        bowlers = database.run_internal(
            "SELECT bowler, count(*) AS balls FROM v_balls WHERE bowling_style IS NULL "
            "GROUP BY bowler ORDER BY balls DESC, bowler LIMIT ?",
            [missing_top],
        ).rows
        lines.extend(f"  {name}: {balls} balls bowled" for name, balls in bowlers)
        lines.append(f"Most-used batters without a batting hand (top {missing_top}):")
        batters = database.run_internal(
            "SELECT batter, count(*) AS balls FROM v_balls WHERE batting_hand IS NULL "
            "GROUP BY batter ORDER BY balls DESC, batter LIMIT ?",
            [missing_top],
        ).rows
        lines.extend(f"  {name}: {balls} balls faced" for name, balls in batters)
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--db", type=Path, default=settings.db_path)
    parser.add_argument("--missing-top", type=int, default=15)
    parser.add_argument("--tolerance", type=float, default=DEFAULT_MISMATCH_TOLERANCE)
    args = parser.parse_args(argv)

    # The QA queries scan whole tables, so they get a longer timeout than the app.
    database = Database(args.db, max_rows=settings.max_rows, timeout_s=120.0)
    try:
        checks = run_checks(database, mismatch_tolerance=args.tolerance)
        report = coverage_report(database, missing_top=args.missing_top)
    except AppError as exc:
        print(f"QA could not run: {exc.message} {exc.detail or ''}")
        return 1
    finally:
        database.close()

    print("Data quality checks")
    for check in checks:
        print(f"  {check.status:4}  {check.name} - {check.detail}")
    print("\nCoverage report")
    for line in report:
        print(f"  {line}")
    failed = [check for check in checks if check.status == FAIL]
    print(f"\nResult: {'FAILED' if failed else 'OK'} ({len(failed)} failing check(s))")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
