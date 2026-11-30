# Phase report

The brief asked for a stop after each phase with a short summary and three
decisions to defend. All phases were run in one pass at the owner's request;
this file is the record. Test counts are cumulative at the end of the build.

Overall: **476 tests pass** on Python 3.11, 3.13 and (on Windows) 3.14;
ruff lint and format are clean.

## Phase 0: skeleton and config
Repo layout, `Settings` from env, error envelope, JSON logging with redaction,
`/healthz`, CI, Makefile, `.env.example`.
**Defend:** (1) settings are a frozen dataclass validated at start-up, so a bad
value fails fast instead of mid-request; (2) one error envelope for every
failure, never a stack trace; (3) `GEMINI_MODEL` is required rather than
defaulted, because model names change.

## Phase 1: data
Downloader, loader with derived columns, views, QA script, seed files,
synthetic fixtures. QA passes on the fixture; re-running the build adds no rows.
**Defend:** (1) derived columns are computed once at load time so every query
agrees on what a "ball faced" is; (2) QA compares against Cricsheet's own
targets and margins, an independent check; (3) duplicate names all get
suffixes, so ambiguity is surfaced, never resolved silently.
**Not verified here:** the real IPL download (cricsheet.org was unreachable
from the build sandbox).

## Phase 2: shared core
SQL guard, read-only DB with timeout, LLM adapter with retries and fallback,
Gemini/Ollama/fake/Anthropic-stub providers, prompt loader, validators.
**Defend:** (1) AST allowlist plus read-only connection: two independent
layers; (2) adapter pattern keeps every SDK in one folder; (3) prompts are
versioned files, recorded per request and in the cache key.

## Phase 3: stats backend
Resolver, pipeline, value catalog, cache, golden set (37 cases).
Clarification, no-data, guard-repair and budget paths are tested; at most
three model calls per question is enforced by a strict fake.
**Defend:** (1) resolve names before the model; (2) template single-row
answers; (3) one repair per failure type, none for timeouts.
**Not verified here:** golden-set accuracy with a real model.

## Phase 4: stats UI
`/stats` page, examples, clarification buttons, SQL beside the answer, help
panel, rate limit. Checked in headless Chrome at 1280 px and 390 px: no
console errors, SQL beside the answer on desktop and below it on a phone.
**Defend:** (1) vanilla JS, no build step; (2) text-only DOM updates plus CSP;
(3) the SQL is always visible, which is the product's trust story.

## Phase 5: clips backend
Language detection, Hindi gloss, drafting, rules, batched repair loop,
verified stats, review store, export.
**Defend:** (1) hard rules vs warnings; (2) batched repairs, at most two
rounds; (3) the server re-validates every approval.

## Phase 6: clips UI and evaluation
`/clips` page with live counters (verified identical to the server at 64/65/66
characters in the browser, and on 96 edge-case strings under Node), review and
export; clip eval set (20 cases, 10 Hindi) with rubric scoring.
**Defend:** (1) one counting rule shared by Python and JS; (2) append-only
review log to measure acceptance; (3) evaluation caches and throttles to fit a
free quota.

## Phase 7: hardening and pitch
Dockerfile, security headers, docs (architecture, decisions, concepts,
security, manual, testing guide, file guide, pitch).
**Defend:** (1) single worker because the limiter is in memory; (2) non-root
container with read-only data; (3) evaluation tables are left empty rather
than filled with numbers that were not measured.
**Not verified here:** `docker build` (Docker Hub was blocked; the same
gunicorn command was run directly and served `/healthz`), and a public demo URL.

## Phase 8: testing on real data and a real model (November 2026)
Run on Windows (Git Bash, Python 3.14) against the real IPL database and
Gemini's free tier. Found and fixed: a Windows encoding bug in one test, the
hidden "Running on" line, log noise, duplicate caveats, one-row answers not
naming the player, the evaluation scoring provider outages and ignoring
ties, a prompt leak between worked examples and test questions, and missing
house rules. Final results are in the README: 37/37 on two fresh runs of the
development set, 20/20 clip drafts passing every automatic check, and a
developer-scored rubric of 4.95 / 4.60 / 4.65.
**Defend:** (1) removing the prompt leak even though scores looked fine;
(2) not scoring provider outages, and accepting any tie-break at a top-N
cut-off, so the numbers measure the model, not the infrastructure or the
answer key; (3) reporting the 37 questions as a development set and naming
the held-out test as the next step.

## Deployment
Render's free plan (Hugging Face now charges for Docker apps). The image
builds and checks its own database; `render.yaml` pins the free plan.
**Defend:** (1) data rebuilt at deploy time instead of committed; (2) the
build fails if data quality fails; (3) resource caps as settings with a test
guarding the free plan and the absence of secrets.
