-- The three views the language model is allowed to query.
--
-- They are deliberately flat: every join the model would otherwise have to get
-- right is already done here, and every derived column was computed at load
-- time. The SQL guard allowlists exactly these three names and nothing else.
--
-- If you add or rename a column, update prompts/stats/schema.yaml to match;
-- tests/stats/test_schema_docs.py fails when the two drift apart.

CREATE OR REPLACE VIEW v_matches AS
SELECT
    m.match_id,
    m.competition,
    m.season,
    m.match_year,
    m.match_date,
    m.venue,
    m.city,
    m.team1,
    m.team2,
    m.toss_winner,
    m.toss_decision,
    m.winner,
    m.result,
    m.win_by_runs,
    m.win_by_wickets,
    m.method,
    pom.name AS player_of_match,   -- canonical name, consistent with v_balls
    m.is_super_over_match
FROM matches AS m
LEFT JOIN players AS pom ON pom.player_id = m.player_of_match_id;

CREATE OR REPLACE VIEW v_players AS
SELECT
    player_id,
    name,
    full_name,
    batting_hand,
    bowling_arm,
    bowling_category,
    bowling_style
FROM players;

-- One row per delivery. Super-over deliveries are excluded on purpose, so that
-- career numbers match the conventional scorecard definition.
CREATE OR REPLACE VIEW v_balls AS
SELECT
    d.match_id,
    m.competition,
    m.season,
    m.match_year,
    m.match_date,
    m.venue,
    m.city,
    d.innings_no,
    d.batting_team,
    d.bowling_team,
    d.over_no,
    d.ball_in_over,
    d.phase,
    bat.name          AS batter,
    bat.batting_hand,
    bwl.name          AS bowler,
    bwl.bowling_arm,
    bwl.bowling_category,
    bwl.bowling_style,
    ns.name           AS non_striker,
    d.batter_runs,
    d.extras_wides,
    d.extras_noballs,
    d.extras_byes,
    d.extras_legbyes,
    d.extras_penalty,
    d.total_runs,
    d.runs_conceded,
    d.is_legal_ball,
    d.is_batter_ball,
    d.is_dot,
    d.is_four,
    d.is_six,
    d.is_wicket,
    d.is_bowler_wicket,
    d.wicket_kind,
    po.name           AS player_out
FROM deliveries AS d
JOIN matches AS m ON m.match_id = d.match_id
JOIN players AS bat ON bat.player_id = d.batter_id
JOIN players AS bwl ON bwl.player_id = d.bowler_id
JOIN players AS ns ON ns.player_id = d.non_striker_id
LEFT JOIN players AS po ON po.player_id = d.player_out_id
WHERE NOT d.is_super_over;
