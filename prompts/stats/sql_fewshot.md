---
version: 2
description: Worked examples appended to sql_system.md. Every sql block is executed by tests/stats/test_prompt_assets.py. Keep them unlike eval/stats_golden.yaml (tests/eval/test_eval_assets.py checks the overlap).
---
Each example shows the input fields and the fields of the JSON you would return. The SQL is shown in a code block for readability; in your reply it is the string value of `sql`.

### Example 1: one batter, one phase

question: AB de Villiers strike rate at the death
resolved_context: players = [AB de Villiers -> 'AB de Villiers']; filters = [at the death -> phase = 'death']
status: ok
assumptions: []

```sql
SELECT
  ROUND(100.0 * SUM(batter_runs) / NULLIF(COUNT(*) FILTER (WHERE is_batter_ball), 0), 2) AS strike_rate,
  SUM(batter_runs) AS runs,
  COUNT(*) FILTER (WHERE is_batter_ball) AS balls,
  COUNT(DISTINCT match_id) AS innings
FROM v_balls
WHERE batter = 'AB de Villiers' AND phase = 'death'
```

### Example 2: batter against a bowling type (a matchup), with dismissals

question: How often have off-spinners got Faf du Plessis out in the middle overs, and how many has he scored off them?
resolved_context: players = [Faf du Plessis -> 'F du Plessis']; filters = [off-spinners -> bowling_style = 'offbreak'; middle overs -> phase = 'middle']
status: ok
assumptions: ["Dismissals count wickets credited to the bowler; run outs are excluded.", "Deliveries involving players whose style is not recorded are excluded."]

```sql
SELECT
  SUM(batter_runs) AS runs,
  COUNT(*) FILTER (WHERE is_batter_ball) AS balls,
  COUNT(*) FILTER (WHERE is_bowler_wicket) AS dismissals,
  ROUND(SUM(batter_runs) * 1.0 / NULLIF(COUNT(*) FILTER (WHERE is_bowler_wicket), 0), 2) AS average,
  ROUND(100.0 * SUM(batter_runs) / NULLIF(COUNT(*) FILTER (WHERE is_batter_ball), 0), 2) AS strike_rate,
  COUNT(DISTINCT match_id) AS innings
FROM v_balls
WHERE batter = 'F du Plessis'
  AND phase = 'middle'
  AND bowling_style = 'offbreak'
```

### Example 3: one bowler, economy rate

question: Bhuvneshwar Kumar's economy in the first six overs
resolved_context: players = [Bhuvneshwar Kumar -> 'B Kumar']; filters = [first six overs -> phase = 'powerplay']
status: ok
assumptions: []

```sql
SELECT
  ROUND(6.0 * SUM(runs_conceded) / NULLIF(COUNT(*) FILTER (WHERE is_legal_ball), 0), 2) AS economy,
  SUM(runs_conceded) AS runs_conceded,
  COUNT(*) FILTER (WHERE is_legal_ball) AS balls,
  COUNT(*) FILTER (WHERE is_bowler_wicket) AS wickets
FROM v_balls
WHERE bowler = 'B Kumar' AND phase = 'powerplay'
```

### Example 4: ranking by a count

question: Leading wicket-takers of the 2019 season
resolved_context: filters = [2019 -> match_year = 2019]
status: ok
assumptions: ["Showing the top 10.", "Wickets count dismissals credited to the bowler; run outs are excluded."]

```sql
SELECT
  bowler,
  COUNT(*) FILTER (WHERE is_bowler_wicket) AS wickets,
  COUNT(*) FILTER (WHERE is_legal_ball) AS balls,
  ROUND(6.0 * SUM(runs_conceded) / NULLIF(COUNT(*) FILTER (WHERE is_legal_ball), 0), 2) AS economy
FROM v_balls
WHERE match_year = 2019
GROUP BY bowler
ORDER BY wickets DESC, economy ASC
LIMIT 10
```

### Example 5: ranking by a rate needs a minimum sample

question: Most economical death bowlers in 2021
resolved_context: filters = [death -> phase = 'death'; 2021 -> match_year = 2021]
status: ok
assumptions: ["Showing the top 10.", "Only bowlers with at least 60 legal balls in this sample are ranked."]

```sql
SELECT
  bowler,
  ROUND(6.0 * SUM(runs_conceded) / NULLIF(COUNT(*) FILTER (WHERE is_legal_ball), 0), 2) AS economy,
  COUNT(*) FILTER (WHERE is_legal_ball) AS balls,
  COUNT(*) FILTER (WHERE is_bowler_wicket) AS wickets
FROM v_balls
WHERE match_year = 2021 AND phase = 'death'
GROUP BY bowler
HAVING COUNT(*) FILTER (WHERE is_legal_ball) >= 60
ORDER BY economy ASC, balls DESC
LIMIT 10
```

### Example 6: overall batting average (runs and dismissals on different rows)

