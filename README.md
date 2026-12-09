# Cricket AI by Niladri Deb

A natural-language cricket stats assistant and a clip copy drafter.

Two small, linked tools built on open ball-by-ball cricket data.

1. **Stats assistant** (`/stats`). Ask a question in plain English ("Rohit
   Sharma against left-arm spin in the powerplay"). The app writes a read-only
   SQL query, checks it, runs it against a local DuckDB database and answers in
   one or two sentences, with the SQL and the result table shown beside the
   answer so anyone can check what was counted.
2. **Clip copy drafter** (`/clips`). Paste what happens in a video clip, in
   English or Hindi. The app drafts three headlines (65 characters), three
   descriptions (180) and three captions (280) in English, validates every one,
   and lets an editor edit, approve, reject and export them. Nothing is ever
   posted automatically.

The two tools share one rule: **the model never invents a cricket number.**
Stats answers come from SQL results; a clip caption can only quote a career
number that was read from the database by fixed SQL.

![Stats assistant answering a question, with the SQL beside the answer](docs/images/stats.png)

> Data: ball-by-ball data from [Cricsheet](https://cricsheet.org/), used under
> the Open Data Commons Attribution License.
> This is an independent portfolio project. It is **not affiliated with
> Cricbuzz** or any cricket board, league, team, broadcaster or media company,
> and uses none of their branding or content.

## Quick start (5 minutes, no API key)

Works in Git Bash on Windows, macOS and Linux. Needs Python 3.11 or newer.
[docs/TESTING_GUIDE.md](docs/TESTING_GUIDE.md) has the same steps in more detail.

```bash
git clone https://github.com/Nilud7/niladri-cricket-ai.git && cd niladri-cricket-ai
python -m venv .venv
source .venv/Scripts/activate        # Windows Git Bash
# source .venv/bin/activate          # macOS / Linux
python -m pip install -r requirements-dev.txt

python -m pytest                      # 476 tests, about 10–30 seconds, no network
```

Offline demo (synthetic data, canned replies, no key):

```bash
python -m scripts.build_db --raw-dir tests/fixtures/matches --db data/fixture.duckdb \
  --seed tests/fixtures/player_attributes.csv
DB_PATH=data/fixture.duckdb APP_STATE_DB=data/demo_state.sqlite LLM_PROVIDER=fake \
  LLM_FALLBACKS= python -m flask --app app run --port 8000
# open http://127.0.0.1:8000
```

## Real data and a real (free) model

```bash
cp .env.example .env                  # then edit: GEMINI_API_KEY and GEMINI_MODEL
python -m scripts.download_cricsheet  # 1. IPL archive from cricsheet.org
python -m scripts.build_db            # 2. data/cricket.duckdb (safe to re-run)
python -m scripts.qa_db               # 3. data-quality checks, must say "Result: OK"
python -m scripts.build_value_catalog # 4. team/venue/season list shown to the model
python -m scripts.check_llm           # one test call to your model
python -m flask --app app run --port 8000
```

With `make` installed these are `make setup`, `make data`, `make check-llm`
and `make run`; `make help` lists everything.

### Free model options

| Provider | Cost | Setup | Notes |
|---|---|---|---|
| Google Gemini (default) | Free tier | Key from [AI Studio](https://aistudio.google.com/) | Per-minute and per-day limits apply per project. Free-tier prompts may be used by Google to improve its products, so **never send confidential material**. Public cricket data is fine. |
| Ollama (fallback) | Free, local | `ollama pull qwen2.5:7b` | No quota, no data leaves your machine; slower on a laptop CPU. |
| Anthropic | Paid | n/a | Present only as a disabled stub, to show the adapter pattern. |

Set `LLM_PROVIDER` and `LLM_FALLBACKS` in `.env`. When Gemini hits its quota
the app retries with backoff, then falls back to Ollama if it is running.

## How it works

```
                     ┌──────────── Flask app (app/) ─────────────┐
 browser ── /stats ─►│ stats.service                              │
                     │   1 resolve names, teams, phrases (no LLM) │
                     │   2 LLM: question ─► SQL (JSON)            │──► Gemini / Ollama
                     │   3 sql_guard: AST allowlist, LIMIT        │      via core/llm
                     │   4 DuckDB read-only, timeout ─────────────│──► data/cricket.duckdb
                     │   5 1 row: template; many: LLM summary     │
                     │     + number grounding check               │
 browser ── /clips ─►│ clips.service                              │
                     │   Hindi? LLM gloss ─► draft (JSON) ─►      │
                     │   validate ─► repair failing items (≤2)    │
                     │   verified_stat(): fixed SQL, no LLM ──────│──► DuckDB
                     │   review + export ─────────────────────────│──► data/app_state.sqlite
                     └────────────────────────────────────────────┘
```

Every stats question costs at most **three** model calls; a clip draft
costs one (English) or two (Hindi), plus at most two repair rounds.
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the details.

## Safety, in short

* The model's SQL is parsed into a syntax tree and checked against an
  allowlist: one `SELECT` over three views, no file or network functions, no
  writes, a row cap. The database connection is also opened read-only with
  external access disabled, so a guard bug still cannot write or read files.
* Every query has a timeout; every API route has a rate limit, a body size
  cap, strict JSON input validation and a Content-Security-Policy.
* Secrets come from the environment only and are redacted from logs.
* There are **no user accounts** (a non-goal of the brief).
  [docs/SECURITY.md](docs/SECURITY.md) explains the threat model and what a
  secure login would need if one is ever added.

## Evaluation

Measured on the real database (1,243 IPL matches, 2008–2026, 295,732
deliveries) with Gemini's free tier, model `gemini-3.5-flash-lite`, in
November 2026. Full reports are in [`eval/results/`](eval/results/).

### Stats assistant: 37-question development set

`eval/stats_golden.yaml`: batters, bowlers, matchups, rankings, match
results, an empty result, ambiguous names, unanswerable questions and one
prompt-injection attempt. Each answer is scored by comparing its **result
set** with a hand-written reference query, not by comparing SQL text.

| Run | Execution accuracy | Guard rejections | Repairs | Model calls / question | p50 / p95 latency |
|---|---|---|---|---|---|
| 1 | 37/37 (100%) | 0 | 0 | 1.19 | 3.3 s / 8.4 s |
| 2 (fresh, no cache) | 37/37 (100%) | 0 | 0 | 1.19 | 4.4 s / 10.4 s |

How to read this honestly:

* **It is a development set, not a held-out test.** Four prompt rules were
  added after earlier runs on these questions failed (matchup dismissals,
  group questions, "for" vs "against" a team, wides counted as deliveries).
  They are general cricket conventions, not answers, but the prompt was tuned
  while looking at this set. A held-out set written blind is the next step.
* **Small sample.** With 0 errors in 37, the error rate on questions like
  these is plausibly anywhere up to about 8% (the "rule of three", 3/37).
* **Leak removed.** The first version of the prompt's worked examples
  overlapped about 10 of these questions. That was found, the examples were
  rewritten, and a test now fails if any example gets close to a test question
  again. Scores before that fix are not reported. See
  [DECISIONS.md](docs/DECISIONS.md).
* Earlier runs on the corrected prompt varied between 94.6% and 100% as the
  model's SQL varied, which is why more than one run is reported.

### Clip copy drafter: 20 clips, 10 in Hindi

`eval/clips_cases.yaml`: six real IPL moments and fourteen synthetic ones
that test awkward inputs (a link, a prompt-injection attempt, Hinglish in
Latin script, Devanagari digits, a long multi-event summary).

| Automatic check | Result |
|---|---|
| Drafts passing every check | 20/20 |
| Items within their character limit | 180/180 |
| Items containing Devanagari | 0 |
| Input language detected correctly | 20/20 |
| Hindi names matched to the right player (real cases) | 4/4 |
| Drafts needing a repair round | 0/20 |
| Model calls per draft / p50 latency | 1.50 / 3.2 s |
| Grounding warnings per draft | 1.55, mostly false alarms (see below) |

| Human rubric (1–5), first headline, description and caption of each draft | Average |
|---|---|
| Factual accuracy | 4.95 |
| Tone | 4.60 |
| Usefulness (how little editing is needed) | 4.65 |

The rubric was scored by the developer, so treat it as indicative; an
independent reviewer would strengthen it. The one accuracy deduction was an
added word ("official scorecard"). The commonest usefulness deduction was a
dropped key detail, such as "needed 29 from the last over".

### Known limits

* **Player styles** come from a hand-made list of 161 IPL players, covering
  about 60% of balls bowled. Deliveries by unlisted bowlers drop out of
  matchup questions such as "against left-arm spin"; the app says so in its
  caveats.
* **Grounding warnings** in the clip drafter are word-level checks. Team
  aliases, hashtags and ordinary words that open a sentence are no longer
  flagged, but an unusual capitalised word can still be, and a name inside a
  hashtag is not checked. They are warnings, not blocks.
* **Men's T20 IPL only.** Super overs are excluded from all statistics.
* **Shared free quota.** Every visitor to a public demo shares one Gemini
  free-tier key, so a busy demo will show "try again" messages. Gemini's free
  tier also returned intermittent 503 errors during testing; the app retries,
  and the evaluation reports such outages separately instead of scoring them.

## Documentation

| File | What it is for |
|---|---|
| [docs/USER_MANUAL.md](docs/USER_MANUAL.md) | Using both tools, every field and message explained |
| [docs/TESTING_GUIDE.md](docs/TESTING_GUIDE.md) | Baby steps in Git Bash: terminals, commands, expected output, debugging |
| [docs/FILE_GUIDE.md](docs/FILE_GUIDE.md) | Every file and what it does, explained simply |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How the parts fit and why |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Every judgement call, including cricket edge cases |
| [docs/CONCEPTS.md](docs/CONCEPTS.md) | Plain-English notes on the techniques used |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, controls, and what login would need |
| [docs/PITCH.md](docs/PITCH.md) | One-page brief for a media-company audience |
| [docs/PHASE_REPORT.md](docs/PHASE_REPORT.md) | What each build phase delivered, and decisions to defend |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Putting it online: GitHub, then Render's free plan |

## Licence and credit

Licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE).
Personal, educational, research and other non-commercial use is allowed, with
credit as the licence requires. Commercial use needs my permission: email
niladri.deb@hotmail.com.

**Data:** ball-by-ball data from [Cricsheet](https://cricsheet.org/), under
the Open Data Commons Attribution License. The player attribute list in
`data/seed/` was compiled by hand for this project; spot-check it before
relying on matchup answers.

The licence covers the source code only.
