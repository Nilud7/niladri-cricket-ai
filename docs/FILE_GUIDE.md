# File guide: what every file does

Each file gets two lines:

* **Simply:** what it does, explained the way you would explain it to a
  nine-year-old.
* **Technically:** the same thing in engineering terms.

## The big picture first

Imagine a **cricket library**. The library has one giant **scorebook**
(the database) with every ball of every IPL match written in it. There is a
**helper robot** (the language model) that is good with words but not
trusted with numbers. And there is a **librarian** (our Python code) who:

1. listens to your question,
2. asks the robot to write a *request slip* (an SQL query) for the scorebook,
3. checks the slip very carefully so nobody can tear pages out or sneak into
   other rooms (the SQL guard),
4. looks up the answer in the scorebook *herself*,
5. and only lets the robot help with the wording, then double-checks that the
   robot copied the numbers correctly.

The clip tool is the same librarian helping a news writer: the robot suggests
headlines, the librarian measures every one with a ruler (character limits),
and a human decides what gets used.

## Folder map

```
cricket-ai/
├─ app/          the website and all the thinking (Python, HTML, CSS, JS)
│  ├─ core/      shared tools every part of the app uses
│  └─ features/  the three parts people see: home, stats, clips
├─ prompts/      the instructions given to the robot, as plain text files
├─ scripts/      one-off jobs: download data, build the scorebook, check it
├─ data/         the scorebook and small hand-made lists (seed files)
├─ eval/         exams for the robot, with answer keys
├─ tests/        476 automatic checks that run in about 10–30 seconds
└─ docs/         these guides
```

---

## Top-level files

| File | Simply | Technically |
|---|---|---|
| `README.md` | The front cover of the project: what it is, how to start, what it can't do yet. | Overview, quick start, architecture sketch, evaluation tables, credits. |
| `requirements.txt` | The shopping list of building blocks the app needs to run. | Pinned runtime dependencies (Flask, DuckDB, sqlglot, pydantic, google-genai, httpx...). |
| `requirements-dev.txt` | The extra shopping list for builders: testing and tidying tools. | Adds pytest, ruff, pre-commit on top of the runtime list. |
| `pyproject.toml` | The house rules for how code must be written and how tests run. | Ruff lint/format configuration and pytest settings. |
| `.env.example` | A form with blanks to fill in (like your secret key). You copy it to `.env`, which is never shared. | Documented template of every environment variable; secrets left empty. |
| `.gitignore` | A list of things that must never be uploaded: secrets, big data files, junk. | Excludes `.env`, `data/*` (except seeds), caches, virtual envs. |
| `.dockerignore` | The same idea for the shipping box (Docker): keep secrets and junk out. | Keeps the image build context small and secret-free. |
| `Dockerfile` | Instructions to pack the whole app into a box that runs the same on any computer, including building the scorebook inside the box. | python:3.12-slim image; downloads Cricsheet, builds and QA-checks the database at build time; non-root user; gunicorn on `$PORT` (7860 by default); health check. |
| `render.yaml` | The settings card for Render, the free website host: which plan (free), which region, and which settings to use. Your key is typed into Render's website, never into this file. | Render Blueprint: Docker runtime, `plan: free`, Oregon, `/healthz` health check, resource caps, `GEMINI_API_KEY` with `sync: false`. |
| `Makefile` | Shortcut buttons: `make test` instead of typing the long command. | Task runner; every target has a plain-command equivalent in the testing guide. |
| `.github/workflows/ci.yml` | A robot on GitHub that runs all the checks every time you upload changes. | CI: ruff + pytest on Python 3.11 and 3.13, plus building and QA-checking the fixture database. |
| `.pre-commit-config.yaml` | A tidy-up check that runs before you save a change to git. | Ruff lint and format hooks. |

---

## `app/`: the website

| File | Simply | Technically |
|---|---|---|
| `app/__init__.py` | The front door of the app. It builds the website and plugs every part in. | `create_app()` factory: loads settings, calls `runtime.init`, registers blueprints, security, error handlers. |
| `app/config.py` | Reads all the settings (which robot to use, limits, file paths) in one place and checks they make sense. | Frozen `Settings` dataclass loaded from env/.env, validation, `ConfigError`, secret values excluded from `repr`. |
| `app/runtime.py` | The switchboard: turns on logging, the scorebook, the prompt reader, the robot connection, and the small notebook. | `init(settings, llm_client=None)` wires every core service once; used by the app, scripts, evals and tests. |