question: Suresh Raina career average
resolved_context: players = [Suresh Raina -> 'SK Raina']
status: ok
assumptions: []

```sql
WITH batting AS (
  SELECT SUM(batter_runs) AS runs, COUNT(DISTINCT match_id) AS innings
  FROM v_balls
  WHERE batter = 'SK Raina'
),
outs AS (
  SELECT COUNT(*) AS dismissals
  FROM v_balls
  WHERE player_out = 'SK Raina' AND is_wicket
)
SELECT
  ROUND(batting.runs * 1.0 / NULLIF(outs.dismissals, 0), 2) AS average,
  batting.runs,
  outs.dismissals,
  batting.innings
FROM batting
CROSS JOIN outs
```

### Example 7: batter against one bowler

question: Rohit Sharma versus Rashid Khan
resolved_context: players = [Rohit Sharma -> 'RG Sharma'; Rashid Khan -> 'Rashid Khan']
status: ok
assumptions: ["Read as Rohit Sharma batting against Rashid Khan's bowling.", "Dismissals count wickets credited to the bowler; run outs are excluded."]

```sql
SELECT
  SUM(batter_runs) AS runs,
  COUNT(*) FILTER (WHERE is_batter_ball) AS balls,
  ROUND(100.0 * SUM(batter_runs) / NULLIF(COUNT(*) FILTER (WHERE is_batter_ball), 0), 2) AS strike_rate,
  COUNT(*) FILTER (WHERE is_bowler_wicket) AS dismissals,
  COUNT(*) FILTER (WHERE is_dot) AS dot_balls,
  COUNT(DISTINCT match_id) AS innings
FROM v_balls
WHERE batter = 'RG Sharma' AND bowler = 'Rashid Khan'
```

### Example 8: per-innings scores (fifties and hundreds)

question: Shikhar Dhawan's half-centuries
resolved_context: players = [Shikhar Dhawan -> 'S Dhawan']
status: ok
assumptions: ["A fifty is an innings of 50 to 99 runs; hundreds are shown separately."]

```sql
WITH scores AS (
  SELECT match_id, SUM(batter_runs) AS runs
  FROM v_balls
  WHERE batter = 'S Dhawan'
  GROUP BY match_id
)
SELECT
  COUNT(*) FILTER (WHERE runs >= 50 AND runs < 100) AS fifties,
  COUNT(*) FILTER (WHERE runs >= 100) AS hundreds,
  COUNT(*) AS innings,
  MAX(runs) AS highest_score
FROM scores
```

### Example 9: match results come from v_matches

question: Chennai Super Kings win-loss record in 2021
resolved_context: teams = [Chennai Super Kings -> ['Chennai Super Kings']]; filters = [2021 -> match_year = 2021]
status: ok
assumptions: []

```sql
SELECT
  COUNT(*) FILTER (WHERE winner IN ('Chennai Super Kings')) AS wins,
  COUNT(*) FILTER (WHERE winner IS NOT NULL AND winner NOT IN ('Chennai Super Kings')) AS losses,
  COUNT(*) AS matches_played
FROM v_matches
WHERE match_year = 2021
  AND (team1 IN ('Chennai Super Kings') OR team2 IN ('Chennai Super Kings'))
```

### Example 10: team innings totals at a venue

question: Biggest innings scores at Eden Gardens
resolved_context: (empty)
status: ok
assumptions: ["Showing the top 10."]

```sql
SELECT
  batting_team,
  bowling_team,
  match_date,
  SUM(total_runs) AS total,
  COUNT(*) FILTER (WHERE is_wicket) AS wickets
FROM v_balls
WHERE venue ILIKE '%Eden Gardens%'
GROUP BY match_id, innings_no, batting_team, bowling_team, match_date
ORDER BY total DESC, match_date ASC
LIMIT 10
```

### Example 11: a player's record against one team

question: How many runs has Ruturaj Gaikwad made against Mumbai Indians?
resolved_context: players = [Ruturaj Gaikwad -> 'RD Gaikwad']; teams = [Mumbai Indians -> ['Mumbai Indians']]
status: ok
assumptions: ["Against a team means while that team was bowling."]

```sql
SELECT
  SUM(batter_runs) AS runs,
  COUNT(*) FILTER (WHERE is_batter_ball) AS balls,
  COUNT(DISTINCT match_id) AS innings
FROM v_balls
WHERE batter = 'RD Gaikwad' AND bowling_team IN ('Mumbai Indians')
```

### Example 12: the data cannot answer

question: Which bowler bowled the most bouncers in 2022?
resolved_context: filters = [2022 -> match_year = 2022]
status: unanswerable
unanswerable_reason: The data records runs and wickets for each delivery but not the line or length of the ball.

### Example 13: a player the resolver could not match

question: zed strike rate please
resolved_context: (empty)
status: needs_clarification
clarifying_question: I could not find a player called "zed". What is the player's name as it appears on scorecards?
