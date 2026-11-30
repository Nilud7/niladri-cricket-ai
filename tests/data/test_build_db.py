"""Tests for the Cricsheet loader (``scripts/build_db.py``).

The loader is the single source of truth for every number the app reports,
so the derived columns are checked against hand-countable fixture deliveries.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import duckdb
import pytest

from scripts.build_db import (
    MatchFormatError,
    SeedError,
    SkipMatch,
    build,
    load_seed,
    parse_match,
    phase_for_over,
)
from tests.fixtures.make_fixtures import MATCH_DIR

FIXTURES = MATCH_DIR.parent
SEED_HEADER = (
    "player_id,name,full_name,batting_hand,bowling_arm,bowling_category,bowling_style\n"
)


@pytest.fixture
def con(fixture_db: Path):
    connection = duckdb.connect(str(fixture_db), read_only=True)
    yield connection
    connection.close()


def scalar(con, sql: str, params=None):
    return con.execute(sql, params or []).fetchone()[0]


# --------------------------------------------------------------------------
# Pure parsing
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("over", "phase"), [(1, "powerplay"), (6, "powerplay"), (7, "middle"), (15, "middle"),
                        (16, "death"), (20, "death")]
)
def test_phase_boundaries(over, phase):
    assert phase_for_over(over) == phase


def test_parse_match_flattens_rows():
    parsed = parse_match(MATCH_DIR / "900001.json")
    assert parsed.match_id == "900001"
    assert parsed.delivery_rows
    assert {row["over_no"] for row in parsed.delivery_rows} >= {1}  # 1-based overs
    assert min(row["over_no"] for row in parsed.delivery_rows) == 1


def _rewrite(tmp_path: Path, mutate) -> Path:
    data = json.loads((MATCH_DIR / "900001.json").read_text(encoding="utf-8"))
    mutate(data)
    path = tmp_path / "match.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_womens_and_non_t20_matches_are_skipped(tmp_path):
    with pytest.raises(SkipMatch):
        parse_match(_rewrite(tmp_path, lambda d: d["info"].update(gender="female")))
    with pytest.raises(SkipMatch):
        parse_match(_rewrite(tmp_path, lambda d: d["info"].update(match_type="ODI")))


def test_missing_required_fields_are_format_errors(tmp_path):
    with pytest.raises(MatchFormatError):
        parse_match(_rewrite(tmp_path, lambda d: d["info"].pop("dates")))
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(MatchFormatError):
        parse_match(bad)


# --------------------------------------------------------------------------
# Derived columns, checked on the scripted first over of match 900001
# --------------------------------------------------------------------------
def first_over(con):
    return con.execute(
        "SELECT ball_in_over, batter_runs, extras_wides, extras_noballs, extras_byes, "
        "extras_legbyes, total_runs, is_legal_ball, is_batter_ball, runs_conceded, is_dot, "
        "is_four, is_six, is_wicket, is_bowler_wicket FROM deliveries "
        "WHERE match_id = '900001' AND innings_no = 1 AND over_no = 1 ORDER BY ball_in_over"
    ).fetchall()


def test_scripted_over_has_eight_deliveries_and_six_legal_balls(con):
    rows = first_over(con)
    assert len(rows) == 8
    assert sum(r[7] for r in rows) == 6  # wide and no-ball are not legal


def test_wide_is_not_a_ball_faced_but_a_no_ball_is(con):
    rows = first_over(con)
    wide, no_ball = rows[1], rows[2]
    assert wide[2] == 1 and wide[8] is False
    assert no_ball[3] == 1 and no_ball[8] is True and no_ball[12] is True  # six off a no-ball


def test_byes_and_leg_byes_are_not_charged_to_the_bowler(con):
    rows = first_over(con)
    leg_bye, bye = rows[3], rows[4]
    assert leg_bye[5] == 1 and leg_bye[9] == 0
    assert bye[4] == 2 and bye[9] == 0
    # A bye is a legal ball but not a dot (runs were scored).
    assert bye[7] is True and bye[10] is False


def test_all_run_four_is_not_a_boundary(con):
    last = first_over(con)[-1]
    assert last[1] == 4 and last[11] is False


def test_bowled_is_a_bowler_wicket(con):
    bowled = first_over(con)[6]
    assert bowled[13] is True and bowled[14] is True


def test_runs_conceded_identity_holds_everywhere(con):
    bad = scalar(
        con,
        "SELECT count(*) FROM deliveries WHERE runs_conceded <> "
        "batter_runs + extras_wides + extras_noballs",
    )
    assert bad == 0


def test_retired_hurt_is_not_a_wicket(con):
    row = con.execute(
        "SELECT is_wicket, wicket_kind FROM deliveries WHERE wicket_kind = 'retired hurt'"
    ).fetchall()
    assert row and all(is_wicket is False for is_wicket, _ in row)


def test_penalty_runs_count_toward_the_total_but_not_the_bowler(con):
    rows = con.execute(
        "SELECT total_runs, runs_conceded, is_legal_ball FROM deliveries WHERE extras_penalty > 0"
    ).fetchall()
    assert rows == [(5, 0, True)]


def test_run_out_is_not_credited_to_the_bowler(con):
    rows = con.execute(
        "SELECT is_wicket, is_bowler_wicket FROM deliveries WHERE wicket_kind = 'run out'"
    ).fetchall()
    assert rows and all(w and not b for w, b in rows)


def test_super_over_is_flagged_and_excluded_from_v_balls(con):
    assert scalar(con, "SELECT count(*) FROM deliveries WHERE is_super_over") > 0
    assert scalar(con, "SELECT count(*) FROM deliveries WHERE is_super_over AND phase IS NOT NULL") == 0
    assert scalar(con, "SELECT count(*) FROM v_balls") == scalar(
        con, "SELECT count(*) FROM deliveries WHERE NOT is_super_over"
    )
    assert scalar(con, "SELECT result FROM matches WHERE match_id = '900003'") == "tie"


# --------------------------------------------------------------------------
# Players
# --------------------------------------------------------------------------
def test_shared_scorecard_names_are_numbered_and_unique(con):
    names = [r[0] for r in con.execute("SELECT name FROM players WHERE name LIKE 'V Rao%' ORDER BY name").fetchall()]
    assert names == ["V Rao (1)", "V Rao (2)"]
    assert scalar(con, "SELECT count(*) - count(DISTINCT name) FROM players") == 0


def test_seed_attributes_are_applied(con):
    assert scalar(con, "SELECT count(*) FROM players WHERE batting_hand IS NOT NULL") > 0
    # Players missing from the seed fall back to the scorecard name.
    assert scalar(con, "SELECT count(*) FROM players WHERE full_name IS NULL") == 0


# --------------------------------------------------------------------------
# Whole build
# --------------------------------------------------------------------------
def test_build_is_idempotent_and_reports_unmatched_seed_rows(tmp_path):
    raw = tmp_path / "raw"
    shutil.copytree(MATCH_DIR, raw)
    db_path = tmp_path / "cricket.duckdb"
    seed = FIXTURES / "player_attributes.csv"
    quiet = {"log": lambda _m: None}

    first = build(raw, db_path, seed, **quiet)
    assert first.loaded == 3 and not first.failed
    assert "Not In Database" in first.seed_unmatched

    second = build(raw, db_path, seed, **quiet)
    assert second.loaded == 0 and second.already_loaded == 3

    forced = build(raw, db_path, seed, force=True, **quiet)
    assert forced.loaded == 3
    with duckdb.connect(str(db_path), read_only=True) as con:
        assert scalar(con, "SELECT count(*) FROM deliveries") == first.deliveries_loaded


def test_a_bad_file_is_reported_and_does_not_stop_the_run(tmp_path):
    raw = tmp_path / "raw"
    shutil.copytree(MATCH_DIR, raw)
    (raw / "999999.json").write_text("{broken", encoding="utf-8")
    report = build(raw, tmp_path / "db.duckdb", None, log=lambda _m: None)
    assert report.loaded == 3
    assert "999999.json" in report.failed


# --------------------------------------------------------------------------
# Seed validation
# --------------------------------------------------------------------------
def write_seed(tmp_path: Path, *rows: str) -> Path:
    path = tmp_path / "seed.csv"
    path.write_text(SEED_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_valid_seed_row_loads(tmp_path):
    rows = load_seed(write_seed(tmp_path, ",A Batter,Alex Batter,left,right,spin,offbreak"))
    assert rows[0].batting_hand == "left" and rows[0].bowling_style == "offbreak"


@pytest.mark.parametrize(
    "row",
    [
        ",A Batter,,sideways,,,",  # not a batting hand
        ",A Batter,,,right,pace,offbreak",  # spin style with a pace category
        ",A Batter,,,left,spin,offbreak",  # offbreak is a right-arm style
        ",,,,,,",  # no name
    ],
)
def test_invalid_seed_rows_are_rejected(tmp_path, row):
    with pytest.raises(SeedError):
        load_seed(write_seed(tmp_path, row))


def test_abandoned_match_without_deliveries_loads_as_a_match_row(tmp_path):
    def abandon(data):
        data["innings"] = []
        data["info"]["outcome"] = {"result": "no result"}

    path = _rewrite(tmp_path, abandon)
    parsed = parse_match(path)
    assert parsed.delivery_rows == []
    assert parsed.match_row["result"] == "no result"