### `app/core/`: shared tools

| File | Simply | Technically |
|---|---|---|
| `errors.py` | A list of every kind of "something went wrong", each with a polite message and the right error number. | `AppError` hierarchy with code, HTTP status, message, detail; Flask handlers return one JSON error envelope and never leak stack traces. |
| `logging.py` | A diary: one tidy line for every request (how long it took, how many robot calls), with secrets blacked out. | JSON log formatter, per-request `RequestTrace` in a ContextVar, secret redaction, `X-Request-ID`. |
| `db.py` | The scorebook reader. It opens the scorebook in "look, don't touch" mode, stops any lookup that takes too long, and never returns too many rows. | Read-only DuckDB connection with external access disabled and config locked; per-query interrupt timer; accepts only `GuardedSQL`; data version hash. |
| `state.py` | A small notebook where the app is allowed to write: remembered answers and editors' decisions. | SQLite wrapper (WAL mode, per-call connections) for the cache and clip review tables. |
| `prompts.py` | Reads the robot's instruction sheets from the `prompts/` folder and fills in the blanks, complaining loudly if a blank is missing. | Front-matter versioned Markdown prompts, Jinja2 StrictUndefined, unused-variable detection, mtime cache, version recorded per request. |
| `http.py` | Checks that what the browser sent is proper JSON and clean text (no hidden control characters). | `json_body()` requiring `application/json`; `clean_text()` length and character validation. |
| `security.py` | The building's locks and guards: size limits, a speed limit on requests, and rules telling the browser not to run anything suspicious. | Body size cap, Flask-Limiter on `/api/*`, CSP and other security headers, optional ProxyFix. |
| `names.py` | Knows every player's name and finds the right one even if you type "Kohli", "V Kohli" or "Virat Kohli". If two players fit, it asks instead of guessing. | Accent/initial folding, exact/token/initials matching, fuzzy suggestions that never auto-resolve, cached per data version. |
| `teams.py` | Knows that "KKR" and "Kolkata Knight Riders" are the same team, so a clip that names one supports copy that uses the other. | Reads `data/seed/team_aliases.csv`; returns every name and alias of the teams a text mentions. |
| `vocabulary.py` + `common_words.txt` | A list of ordinary English words, so "Short" in "short balls" is not mistaken for a player called Short. | Common-word lookup used by the resolver and the grounding check. |

### `app/core/llm/`: talking to the robot

| File | Simply | Technically |
|---|---|---|
| `__init__.py` | The phone operator. It calls the robot, tries again politely if the line is busy, and calls a backup robot if the first one is down. | `LLMClient.generate()`: retries with exponential backoff and jitter, honours retry-after, provider fallback chain, JSON schema enforcement, one retry for malformed JSON. |
| `base.py` | The common rulebook every robot connection must follow, so they are swappable like batteries. | `Provider` protocol, `LLMRequest`, `ProviderReply`, `LLMResult` dataclasses. |
| `gemini.py` | The connection to Google's free Gemini robot. | google-genai `generate_content` with system instruction, JSON schema output, thinking level, 429 → rate-limited with retry delay. |
| `ollama.py` | The connection to a robot running on your own computer (Ollama). | httpx POST `/api/chat` with a JSON-schema `format`, timeout, model listing. |
| `anthropic_stub.py` | A placeholder plug for Claude that is switched off (it costs money). | Raises `ProviderDisabled`; shows how a third provider slots in. |
| `fake.py` | A pretend robot. In tests it says exactly what the test tells it to; in demo mode it gives sample replies. | Scripted/strict `FakeProvider` for tests; canned replies by schema shape for offline demo. |

### `app/core/validators/`: the checkers

