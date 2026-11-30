"""Build the DuckDB cricket database from Cricsheet ball-by-ball JSON files.

Run from the repository root::

    python -m scripts.build_db                    # uses data/raw/ipl_json by default
    python -m scripts.build_db --raw-dir tests/fixtures/matches --db /tmp/fixture.duckdb \
        --seed tests/fixtures/player_attributes.csv

Design notes
------------
* **Idempotent.** Each match is loaded inside one transaction that deletes the
  match's existing rows and inserts them again, then records the file in
  ``ingest_log``. Files already in the log are skipped, so a second run adds
  nothing. ``--force`` reloads everything through the same transaction.
* **Derived columns are computed here, once.** The language model never has to
  work out whether a wide counts as a ball faced; it reads ``is_batter_ball``.
* **Parsing is a pure function** (:func:`parse_match`) with no database access,
  which keeps it easy to test against hand-written JSON.

Every edge-case decision made below is recorded in ``docs/DECISIONS.md``.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import duckdb

from app.config import REPO_ROOT, get_settings

SQL_DIR = Path(__file__).resolve().parent / "sql"

# Dismissals the bowler gets credit for. Run outs and the rare "obstructing the
# field" style dismissals are wickets for the team but not for the bowler.
BOWLER_WICKET_KINDS = frozenset(
    {"bowled", "caught", "lbw", "stumped", "caught and bowled", "hit wicket"}
)
# Cricsheet lists these under "wickets", but the batter is not out.
NON_DISMISSAL_KINDS = frozenset({"retired hurt", "retired not out"})
# Phase boundaries assume a 20-over match, so other formats are skipped for now.
SUPPORTED_MATCH_TYPES = frozenset({"T20", "IT20"})
SUPPORTED_GENDERS = frozenset({"male"})

# Controlled vocabulary for the hand-curated player attributes.
BATTING_HANDS = frozenset({"left", "right"})
BOWLING_ARMS = frozenset({"left", "right"})
BOWLING_CATEGORIES = frozenset({"pace", "spin"})
PACE_STYLES = frozenset({"fast", "medium-fast", "medium"})
# Spin styles imply the bowling arm, so the seed loader can cross-check them.
SPIN_STYLE_ARM = {
    "offbreak": "right",
    "legbreak": "right",
    "left-arm-orthodox": "left",
    "left-arm-wrist-spin": "left",
}
BOWLING_STYLES = PACE_STYLES | frozenset(SPIN_STYLE_ARM)

SEED_COLUMNS = (
    "player_id",
    "name",
    "full_name",
    "batting_hand",
    "bowling_arm",
    "bowling_category",
    "bowling_style",
)

# Column order and types for bulk inserts. tests/data/test_build_db.py checks
# these against the live schema so they cannot drift from schema.sql.
MATCH_COLUMNS: tuple[tuple[str, str], ...] = (
    ("match_id", "VARCHAR"),
    ("competition", "VARCHAR"),
    ("season", "VARCHAR"),
    ("match_year", "INTEGER"),
    ("match_date", "DATE"),
    ("venue", "VARCHAR"),
    ("city", "VARCHAR"),
    ("team1", "VARCHAR"),
    ("team2", "VARCHAR"),
    ("toss_winner", "VARCHAR"),
    ("toss_decision", "VARCHAR"),
    ("winner", "VARCHAR"),
    ("result", "VARCHAR"),
    ("win_by_runs", "INTEGER"),
    ("win_by_wickets", "INTEGER"),
    ("method", "VARCHAR"),
    ("player_of_match", "VARCHAR"),
    ("player_of_match_id", "VARCHAR"),
    ("gender", "VARCHAR"),
    ("match_type", "VARCHAR"),
    ("is_super_over_match", "BOOLEAN"),
)
INNINGS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("match_id", "VARCHAR"),
    ("innings_no", "INTEGER"),
    ("batting_team", "VARCHAR"),
    ("bowling_team", "VARCHAR"),
    ("is_super_over", "BOOLEAN"),
    ("target_runs", "INTEGER"),
    ("target_overs", "DOUBLE"),
    ("penalty_runs_pre", "INTEGER"),
    ("penalty_runs_post", "INTEGER"),
    ("miscounted_overs", "INTEGER"),
)
DELIVERY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("match_id", "VARCHAR"),
    ("innings_no", "INTEGER"),
    ("is_super_over", "BOOLEAN"),
    ("batting_team", "VARCHAR"),
    ("bowling_team", "VARCHAR"),
    ("over_no", "INTEGER"),
    ("ball_in_over", "INTEGER"),
    ("batter_id", "VARCHAR"),
    ("bowler_id", "VARCHAR"),
    ("non_striker_id", "VARCHAR"),
    ("batter_runs", "INTEGER"),
    ("extras_wides", "INTEGER"),
    ("extras_noballs", "INTEGER"),
    ("extras_byes", "INTEGER"),
    ("extras_legbyes", "INTEGER"),
    ("extras_penalty", "INTEGER"),
    ("total_runs", "INTEGER"),
    ("is_legal_ball", "BOOLEAN"),
    ("is_batter_ball", "BOOLEAN"),
    ("runs_conceded", "INTEGER"),
    ("is_dot", "BOOLEAN"),
    ("is_four", "BOOLEAN"),
    ("is_six", "BOOLEAN"),
    ("is_wicket", "BOOLEAN"),
    ("wicket_kind", "VARCHAR"),
    ("player_out_id", "VARCHAR"),
    ("is_bowler_wicket", "BOOLEAN"),
    ("phase", "VARCHAR"),
)


# Statements used by the loader. They are literals with bound parameters;
# nothing from a data file is ever formatted into SQL text.
_DELETE_MATCH = (
    "DELETE FROM deliveries WHERE match_id = ?",
    "DELETE FROM innings WHERE match_id = ?",
    "DELETE FROM matches WHERE match_id = ?",
)
_INSERT_PLAYERS = (
    "INSERT INTO players (player_id, name, full_name) "
    "SELECT u.player_id, u.name, u.name FROM ("
    "  SELECT unnest(CAST(? AS STRUCT(player_id VARCHAR, name VARCHAR, seen DATE)[])) AS u"
    ") ON CONFLICT (player_id) DO NOTHING"
)
_UPSERT_PLAYER_NAMES = (
    "INSERT INTO player_names (player_id, name, first_seen, last_seen) "
    "SELECT u.player_id, u.name, u.seen, u.seen FROM ("
    "  SELECT unnest(CAST(? AS STRUCT(player_id VARCHAR, name VARCHAR, seen DATE)[])) AS u"
    ") ON CONFLICT (player_id, name) DO UPDATE SET "
    "first_seen = least(player_names.first_seen, excluded.first_seen), "
    "last_seen = greatest(player_names.last_seen, excluded.last_seen)"
)
_UPSERT_INGEST_LOG = (
    "INSERT INTO ingest_log (file_name, match_id, loaded_at, row_count) "
    "VALUES (?, ?, ?, ?) "
    "ON CONFLICT (file_name) DO UPDATE SET match_id = excluded.match_id, "
    "loaded_at = excluded.loaded_at, row_count = excluded.row_count"
)
_SEED_ASSIGNMENTS = (
    "UPDATE players SET full_name = coalesce(?, name), batting_hand = ?, "
    "bowling_arm = ?, bowling_category = ?, bowling_style = ? "
)
_APPLY_SEED_BY_ID = _SEED_ASSIGNMENTS + "WHERE player_id = ? RETURNING player_id"
_APPLY_SEED_BY_NAME = _SEED_ASSIGNMENTS + "WHERE name = ? RETURNING player_id"


class SkipMatch(Exception):
    """The file is valid but out of scope (wrong gender or format)."""


class MatchFormatError(ValueError):
    """The file does not look like a Cricsheet match we can load."""


class SeedError(ValueError):
    """The player attribute seed file contains an invalid row."""


@dataclass(frozen=True)
class ParsedMatch:
    """Rows extracted from one Cricsheet file, ready to insert."""

    match_id: str
    match_date: date
    match_row: dict[str, Any]
    innings_rows: list[dict[str, Any]]
    delivery_rows: list[dict[str, Any]]
    players: dict[str, str]  # player_id -> scorecard name in this file
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SeedRow:
    """One validated row of the player attribute seed."""

    player_id: str | None
    name: str
    full_name: str | None
    batting_hand: str | None
    bowling_arm: str | None
    bowling_category: str | None
    bowling_style: str | None


@dataclass
class BuildReport:
    """Summary of one builder run, printed by the CLI and asserted on by tests."""

    files_seen: int = 0
    loaded: int = 0
    already_loaded: int = 0
    skipped: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    failed: dict[str, str] = field(default_factory=dict)
    deliveries_loaded: int = 0
    warnings: list[str] = field(default_factory=list)
    seed_rows: int = 0
    seed_unmatched: list[str] = field(default_factory=list)
    renamed_players: int = 0

    @property
    def seed_rows_matched(self) -> int:
        return self.seed_rows - len(self.seed_unmatched)


# --------------------------------------------------------------------------
# Parsing (pure functions, no database access)
# --------------------------------------------------------------------------
def phase_for_over(over_no: int) -> str:
    """Map a 1-based over number to its T20 phase."""
    if over_no <= 6:
        return "powerplay"
    if over_no <= 15:
        return "middle"
    return "death"


def parse_match(path: Path) -> ParsedMatch:
    """Flatten one Cricsheet JSON file into table rows.

    Raises:
        SkipMatch: The match is out of scope (not men's T20).
        MatchFormatError: A required field is missing or inconsistent.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        info = data["info"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise MatchFormatError(f"not a Cricsheet match file: {exc}") from exc

    gender = str(info.get("gender", ""))
    match_type = str(info.get("match_type", ""))
    if gender not in SUPPORTED_GENDERS:
        raise SkipMatch(f"gender={gender or 'unknown'}")
    if match_type not in SUPPORTED_MATCH_TYPES:
        raise SkipMatch(f"match_type={match_type or 'unknown'}")

    try:
        return _parse_supported_match(path.stem, data, info, gender, match_type)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise MatchFormatError(f"unexpected structure: {exc!r}") from exc


def _parse_supported_match(
    match_id: str, data: dict[str, Any], info: dict[str, Any], gender: str, match_type: str
) -> ParsedMatch:
    teams = list(info["teams"])
    if len(teams) != 2:
        raise MatchFormatError(f"expected two teams, found {len(teams)}")
    registry: dict[str, str] = (info.get("registry") or {}).get("people") or {}
    match_date = date.fromisoformat(str(info["dates"][0]))
    warnings: list[str] = []
    players: dict[str, str] = {}

    def player_id(name: str) -> str:
        """Resolve a scorecard name to its Cricsheet register id."""
        try:
            pid = registry[name]
        except KeyError:
            raise MatchFormatError(f"player {name!r} is missing from the registry") from None
        players[pid] = name
        return pid

    for squad in (info.get("players") or {}).values():
        for name in squad:
            player_id(name)

    innings_rows: list[dict[str, Any]] = []
    delivery_rows: list[dict[str, Any]] = []
    raw_innings = data.get("innings") or []
    for innings_no, innings in enumerate(raw_innings, start=1):
        batting_team = innings["team"]
        if batting_team not in teams:
            raise MatchFormatError(f"innings team {batting_team!r} is not one of the two teams")
        bowling_team = teams[1] if batting_team == teams[0] else teams[0]
        is_super_over = bool(innings.get("super_over", False))
        target = innings.get("target") or {}
        penalty = innings.get("penalty_runs") or {}
        innings_rows.append(
            {
                "match_id": match_id,
                "innings_no": innings_no,
                "batting_team": batting_team,
                "bowling_team": bowling_team,
                "is_super_over": is_super_over,
                "target_runs": target.get("runs"),
                "target_overs": target.get("overs"),
                "penalty_runs_pre": int(penalty.get("pre", 0)),
                "penalty_runs_post": int(penalty.get("post", 0)),
                "miscounted_overs": len(innings.get("miscounted_overs") or {}),
            }
        )
        for over in innings.get("overs") or []:
            over_no = int(over["over"]) + 1  # Cricsheet numbers overs from 0
            for ball_in_over, delivery in enumerate(over["deliveries"], start=1):
                delivery_rows.append(
                    _delivery_row(
                        delivery,
                        match_id=match_id,
                        innings_no=innings_no,
                        is_super_over=is_super_over,
                        batting_team=batting_team,
                        bowling_team=bowling_team,
                        over_no=over_no,
                        ball_in_over=ball_in_over,
                        player_id=player_id,
                        warnings=warnings,
                    )
                )

    outcome = info.get("outcome") or {}
    margin = outcome.get("by") or {}
    result = "win" if "winner" in outcome else str(outcome.get("result", "unknown"))
    # For a tie settled by a super over (or bowl-out) Cricsheet names the side
    # that went through; we surface it as the winner and keep result = 'tie'.
    winner = outcome.get("winner") or outcome.get("eliminator") or outcome.get("bowl_out")
    event = info.get("event")
    competition = event.get("name") if isinstance(event, dict) else event
    toss = info.get("toss") or {}
    player_of_match = info.get("player_of_match") or []

    match_row = {
        "match_id": match_id,
        "competition": str(competition or match_type),
        "season": str(info.get("season", match_date.year)),
        "match_year": match_date.year,
        "match_date": match_date,
        "venue": info.get("venue"),
        "city": info.get("city"),
        "team1": teams[0],
        "team2": teams[1],
        "toss_winner": toss.get("winner"),
        "toss_decision": toss.get("decision"),
        "winner": winner,
        "result": result,
        "win_by_runs": margin.get("runs"),
        "win_by_wickets": margin.get("wickets"),
        "method": outcome.get("method"),
        "player_of_match": ", ".join(player_of_match) or None,
        # Only the first award winner is linked; joint awards are very rare.
        "player_of_match_id": player_id(player_of_match[0]) if player_of_match else None,
        "gender": gender,
        "match_type": match_type,
        "is_super_over_match": any(bool(i.get("super_over", False)) for i in raw_innings),
    }
    return ParsedMatch(
        match_id=match_id,
        match_date=match_date,
        match_row=match_row,
        innings_rows=innings_rows,
        delivery_rows=delivery_rows,
        players=players,
        warnings=warnings,
    )


def _delivery_row(
    delivery: dict[str, Any],
    *,
    match_id: str,
    innings_no: int,
    is_super_over: bool,
    batting_team: str,
    bowling_team: str,
    over_no: int,
    ball_in_over: int,
    player_id: Callable[[str], str],
    warnings: list[str],
) -> dict[str, Any]:
    """Compute every derived column for a single delivery."""
    runs = delivery["runs"]
    extras = delivery.get("extras") or {}
    batter_runs = int(runs.get("batter", 0))
    wides = int(extras.get("wides", 0))
    noballs = int(extras.get("noballs", 0))
    byes = int(extras.get("byes", 0))
    legbyes = int(extras.get("legbyes", 0))
    penalty = int(extras.get("penalty", 0))
    total_runs = int(runs.get("total", batter_runs + wides + noballs + byes + legbyes + penalty))

    is_legal_ball = wides == 0 and noballs == 0
    # Cricsheet flags all-run fours and sixes so they are not counted as boundaries.
    is_boundary_hit = not bool(runs.get("non_boundary", False))

    wicket_kind: str | None = None
    player_out_id: str | None = None
    wickets = delivery.get("wickets") or []
    if wickets:
        first = wickets[0]
        wicket_kind = str(first["kind"])
        player_out_id = player_id(first["player_out"])
        if len(wickets) > 1:
            # Vanishingly rare; the scalar columns can only describe one of them.
            warnings.append(
                f"{match_id} innings {innings_no} over {over_no}.{ball_in_over}: "
                f"{len(wickets)} wickets on one delivery, only the first is stored"
            )
    is_wicket = wicket_kind is not None and wicket_kind not in NON_DISMISSAL_KINDS

    return {
        "match_id": match_id,
        "innings_no": innings_no,
        "is_super_over": is_super_over,
        "batting_team": batting_team,
        "bowling_team": bowling_team,
        "over_no": over_no,
        "ball_in_over": ball_in_over,
        "batter_id": player_id(delivery["batter"]),
        "bowler_id": player_id(delivery["bowler"]),
        "non_striker_id": player_id(delivery["non_striker"]),
        "batter_runs": batter_runs,
        "extras_wides": wides,
        "extras_noballs": noballs,
        "extras_byes": byes,
        "extras_legbyes": legbyes,
        "extras_penalty": penalty,
        "total_runs": total_runs,
        "is_legal_ball": is_legal_ball,
        "is_batter_ball": wides == 0,  # a no-ball still counts as a ball faced
        "runs_conceded": batter_runs + wides + noballs,  # byes and leg-byes are not the bowler's
        "is_dot": is_legal_ball and total_runs == 0,
        "is_four": batter_runs == 4 and is_boundary_hit,
        "is_six": batter_runs == 6 and is_boundary_hit,
        "is_wicket": is_wicket,
        "wicket_kind": wicket_kind,
        "player_out_id": player_out_id,
        "is_bowler_wicket": is_wicket and wicket_kind in BOWLER_WICKET_KINDS,
        "phase": None if is_super_over else phase_for_over(over_no),
    }


# --------------------------------------------------------------------------
# Seed file
# --------------------------------------------------------------------------
def load_seed(path: Path) -> list[SeedRow]:
    """Read and validate the player attribute seed.

    Raises:
        SeedError: On an unknown column value or an inconsistent row. The
            message carries the line number so the file is easy to fix.
    """
    rows: list[SeedRow] = []
    seen: set[str] = set()
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in SEED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise SeedError(f"{path.name}: missing column(s) {', '.join(missing)}")
        for line_no, raw in enumerate(reader, start=2):
            row = _validate_seed_row({k: (v or "").strip() for k, v in raw.items() if k}, line_no)
            key = row.player_id or row.name
            if key in seen:
                raise SeedError(f"{path.name} row {line_no}: duplicate entry for {key!r}")
            seen.add(key)
            rows.append(row)
    return rows


def _validate_seed_row(raw: dict[str, str], line_no: int) -> SeedRow:
    def fail(message: str) -> SeedError:
        return SeedError(f"seed row {line_no} ({raw.get('name') or '?'}): {message}")

    def optional(column: str, allowed: frozenset[str]) -> str | None:
        value = raw.get(column, "").lower()
        if not value:
            return None
        if value not in allowed:
            raise fail(f"{column}={value!r} is not one of {sorted(allowed)}")
        return value

    name = raw.get("name", "")
    if not name:
        raise fail("name is required")
    hand = optional("batting_hand", BATTING_HANDS)
    arm = optional("bowling_arm", BOWLING_ARMS)
    category = optional("bowling_category", BOWLING_CATEGORIES)
    style = optional("bowling_style", BOWLING_STYLES)

    # Cross-field checks keep the three bowling columns telling one story.
    if style in PACE_STYLES and category != "pace":
        raise fail(f"bowling_style={style!r} requires bowling_category='pace'")
    if style in SPIN_STYLE_ARM:
        if category != "spin":
            raise fail(f"bowling_style={style!r} requires bowling_category='spin'")
        if arm != SPIN_STYLE_ARM[style]:
            raise fail(f"bowling_style={style!r} requires bowling_arm={SPIN_STYLE_ARM[style]!r}")
    if (category or style) and not arm:
        raise fail("bowling_arm is required when a bowling category or style is given")

    return SeedRow(
        player_id=raw.get("player_id") or None,
        name=name,
        full_name=raw.get("full_name") or None,
        batting_hand=hand,
        bowling_arm=arm,
        bowling_category=category,
        bowling_style=style,
    )


# --------------------------------------------------------------------------
# Database writes
# --------------------------------------------------------------------------
def ensure_schema(con: duckdb.DuckDBPyConnection) -> None:
    """Create the base tables if they do not exist yet."""
    con.execute((SQL_DIR / "schema.sql").read_text(encoding="utf-8"))


def create_views(con: duckdb.DuckDBPyConnection) -> None:
    """(Re)create the three views the application queries."""
    con.execute((SQL_DIR / "views.sql").read_text(encoding="utf-8"))


def _insert_rows(
    con: duckdb.DuckDBPyConnection,
    table: str,
    columns: Sequence[tuple[str, str]],
    rows: list[dict[str, Any]],
) -> None:
    """Bulk-insert dict rows by binding them as one LIST(STRUCT) parameter.

    Binding a single list parameter and unnesting it inside DuckDB is roughly
    ten times faster than ``executemany`` and needs no pandas dependency.
    ``table`` and ``columns`` are module constants, never user input.
    """
    if not rows:
        return
    struct_type = ", ".join(f"{name} {sql_type}" for name, sql_type in columns)
    column_list = ", ".join(name for name, _ in columns)
    projection = ", ".join(f"u.{name}" for name, _ in columns)
    # Every identifier below comes from the column constants in this module.
    sql = (
        f"INSERT INTO {table} ({column_list}) "  # noqa: S608
        f"SELECT {projection} FROM (SELECT unnest(CAST(? AS STRUCT({struct_type})[])) AS u)"
    )
    con.execute(sql, [rows])


def load_match(con: duckdb.DuckDBPyConnection, parsed: ParsedMatch, file_name: str) -> int:
    """Replace one match atomically and log the file. Returns deliveries written."""
    con.execute("BEGIN")
    try:
        for delete_sql in _DELETE_MATCH:
            con.execute(delete_sql, [parsed.match_id])
        _insert_rows(con, "matches", MATCH_COLUMNS, [parsed.match_row])
        _insert_rows(con, "innings", INNINGS_COLUMNS, parsed.innings_rows)
        _insert_rows(con, "deliveries", DELIVERY_COLUMNS, parsed.delivery_rows)

        sightings = [
            {"player_id": pid, "name": name, "seen": parsed.match_date}
            for pid, name in parsed.players.items()
        ]
        con.execute(_INSERT_PLAYERS, [sightings])
        con.execute(_UPSERT_PLAYER_NAMES, [sightings])
        con.execute(
            _UPSERT_INGEST_LOG,
            [
                file_name,
                parsed.match_id,
                datetime.now(UTC).replace(tzinfo=None),
                len(parsed.delivery_rows),
            ],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return len(parsed.delivery_rows)


def finalize_players(con: duckdb.DuckDBPyConnection) -> int:
    """Give every player one canonical, unique scorecard name.

    The views join on ``player_id`` and expose ``players.name``, so SQL written
    against names is exact only if names are unique. A player's canonical name
    is the spelling used in their most recent match. When several players share
    that spelling, each one gets a numeric suffix in order of first appearance
    ("V Rao (1)", "V Rao (2)"); none keeps the bare name, so a bare mention is
    always reported as ambiguous instead of silently picking one of them.

    Returns:
        The number of rows whose name changed.
    """
    sightings = con.execute(
        "SELECT player_id, name, first_seen, last_seen FROM player_names ORDER BY player_id, name"
    ).fetchall()
    latest: dict[str, tuple[date, str]] = {}
    debut: dict[str, date] = {}
    for pid, name, first_seen, last_seen in sightings:
        if pid not in latest or (last_seen, name) > latest[pid]:
            latest[pid] = (last_seen, name)
        debut[pid] = min(debut.get(pid, first_seen), first_seen)
    canonical = {pid: name for pid, (_, name) in latest.items()}

    by_name: dict[str, list[str]] = defaultdict(list)
    for pid, name in canonical.items():
        by_name[name].append(pid)
    for name, pids in by_name.items():
        if len(pids) > 1:
            # Ordering by (debut, id) makes the numbering fully deterministic.
            for position, pid in enumerate(sorted(pids, key=lambda p: (debut[p], p)), start=1):
                canonical[pid] = f"{name} ({position})"

    current = dict(con.execute("SELECT player_id, name FROM players").fetchall())
    changes = [(name, pid) for pid, name in canonical.items() if current.get(pid) != name]
    if changes:
        con.executemany("UPDATE players SET name = ? WHERE player_id = ?", changes)
    return len(changes)


def apply_player_attributes(
    con: duckdb.DuckDBPyConnection, seed_path: Path
) -> tuple[int, list[str]]:
    """Reset and re-apply the seed so the table always mirrors the file.

    Returns:
        ``(rows_in_seed, names_that_matched_no_player)``. An unmatched name
        usually means the seed spells it differently from Cricsheet.
    """
    rows = load_seed(seed_path)
    unmatched: list[str] = []
    con.execute("BEGIN")
    try:
        con.execute(
            "UPDATE players SET full_name = name, batting_hand = NULL, bowling_arm = NULL, "
            "bowling_category = NULL, bowling_style = NULL"
        )
        for row in rows:
            updated = con.execute(
                _APPLY_SEED_BY_ID if row.player_id else _APPLY_SEED_BY_NAME,
                [
                    row.full_name,
                    row.batting_hand,
                    row.bowling_arm,
                    row.bowling_category,
                    row.bowling_style,
                    row.player_id or row.name,
                ],
            ).fetchall()
            if not updated:
                unmatched.append(row.player_id or row.name)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return len(rows), unmatched


def build(
    raw_dir: Path,
    db_path: Path,
    seed_path: Path | None,
    *,
    force: bool = False,
    limit: int | None = None,
    log: Callable[[str], None] = print,
) -> BuildReport:
    """Load every match file in ``raw_dir`` into the database at ``db_path``."""
    report = BuildReport()
    files = sorted(raw_dir.glob("*.json"))
    if limit is not None:
        files = files[:limit]
    report.files_seen = len(files)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        ensure_schema(con)
        already = {row[0] for row in con.execute("SELECT file_name FROM ingest_log").fetchall()}
        for index, path in enumerate(files, start=1):
            if path.name in already and not force:
                report.already_loaded += 1
                continue
            try:
                parsed = parse_match(path)
                report.deliveries_loaded += load_match(con, parsed, path.name)
                report.loaded += 1
                report.warnings.extend(parsed.warnings)
            except SkipMatch as skip:
                report.skipped[str(skip)] += 1
            except (MatchFormatError, duckdb.Error) as exc:
                # One bad file must not abort the run; it is reported at the end.
                report.failed[path.name] = str(exc)
            if index % 200 == 0:
                log(f"  processed {index}/{len(files)} files")

        report.renamed_players = finalize_players(con)
        if seed_path is not None and seed_path.exists():
            report.seed_rows, report.seed_unmatched = apply_player_attributes(con, seed_path)
        create_views(con)
        con.execute("CHECKPOINT")
    finally:
        con.close()
    return report


def _print_report(report: BuildReport, db_path: Path, log: Callable[[str], None]) -> None:
    log(f"Database: {db_path}")
    log(f"  files seen          : {report.files_seen}")
    log(f"  loaded this run     : {report.loaded} ({report.deliveries_loaded} deliveries)")
    log(f"  already in database : {report.already_loaded}")
    for reason, count in sorted(report.skipped.items()):
        log(f"  skipped ({reason}) : {count}")
    log(f"  seed rows applied   : {report.seed_rows_matched} of {report.seed_rows}")
    if report.seed_unmatched:
        shown = ", ".join(report.seed_unmatched[:25])
        more = (
            ""
            if len(report.seed_unmatched) <= 25
            else f" (+{len(report.seed_unmatched) - 25} more)"
        )
        log(f"  seed names not found: {shown}{more}")
    if report.renamed_players:
        log(f"  player names set    : {report.renamed_players}")
    for warning in report.warnings[:20]:
        log(f"  WARNING {warning}")
    for name, error in sorted(report.failed.items()):
        log(f"  FAILED {name}: {error}")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point. Exit code 1 means at least one file failed to load."""
    settings = get_settings()
    raw_root = REPO_ROOT / "data" / "raw"
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--raw-dir", type=Path, default=raw_root / "ipl_json")
    parser.add_argument("--db", type=Path, default=settings.db_path)
    parser.add_argument("--seed", type=Path, default=settings.seed_dir / "player_attributes.csv")
    parser.add_argument("--force", action="store_true", help="reload files already in the log")
    parser.add_argument("--limit", type=int, default=None, help="load only the first N files")
    args = parser.parse_args(argv)

    if not args.raw_dir.is_dir():
        print(f"Raw directory not found: {args.raw_dir}\nRun: python -m scripts.download_cricsheet")
        return 2
    report = build(args.raw_dir, args.db, args.seed, force=args.force, limit=args.limit)
    _print_report(report, args.db, print)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
