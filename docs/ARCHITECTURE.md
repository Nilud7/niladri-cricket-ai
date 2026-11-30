# Architecture

## Layers

```
 browser (vanilla JS, no build step)
   │  JSON over HTTP, CSP: self only
   ▼
 app/features/<feature>/routes.py      thin: parse request, call service, return JSON
   ▼
 app/features/<feature>/service.py     the pipeline for that feature
   ▼
 app/core/                             shared, feature-agnostic building blocks
   ├─ llm/          provider adapters, retries, fallback, structured output
   ├─ validators/   sql_guard, text_limits, json_schema, grounding
   ├─ db.py         read-only DuckDB (cricket data)
   ├─ state.py      SQLite (cache, clip reviews) – the only writable store
   ├─ prompts.py    versioned prompt files from prompts/
   ├─ names.py      player name index
   └─ errors, logging, security, http
```

Rules, enforced by `tests/app/test_architecture.py`:

* Only `app/core/llm/` imports model SDKs or HTTP clients.
* Only `app/core/db.py` imports DuckDB inside `app/`.
* `app/core` never imports `app/features`.
* Features do not import each other, except `clips` → `stats.service.verified_stat`.
* No prompt prose in Python; prompts live in `prompts/` with a version number.

## Stats request, step by step

```
POST /api/stats/ask {"question"}
 1. clean_text: ≤500 chars, no control characters                (no LLM)
 2. entities.resolve: players, teams, venues, years, overs,
    phrases like "left-arm spin" → SQL conditions                 (no LLM)
    ├─ ambiguous / unknown name → needs_clarification, candidates  STOP, 0 calls
 3. cache lookup (question + data version + prompt versions)       hit → STOP, 0 calls
 4. LLM call 1: question + resolved context → {status, sql, ...}
    ├─ needs_clarification / unanswerable → STOP
 5. sql_guard → db.run_query (read-only, timeout, row cap)
    ├─ guard rejection → LLM repair (once)                         call 2
    ├─ database error  → LLM repair (once)                         call 2 or 3
    └─ timeout         → error (no repair)
 6. 0 rows → no_data;  1 row → template answer (no LLM)
    many rows → LLM summary (call ≤3), then number grounding check;
    budget spent or provider down → plain table sentence, still 200
 7. cache store, JSON response with SQL, rows, assumptions, caveats, llm metadata
```

The budget object makes "at most three calls" a property of the code, and
the strict fake provider in the tests turns any extra call into a failure.

## Clip request, step by step

```
POST /api/clips/draft
 1. strict request model (extra fields refused)
 2. language: Devanagari ratio ≥ 0.3 → Hindi
    Hindi → LLM: English gloss + named entities                    call 1
 3. names → canonical spellings through the player index (no LLM)
 4. optional verified_stat(player, event): fixed SQL, bound param (no LLM)
 5. LLM: draft 3 headlines, 3 descriptions, 3 captions (JSON)     call 1 or 2
 6. check_item on all nine; failing items batched into one repair call,
    at most two rounds; still failing → shown as needing an edit
 7. save clip + items; return items with length, limit, problems, warnings
POST /api/clips/review → server re-validates every approval, appends decisions
GET  /api/clips/export → approved items only, JSON or CSV (formula-safe)
```

## Data model

`scripts/sql/schema.sql` holds `matches`, `innings`, `deliveries` (one row
per ball, with derived columns such as `is_legal_ball`, `runs_conceded`,
`is_bowler_wicket`, `phase`), `players`, `player_names` and `ingest_log`.
The model may only read three views:

| View | Grain | Notes |
|---|---|---|
| `v_balls` | one delivery | joins match, batter, bowler and their styles; super overs excluded |
| `v_matches` | one match | result, margin, toss, player of the match |
| `v_players` | one player | unique scorecard name, full name, styles |

Columns are documented once, in `prompts/stats/schema.yaml`, which feeds both
the SQL prompt and the help panel, and is compared with the live views by a test.

## Model provider layer

```
generate(system, user, json_schema=Model)
  for provider in [primary, *fallbacks]:
     attempt with retries: 429/5xx/timeouts → backoff 1s,2s,4s… (+ jitter, cap 8s),
                           honour Retry-After ≤ 10 s
     non-retryable (bad key, unknown model) → next provider immediately
     reply not valid JSON for the schema → one re-ask, then LLMBadOutput
  all failed → raise the primary's error type with every provider's reason
```

Adding a provider means one class with `complete(request) -> ProviderReply`
and one line in `PROVIDER_FACTORIES`.

## State and caching

* `data/cricket.duckdb`: rebuilt by scripts only, opened read-only by the app.
* `data/app_state.sqlite`: stats cache (500 entries, newest kept), clips
  (last 2,000), clip items, append-only review decisions.
* `prompts/_generated/value_catalog.md`: generated; if missing or stale the
  app renders it from the database and logs a warning.

## Deployment

One container (`Dockerfile`): gunicorn, one worker, four threads (the rate
limiter keeps counts in memory, so one process keeps the limit exact), non-root
user, database read-only, state in `/srv/state`. By default the image builds
its own database during `docker build` (download, load, quality checks,
catalog), and the app listens on `$PORT` when the host provides one.

The public demo runs on Render's free plan from `render.yaml`: 512 MB RAM,
0.1 CPU, `DB_MEMORY_LIMIT_MB=150`, `DB_THREADS=1`, `TRUSTED_PROXY_HOPS=1`,
`RATE_LIMIT=10/minute`, key supplied through the dashboard. See
[DEPLOYMENT.md](DEPLOYMENT.md). Scaling past one process would need a shared
rate-limit store such as Redis.