| File | Simply | Technically |
|---|---|---|
| `sql_guard.py` | The most important guard. It takes the robot's request slip apart word by word and only allows a plain "read these three pages" request. | sqlglot AST validation: single SELECT, allowlisted views, banned functions/nodes, no recursive CTEs, LIMIT injected/capped, SQL regenerated from the tree. |
| `text_limits.py` | The ruler. It counts letters fairly (an emoji counts as one, extra spaces count once) and suggests a shorter version on a word boundary. | NFC normalisation, invisible-character removal, whitespace collapse, code-point length, `suggest_trim`. Mirrored in `common.js`. |
| `json_schema.py` | Makes sure the robot answers on the right form, and can read the form even if the robot scribbled around it. | Pydantic → provider JSON Schema; tolerant JSON extraction; validation. |
| `grounding.py` | A fact-checker: every number and name in the robot's text must be found in the material it was given. | Number (incl. number words, Devanagari digits), capitalised-name and quote checks against sources; returns warnings. |

### `app/features/`: the parts people see

| File | Simply | Technically |
|---|---|---|
| `home/routes.py` | The welcome page and the "are you OK?" check-up page (`/healthz`). | Index route; health JSON with db status, provider, key presence (never the key). |
| `stats/routes.py` | The stats page and its door for questions. Very thin: it just passes questions to the service. | `/stats`, `POST /api/stats/ask`, examples, schema endpoints. |
| `stats/service.py` | The librarian's main routine for questions, step by step, with a limit of three robot calls. | Resolve → generate SQL → guard → execute → repair once per failure type → template or summarised answer → grounding → cache. Also `verified_stat()`. |
| `stats/entities.py` | Reads your question before the robot does and underlines the important bits: who, which team, "death overs", "left-arm spin", which years. | Deterministic resolver: phrase rules to SQL filters, over/year ranges, team aliases, venues, players, ambiguity reporting with clickable candidates. |
| `stats/answer.py` | Writes simple answers itself when there is only one row, and adds warnings like "small sample". | Single-row templated answers, table fallback, sample-size caveats, number extraction. |
| `stats/catalog.py` | Makes the robot a cheat sheet of real team names, venues and seasons so it spells them right. | Value catalog generation/loading with live fallback; reference data for the resolver. |
| `stats/schema_docs.py` | Reads the description of the scorebook's columns for the robot and the help panel. | Loads `prompts/stats/schema.yaml`; renders prompt text and API docs. |
| `stats/schemas.py` | The forms the robot must fill in for the stats tool. | Pydantic models: `SqlGeneration`, `AnswerDraft`, `KeyNumber`. |
| `stats/cache.py` | Remembers answers to questions already asked, so asking twice costs nothing. | SQLite cache keyed by normalised question + data version + prompt version; bounded size. |
| `clips/routes.py` | The clip page and its doors: draft, check, rewrite one, review, export. | Thin Flask routes; CSV with UTF-8 BOM and no-store headers. |
| `clips/service.py` | The librarian's routine for clip copy: translate Hindi if needed, get drafts, measure them, send failures back to be fixed (twice at most), save the editor's choices. | Draft/validate/regenerate/review/export orchestration, canonical names, verified stats, batched repair loop, server-side re-validation, CSV injection guard. |
| `clips/rules.py` | The rulebook for copy: right length, one-line headlines, English only, at most two hashtags, no strange links, no hype words. | `check_item()` returning hard problems and soft warnings. |
| `clips/language.py` | Tells whether the clip is written in Hindi or English by looking at the letters. | Devanagari ratio detection; `contains_devanagari` for the English-only rule. |
| `clips/schemas.py` | The forms for clip requests and robot replies, which refuse unexpected fields. | Strict pydantic request models (extra=forbid) and reply models; friendly 400 messages. |
| `clips/review_store.py` | The notebook pages for clips: the drafts, every editor decision (never erased), and what got approved. | SQLite tables `clips`, `clip_items`, append-only `clip_reviews`; acceptance stats. |

### `app/templates/` and `app/static/`: what you see in the browser

