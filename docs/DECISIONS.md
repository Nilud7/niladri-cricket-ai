# Decisions

Each entry: the decision, why, and what it costs. Newest considerations last
within each section.

## Scope

1. **Men's T20 (IPL) only.** `build_db.py` skips other formats and women's
   matches with a counted reason. Mixing formats would make "strike rate"
   ambiguous. Cost: no ODI or WPL questions yet; adding them is a filter
   change plus a `format` column in the views.
2. **No user accounts.** The brief lists accounts as a non-goal. The app holds
   no personal data; the only writes are a cache and clip review decisions.
   `SECURITY.md` explains what a secure login would need.
3. **Nothing is posted anywhere.** Export is a file download; there is no
   social-platform integration.

## Cricket edge cases (how the loader counts)

4. **Overs are 1-based** in our tables (Cricsheet is 0-based), because people
   say "the 18th over". `ball_in_over` counts every delivery, wides included.
5. **Wides** are not balls faced and not legal balls. **No-balls** are balls
   faced but not legal balls; runs off the bat on a no-ball count for the
   batter (a six off a no-ball is a six).
6. **Byes and leg-byes** are not charged to the bowler
   (`runs_conceded = batter_runs + wides + noballs`) and are not dots.
7. **Penalty runs** count in the team total, not against the bowler or for a
   batter. Penalty runs awarded outside a delivery do not exist in
   Cricsheet's ball list; the QA tolerance absorbs the rare scorecard that
   relies on them.
8. **Retired hurt / retired not out** are recorded as `wicket_kind` but are
   **not** wickets (`is_wicket = false`). "Retired out" is a wicket, not
   credited to the bowler.
9. **Bowler wickets** are bowled, caught, caught and bowled, lbw, stumped,
   hit wicket. Run outs, obstructing the field, etc. are wickets but not the
   bowler's. Batting averages in the few-shot examples divide by bowler
   wickets in matchup questions and say so as an assumption.
10. **Boundaries**: a four is `batter_runs = 4` unless Cricsheet marks it
    `non_boundary` (all-run four). Same for six.
11. **Super overs** are loaded (flagged `is_super_over`) but excluded from
    `v_balls`, so no career statistic includes them. `v_matches` reports the
    tie result and the super-over winner.
12. **Abandoned and no-result matches** are loaded if they have deliveries;
    their balls count in career statistics (as in official records), and
    `v_matches.result` says `no result`. Matches with no deliveries add only a
    match row.
13. **Rain-reduced matches** keep Cricsheet's revised target; `method` holds
    "D/L" etc. QA compares totals with the target Cricsheet publishes.
14. **Phases**: powerplay overs 1–6, middle 7–15, death 16–20, fixed by over
    number even in shortened matches. Simple, and what fans mean.

## Names

15. **Unique scorecard names.** A player's canonical name is the spelling in
    their latest match. When two different players share it, **both** get a
    suffix by debut order ("V Rao (1)", "V Rao (2)") and neither keeps the
    bare name, so a bare mention is always asked about rather than guessed.
16. **Fuzzy matching only suggests.** A misspelling never resolves on its own.
    Exception: when a unique first name already identifies a player and the
    near-miss surname points at the same player ("Rohan Mehtaa"), the app
    proceeds and shows "Read 'Mehtaa' as a misspelling of RD Mehta".
17. **Initials matching** ("R Sharma" → "RG Sharma") resolves only when unique,
    and is always disclosed as an assumption.

## Player styles

18. **Hand-made seed file** (`data/seed/player_attributes.csv`, ~160 IPL
    players). Cricsheet has no batting hand or bowling style. Uncertain pace
    sub-types were left blank rather than guessed. Cost: deliveries by
    unseeded players drop out of matchup questions; the app adds a caveat and
    `qa_db` reports coverage. **Spot-check this file** before relying on it.
19. **Controlled vocabulary** for styles (`offbreak`, `legbreak`,
    `left-arm-orthodox`, `left-arm-wrist-spin`, `fast`, `medium-fast`,
    `medium`), validated at build time including arm/style consistency.

## Stats pipeline

20. **Resolve before the model.** Names, phrases and years are matched by
    deterministic code, so the model receives exact scorecard names and SQL
    fragments. Fewer hallucinated names, and clarifications cost no calls.
