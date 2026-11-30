# Concepts

Short notes on the techniques this project uses, each with where to find it
in the code. Written for someone who knows Python and SQL.

## Read-only database connection
Opening DuckDB with `read_only=True` means the database engine itself refuses
`INSERT`, `UPDATE`, `DROP` and friends, whatever SQL arrives. On top of that,
`enable_external_access=false` blocks reading files or URLs from SQL
(`read_csv('/etc/passwd')`), extension auto-loading is off, and
`lock_configuration=true` stops a query from switching those settings back.
This is **defence in depth**: if the SQL guard ever had a bug, the connection
would still refuse. → `app/core/db.py`, tests in `tests/core/test_db.py`.

## AST-based SQL validation
A regex like "reject if it contains DROP" is easy to fool (comments, odd
spacing, `DROP` inside a string). Instead, `sqlglot` parses the query into an
**abstract syntax tree**, the same tree a database builds, and the guard walks
every node: exactly one statement, a `SELECT` at the root, only the three
allowed views, no forbidden node types or functions. The SQL that finally
runs is **regenerated from the checked tree**, so nothing the guard did not
see (such as a comment) survives. → `app/core/validators/sql_guard.py`.

## Query timeout by interruption
DuckDB has no per-query timeout setting, so a timer thread calls
`cursor.interrupt()` after N seconds. A cheap-looking query (a cross join of
four views) can still take minutes; the guard cannot predict cost, the timer
can bound it. → `Database._execute`.

## Adapter pattern
Each model provider (Gemini, Ollama, fake, Anthropic stub) is a small class
with the same method, `complete(request) -> reply`. Everything else (retries,
fallback, JSON parsing) is written once in `LLMClient`. Swapping providers is
configuration, not code. → `app/core/llm/`.

## Retry with exponential backoff and jitter
When a provider says "too many requests" (HTTP 429) or fails temporarily
(5xx), waiting and retrying usually works. Waits double each time
(1 s, 2 s, 4 s, capped at 8 s) so a struggling service is not hammered, and a
random extra delay (**jitter**) stops many clients retrying in lockstep. A
`Retry-After` hint from the server wins when it is short. Errors that will not
go away (bad key, unknown model) skip straight to the fallback.

## Structured output
Instead of parsing prose, the app sends a JSON Schema (generated from a
pydantic model) and asks the provider to answer in that shape. The reply is
then validated by the same pydantic model. If it is still malformed, the app
asks once more, then fails cleanly. → `app/core/validators/json_schema.py`.

## Few-shot prompting and prompt versioning
The SQL prompt includes worked examples (question → SQL), which teaches
conventions such as "strike rate uses `is_batter_ball`". Prompts are files
with a `version:` number; every log line records which versions answered, and
the cache key includes them. A test executes every example's SQL so prompts
cannot rot silently. → `prompts/`, `app/core/prompts.py`.

## Entity resolution before generation
Deterministic code matches names, teams and phrases first ("left-arm spin" →
`bowling_arm = 'left' AND bowling_category = 'spin'`) and hands the model exact
values. Language models are good at structure and bad at spelling rare names
exactly; this division of labour plays to both. → `app/features/stats/entities.py`.

## Grounding check
After the model writes text, the app extracts every number, capitalised name
and quote, and checks each one appears in the source material. It cannot
prove the text is true, but it catches the most damaging error: an invented
figure. → `app/core/validators/grounding.py`.

## Repair loop with precise feedback
When output breaks a rule, the model gets the exact rule and numbers
("68 characters, max 65, shorten by at least 3"), not "try again". Bounded
to a fixed number of rounds so cost is predictable.

## Idempotent data build
Running the loader twice must not double-count. Each match is replaced inside
a transaction (delete its rows, insert them again) and recorded in
`ingest_log`; already-loaded files are skipped. → `scripts/build_db.py`.

## Independent data QA
The loader computes totals from individual balls. `qa_db.py` compares those
totals with numbers Cricsheet publishes separately (chase targets, winning
margins) and that the loader never uses. Two independent paths agreeing is
much stronger evidence than the loader checking itself.

## Content Security Policy (CSP)
An HTTP header telling the browser to run scripts only from our own origin,
never inline. Combined with inserting all dynamic text via `textContent`
(never `innerHTML`), model output cannot become executable markup.
→ `app/core/security.py`, `app/static/common.js`.

## CSRF defence without tokens
A malicious site can make your browser submit an HTML form to our server,
but a form can only send form encodings. Every write endpoint requires
`Content-Type: application/json`, which cross-site forms cannot send and
cross-site scripts cannot send without a CORS permission we never grant.

## CSV formula injection
A spreadsheet treats a cell starting with `=`, `+`, `-` or `@` as a formula.
Exported text that starts with one gets a leading apostrophe so it stays text.

## Rate limiting
Each client IP may make N API calls per window (`RATE_LIMIT=20/minute`).
Protects the free model quota from one heavy user. Behind a proxy,
`TRUSTED_PROXY_HOPS` tells the app which forwarded address is the real client.

## Fakes in tests
`FakeProvider` replaces the model in tests. In strict mode it fails on any
call that was not scripted, so tests assert both *what* the code does and
*how many* model calls it made, with no network and no cost.
