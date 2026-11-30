-- Base tables for the cricket database.
--
-- These tables are written only by scripts/build_db.py. The web app opens the
-- file read-only and the language model never sees these tables at all: it is
-- shown the three views in views.sql instead.
--
-- Every statement is idempotent so the builder can run against an existing file.

CREATE TABLE IF NOT EXISTS matches (
    match_id            VARCHAR PRIMARY KEY,   -- Cricsheet file stem
    competition         VARCHAR NOT NULL,      -- info.event.name
    season              VARCHAR NOT NULL,      -- Cricsheet label, e.g. '2023' or '2007/08'
    match_year          INTEGER NOT NULL,      -- calendar year of match_date (derived)
    match_date          DATE    NOT NULL,      -- first day of the match
    venue               VARCHAR,
    city                VARCHAR,
    team1               VARCHAR NOT NULL,
    team2               VARCHAR NOT NULL,
    toss_winner         VARCHAR,
    toss_decision       VARCHAR,               -- 'bat' | 'field'
    winner              VARCHAR,               -- NULL for a no-result; super-over winner for a tie
    result              VARCHAR NOT NULL,      -- 'win' | 'tie' | 'no result'
    win_by_runs         INTEGER,
    win_by_wickets      INTEGER,
    method              VARCHAR,               -- e.g. 'D/L' when a target was revised
    player_of_match     VARCHAR,               -- raw scorecard text
    player_of_match_id  VARCHAR,               -- first award winner, for canonical naming
    gender              VARCHAR NOT NULL,
    match_type          VARCHAR NOT NULL,
    is_super_over_match BOOLEAN NOT NULL
);

-- Innings-level facts that Cricsheet records outside the ball-by-ball stream.
-- Not exposed to the model; used by scripts/qa_db.py to cross-check our totals
-- against Cricsheet's own numbers (the chase target).
CREATE TABLE IF NOT EXISTS innings (
    match_id          VARCHAR NOT NULL,
    innings_no        INTEGER NOT NULL,        -- 1-based position in the file
    batting_team      VARCHAR NOT NULL,
    bowling_team      VARCHAR NOT NULL,
    is_super_over     BOOLEAN NOT NULL,
    target_runs       INTEGER,
    target_overs      DOUBLE,
    penalty_runs_pre  INTEGER NOT NULL,
    penalty_runs_post INTEGER NOT NULL,
    miscounted_overs  INTEGER NOT NULL,        -- overs the umpires miscounted
    PRIMARY KEY (match_id, innings_no)
);

CREATE TABLE IF NOT EXISTS deliveries (
    match_id         VARCHAR NOT NULL,
    innings_no       INTEGER NOT NULL,
    is_super_over    BOOLEAN NOT NULL,
    batting_team     VARCHAR NOT NULL,
    bowling_team     VARCHAR NOT NULL,
    over_no          INTEGER NOT NULL,         -- 1-based (Cricsheet is 0-based)
    ball_in_over     INTEGER NOT NULL,         -- 1-based, counts every delivery incl. wides
    batter_id        VARCHAR NOT NULL,
    bowler_id        VARCHAR NOT NULL,
    non_striker_id   VARCHAR NOT NULL,
    batter_runs      INTEGER NOT NULL,
    extras_wides     INTEGER NOT NULL,
    extras_noballs   INTEGER NOT NULL,
    extras_byes      INTEGER NOT NULL,
    extras_legbyes   INTEGER NOT NULL,
    extras_penalty   INTEGER NOT NULL,
    total_runs       INTEGER NOT NULL,
    is_legal_ball    BOOLEAN NOT NULL,         -- false for wides and no-balls
    is_batter_ball   BOOLEAN NOT NULL,         -- false for wides only
    runs_conceded    INTEGER NOT NULL,         -- batter_runs + wides + noballs
    is_dot           BOOLEAN NOT NULL,         -- legal ball, no runs of any kind
    is_four          BOOLEAN NOT NULL,
    is_six           BOOLEAN NOT NULL,
    is_wicket        BOOLEAN NOT NULL,         -- a dismissal (retired hurt is not one)
    wicket_kind      VARCHAR,
    player_out_id    VARCHAR,
    is_bowler_wicket BOOLEAN NOT NULL,         -- dismissal credited to the bowler
    phase            VARCHAR,                  -- 'powerplay' | 'middle' | 'death'; NULL in super overs
    PRIMARY KEY (match_id, innings_no, over_no, ball_in_over)
);

CREATE TABLE IF NOT EXISTS players (
    player_id        VARCHAR PRIMARY KEY,      -- Cricsheet register id
    name             VARCHAR NOT NULL,         -- unique scorecard name, e.g. 'RG Sharma'
    full_name        VARCHAR NOT NULL,         -- from the seed file; falls back to name
    batting_hand     VARCHAR,                  -- 'left' | 'right'
    bowling_arm      VARCHAR,                  -- 'left' | 'right'
    bowling_category VARCHAR,                  -- 'pace' | 'spin'
    bowling_style    VARCHAR                   -- controlled vocabulary, see docs/DECISIONS.md
);

-- Every scorecard spelling seen for a player, with the dates it was seen.
-- Lets the builder pick one canonical name per player no matter what order
-- the files are loaded in.
CREATE TABLE IF NOT EXISTS player_names (
    player_id  VARCHAR NOT NULL,
    name       VARCHAR NOT NULL,
    first_seen DATE    NOT NULL,
    last_seen  DATE    NOT NULL,
    PRIMARY KEY (player_id, name)
);

CREATE TABLE IF NOT EXISTS ingest_log (
    file_name VARCHAR PRIMARY KEY,
    match_id  VARCHAR   NOT NULL,
    loaded_at TIMESTAMP NOT NULL,
    row_count INTEGER   NOT NULL
);