| File | Simply | Technically |
|---|---|---|
| `templates/base.html` | The frame around every page: top bar, demo banner, footer with the data credit. | Jinja2 base layout; no inline scripts (CSP). |
| `templates/index.html`, `stats.html`, `clips.html` | The three pages. | Page markup; elements populated by the JS files. |
| `static/common.js` | Helpers both pages share, including the same ruler as the server, so the counter on screen always agrees. | Normalisation/counting twin of `text_limits.py`, fetch wrapper, text-only DOM helpers (no innerHTML). |
| `static/stats.js` | Makes the stats page work: asks, shows the answer, the SQL and the table. | Fetch + render, clarification buttons, copy SQL, help panel. |
| `static/clips.js` | Makes the clip page work: live counters, approve/reject, rewrite, save and download. | Per-item state, live validation, review submission, export links. |
| `static/app.css` | The paint and layout, styled like a scorer's ledger. | Responsive CSS; phone layout stacks the SQL under the answer. |
| `static/favicon.svg` | The little icon on the browser tab. | SVG favicon. |

---

## `prompts/`: the robot's instruction sheets

Plain text so they can be improved without touching code. Each has a version
number at the top that is recorded in every log line.

| File | Simply | Technically |
|---|---|---|
| `stats/sql_system.md` | "Here is the scorebook, here are the rules, write a request slip as a form." | SQL generation system prompt; variables: schema, catalog, few-shot, max_rows. |
| `stats/sql_fewshot.md` | Ten worked examples of good request slips. | Few-shot examples; every SQL block is executed by a test. |
| `stats/sql_repair.md` | "Your slip was rejected for this exact reason; fix it." | Repair instructions appended on a guard or database error. |
| `stats/answer_system.md` | "Describe this table in two sentences, copying numbers exactly." | Summary prompt for multi-row results. |
| `stats/catalog_template.md` | The layout of the cheat sheet. | Template for the generated value catalog. |
| `stats/schema.yaml` | A description of every column in the scorebook. | Single source of truth for prompt and help panel; drift-tested against the views. |
| `stats/examples.yaml` | The example questions shown as buttons. | UI examples. |
| `clips/clip_system.md` | "Write three of each, within these limits, using only these facts." | Drafting prompt; limits injected from settings. |
| `clips/clip_translate_hi.md` | "Translate this Hindi clip into a plain English gloss and list the names." | Hindi → English gloss and entity extraction. |
| `clips/clip_repair.md` | "These items broke these rules by this much; fix only them." | Batched repair prompt. |
| `_generated/README.md` | Explains that the cheat sheet is created by a script. | Placeholder; `value_catalog.md` is generated here. |

---

## `scripts/`: jobs you run by hand

| File | Simply | Technically |
|---|---|---|
| `download_cricsheet.py` | Fetches the IPL scorebook files from Cricsheet and unzips them safely. | HTTPS-only download, size limits, atomic write, zip-slip-safe extraction. |
| `build_db.py` | Copies every ball from those files into our scorebook, working out extras like "was this a wide?" Running it twice does not double anything. | Cricsheet JSON parser, derived columns, bulk insert, per-match transactions, idempotent ingest log, unique player names, seed application. |
| `sql/schema.sql` | The empty scorebook's page layout. | Table DDL. |
| `sql/views.sql` | The three simple "pages" the robot may read. | `v_balls`, `v_matches`, `v_players` views; super overs excluded from `v_balls`. |
| `qa_db.py` | A teacher marking the scorebook: do the totals agree with Cricsheet's own targets and margins? | Data-quality checks with tolerance, coverage report, exit code for CI. |
| `build_value_catalog.py` | Writes the robot's cheat sheet from the scorebook. | Generates `prompts/_generated/value_catalog.md`. |
| `check_llm.py` | Rings the robot once to check the line works, and explains what to fix if not. | One structured call per provider; `--list` model names; never prints keys. |

## `data/`

| File | Simply | Technically |
|---|---|---|
| `seed/player_attributes.csv` | A hand-written list of about 160 players: left- or right-handed, what kind of bowler. Cricsheet does not record this. | Seed for batting hand, bowling arm/category/style with a controlled vocabulary. |
| `seed/team_aliases.csv` | Nicknames and old names for teams ("MI", "Delhi Daredevils"). | Alias → canonical team name. |
| `seed/README.md` | How to add rows to the seed files. | Seed format and vocabulary. |
| `cricket.duckdb` (created by you) | The scorebook itself. | DuckDB database, not committed. |
| `app_state.sqlite` (created by the app) | The notebook. | Cache and review store, not committed. |