21. **Three-call budget**: SQL, at most one repair, a summary. One repair per
    failure type; no repair for timeouts (a rewrite is unlikely to be faster).
22. **Single-row answers are templated**, not model-written: the most common
    answer type needs one call and cannot misquote a number.
23. **Summaries are grounding-checked**: numbers that are not in the table
    produce a visible "Trust the table" caveat rather than a silent error.
24. **Cache key** includes the data version and the prompt versions, so a
    rebuilt database or an edited prompt never serves stale answers.
25. **Value catalog** (teams, venues, seasons) is generated into a prompt file.
    If missing or stale, the app renders it from the database and warns, so a
    forgotten step degrades instead of breaking.

## Clip drafter

26. **Limits from settings** (65/180/280), injected into prompts and the UI;
    the browser never hardcodes them.
27. **Counting rule**: Unicode NFC, invisible characters removed, whitespace
    runs collapsed, then code points counted. The same tables live in Python
    and JS and a test runs both on 96 edge cases. Platforms that count
    differently (X counts some characters as two) would need a per-platform
    counter; noted, not built.
28. **Hard rules vs warnings**: limits, line breaks in headlines, Devanagari,
    more than two hashtags and foreign links are hard failures. Grounding and
    hype are warnings, because an editor may legitimately add context.
29. **Repairs are batched**: all failing items in one call, at most two
    rounds. Keeps a draft within a handful of calls on a free tier.
30. **Hindi**: translate to an English gloss first, then draft from the gloss.
    The gloss is shown to the editor; unmatched Hindi names flag low confidence.
31. **Server re-validates approvals**; the browser counter is a convenience.
    Review decisions are append-only so acceptance rates can be measured.
32. **One cross-feature call**: clips may use `stats.service.verified_stat`,
    which runs fixed SQL with a bound parameter and no model.

## Providers

33. **Gemini free tier primary, Ollama fallback, Anthropic as a disabled
    stub.** Free to run. Gemini free-tier content may be used by Google to
    improve products, so the README warns against confidential input.
34. **`GEMINI_MODEL` is required, not defaulted in code**, because model names
    are renamed and retired often; `check_llm --list` shows valid ones.
35. **Thinking tokens**: Gemini counts them against the output cap, so the
    app never requests fewer than `GEMINI_MIN_OUTPUT_TOKENS` (4096).

## Engineering

36. **Test database built per test session** from three synthetic matches,
    instead of a committed binary file. The brief said "fixture DB checked
    in"; a generated one cannot drift from the loader, and binary files diff
    badly. `make fixture-db` builds the same file for the demo.
37. **Real Cricsheet files are never committed** (licence-friendly and small
    repo); the README gives the one-command-per-step rebuild.
38. **Single gunicorn worker** because the rate limiter is in-memory.
39. **Request IDs are server-generated**; a client-supplied `X-Request-ID` is
    ignored so it cannot be used to forge or inject log lines.
40. **Unknown request fields are refused without echoing their names**, so an
    error message never reflects attacker-controlled text.

## Lessons from testing on real data (November 2026)

41. **Model: `gemini-3.5-flash-lite`.** `gemini-3.1-flash-lite` returned
    frequent 503 (overloaded) errors on the free tier in the evening, India
    time; one question took 76 seconds through retries. The newer Flash-Lite
    answered first time, in 2–5 seconds.
42. **Prompt leak found and removed.** About 10 of the 37 evaluation
    questions also appeared, nearly word for word, among the prompt's worked
    examples, so early scores (89–97%) overstated performance on unseen
    questions. The examples were rewritten with different players, seasons and
    phrasings, and `tests/eval/test_eval_assets.py` now fails if any example
    shares half its words with a test question. Scores before the fix are not
    reported.
43. **The 37 questions are a development set.** Four prompt rules were added
    after failures on them (44–47). They are general conventions, but because
    they were found on this set, a held-out set written blind is needed for an
    unbiased number.
44. **Matchup dismissals.** "Against pace", "against spin" or "against a
    bowler" counts only wickets credited to the bowler (`is_bowler_wicket`),
    never `player_out`, which would include run-outs at the non-striker's end.
