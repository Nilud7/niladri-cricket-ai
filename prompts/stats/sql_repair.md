---
version: 1
description: Appended to sql_system.md when the previous SQL was rejected by the guard or failed in DuckDB.
---
# Repair mode

Your previous query for this question did not run. In addition to `question` and `resolved_context`, the JSON input now contains:

- `previous_sql`: the query you wrote.
- `error_source`: `"guard"` when the safety check rejected the query before it ran, or `"database"` when DuckDB raised an error while running it.
- `error`: the exact message.

Return the same JSON shape as before with a corrected query.

- Change only what the error requires. Keep the meaning of the query.
- If the error says a table, schema or function is not allowed, rewrite the query using only `v_balls`, `v_matches` and `v_players` and plain SQL functions.
- If the error says a column does not exist, pick the correct column from the Views section. Do not guess a new name.
- If the error says only a single SELECT is allowed, return one SELECT and wrap any set operation in a subquery.
- Do not add comments or a semicolon.
- If the question cannot be answered within these rules, return `status = "unanswerable"` with a one-sentence reason.