## `eval/`: exams for the robot

| File | Simply | Technically |
|---|---|---|
| `stats_golden.yaml` | 37 questions, each with the correct request slip written by hand. | Golden set with reference SQL, key columns, expected outcomes. |
| `run_stats_eval.py` | Gives the robot the exam, marks it by comparing *answers*, not wording, and writes a report card. | Runner: throttling, caching, quota handling, accuracy/latency/repair metrics. |
| `compare.py` | The marking rules: same numbers count as right even if the columns are named differently. | Result-set comparison with key columns, rounding, order sensitivity. |
| `clips_cases.yaml` | 20 clip descriptions (10 in Hindi) to test the copy tool. | Clip evaluation cases. |
| `run_clips_eval.py` | Runs those 20 and checks limits, language and English-only output; makes a scoring sheet for a human. | Clip runner, rubric CSV, rubric scoring, review stats. |
| `common.py` | Shared exam tools: wait between questions, remember finished answers, write reports. | Throttle, cache, quota retry, report writing. |
| `results/` | Report cards appear here after you run an exam. | Generated reports (Markdown + JSON, rubric CSV). |

## `tests/`: the automatic checks

| File | Simply | Technically |
|---|---|---|
| `conftest.py` | Sets the table before each test: a tiny scorebook, a pretend robot, fresh settings. | Session fixture DB, prompt copy, strict fake provider, app/client fixtures, per-test trace. |
| `helpers.py` | Ready-made pretend robot replies. | Builders for scripted model replies and sample clip text. |
| `fixtures/make_fixtures.py` | Invents three matches with every tricky situation (wides, no-balls, retired hurt, penalty runs, a tie and super over, two players with the same name). | Deterministic synthetic Cricsheet JSON generator. |
| `fixtures/matches/*.json` | The three invented matches. | Generated fixtures (drift-tested). |
| `fixtures/player_attributes.csv`, `team_aliases.csv` | Small seed files for the invented players and teams. | Test seeds, including a deliberately unmatched row. |
| `core/test_*.py` | Checks for every shared tool: settings, guard, scorebook reader, robot connection, prompts, ruler, fact-checker. | Unit tests for `app/core`. |
| `data/test_*.py` | Checks the scorebook builder counts every tricky ball right, the downloader is safe, and the QA teacher catches mistakes. | Loader, QA, downloader, fixture drift tests. |
| `stats/test_*.py` | Checks the name reader, the whole question routine (including the three-call limit), and that every example slip works. | Resolver, service, routes, prompt asset tests. |
| `clips/test_*.py` | Checks the copy rules, drafting, fixing, reviewing, exporting, and that the browser's ruler matches the server's. | Rules, service, routes, JS parity (Node). |
| `eval/test_eval_assets.py` | Checks the exam's answer key is valid. | Golden-set reference SQL and comparison logic tests. |
| `app/test_app.py` | Checks the locks: security headers, speed limit, size limit, errors that don't leak secrets. | App-level and security tests. |
| `app/test_architecture.py` | Checks that each part only talks to the parts it should. | Import-boundary tests. |
| `app/test_scripts.py` | Checks the "ring the robot" script. | CLI smoke tests. |
| `app/test_deploy.py` | Checks the Render settings card stays on the free plan, never contains a key, and that the box listens on the port the host gives it. | Deployment guard tests. |

## `docs/`

| File | What it is |
|---|---|
| `USER_MANUAL.md` | How to use both tools. |
| `TESTING_GUIDE.md` | Step-by-step commands, expected results, debugging. |
| `FILE_GUIDE.md` | This file. |
| `ARCHITECTURE.md` | How it fits together. |
| `DECISIONS.md` | Every judgement call and why. |
| `CONCEPTS.md` | The techniques explained. |
| `SECURITY.md` | Threats and defences, and what login would need. |
| `PITCH.md` | One-page brief for a media company. |
| `PHASE_REPORT.md` | What each build phase delivered. |
| `DEPLOYMENT.md` | Putting it online: GitHub first, then Render. |
| `images/` | Screenshots used in the README. |

Every `__init__.py` file is an empty marker that tells Python "this folder is
a package you can import from".