45. **Group questions get one combined row.** "Left-handers against Ashwin"
    returns one total unless the question asks for a breakdown ("which",
    "each", "top").
46. **"For" vs "against" a team.** "For" uses the player's own side, "against"
    the other side; the two are never combined with `OR`. A player who never
    played for a team correctly gets "no data".
47. **Wides and no-balls are counted as deliveries** unless the question asks
    for runs. The column description and the answer key were inconsistent
    before; Gemini's reading varied from run to run as a result.
48. **Ties at the cut-off of a top-N list.** When the 5th and 6th players are
    level, either is correct. The evaluation accepts any tie-break there while
    still requiring every player above the tie to match.
49. **Provider outages are not scored.** A 503 says nothing about the model's
    accuracy, so such cases show as SKIP, are not cached, and are retried on
    the next run.
50. **The evaluation cache keys on prompt versions**, so editing a prompt
    always produces fresh answers instead of reusing old ones.
51. **Clip rubric shows its inputs.** The scoring sheet includes the clip
    text, Gemini's English gloss for Hindi clips and the automatic warnings, so
    a reviewer compares output with input in one place.
52. **Accuracy vs tone in the rubric.** Factual accuracy drops only for wrong
    or invented facts; flat wording or a missing emphasis is tone or
    usefulness. Keeping them apart stops a style issue being reported as the
    tool getting facts wrong.

## Deployment

53. **Render's free plan, not Hugging Face.** Hugging Face Spaces now require
    a paid plan for Docker apps. Render's free web service needs no card; it
    sleeps after 15 minutes idle (about a minute to wake) and has 512 MB RAM
    and 0.1 CPU.
54. **The image builds its own database.** The Docker build downloads
    Cricsheet, loads it, runs the data-quality checks (a failure stops the
    build) and writes the value catalog. No data files live in git, and every
    deploy uses fresh data.
55. **Resource caps are settings.** DuckDB memory and threads come from
    `DB_MEMORY_LIMIT_MB` and `DB_THREADS` (150 and 1 on Render), leaving room
    for Python in 512 MB.
56. **The free plan is written down.** `render.yaml` sets `plan: free`
    explicitly, because Render otherwise creates a paid instance, and a test
    fails if it changes or if a key is ever written into the file.

## Names (addendum)

57. **Ambiguous surnames always ask, even for famous players.** "Kohli"
    matches V Kohli and T Kohli; "Pandya" matches two bowling brothers. Picking
    the most-capped player would usually be right and occasionally badly
    wrong, so the app asks. The buttons list the most-played players first, at
    most six, and say how many more share the name.

## Deployment (addendum)

58. **Render region moved from Singapore to Oregon** because Gemini rejected
    requests from Render's Singapore IPs with "User location is not
    supported". Costs ~200-300 ms extra per model call from India;
    acceptable.

## v1.1 fixes (addendum)

59. **Stats answers do not restate the row count.** The answer prompt asked
    the model to "say how many rows the table has" and, when truncated, that
    "only the first N rows are shown". On a top-10 question that read as if
    data were missing. Both rules are gone (`stats/answer_system` version 2,
    which also changes the answer cache key and the eval cache key), the
    `truncated` flag is no longer sent to the model, and the code strips any
    such sentence the model writes anyway. A truncation caveat is now added by
    the code, and only when the app's own `max_rows` cap cut rows off; a
    `LIMIT` the query asked for is the answer, not a truncation. The table
    heading keeps its "(N rows)" note.
60. **The Stats page says which seasons it covers.** The line under the intro
    reads the first and last `match_year` from the database (the cached
    reference built once per database version), because the database is
    rebuilt from Cricsheet on every deploy. No year is written in code.
61. **Clip grounding ignores three kinds of false alarm.** Any name or alias
    of a team the clip mentions counts as grounded (from
    `data/seed/team_aliases.csv`, via `app/core/teams.py`); hashtags are not
    checked for names; and a capitalised word that opens a sentence is
    excused when it is an ordinary word (the common-word list, a short list
    of copy openers such as "Check" and "Relive", or a word the input uses in
    lower case). A player's name that is not in the clip is still flagged,
    including at the start of a sentence. The cost: a name written only
    inside a hashtag is no longer checked.
