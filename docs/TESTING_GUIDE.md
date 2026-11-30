# Testing guide: run everything, step by step

This guide assumes **Windows with Git Bash**. Every command also works in a
macOS or Linux terminal; where something differs, both versions are shown.

You will use up to **three terminal windows**. Open each one with
right-click on the project folder, then "Open Git Bash here".

| Terminal | What runs in it | Stays busy? |
|---|---|---|
| **T1 "work"** | setup, tests, data build, eval runs, curl checks | No, you type commands here |
| **T2 "server"** | the web app (`flask run`) | Yes, until you press Ctrl+C |
| **T3 "ollama"** (optional) | the local model (`ollama serve`) | Yes, until you press Ctrl+C |

In **every** new terminal, first go to the project folder and activate the
virtual environment (part 1, step 4). Most "module not found" errors come from
forgetting this.

---

## Part 0: what you need installed

| Tool | Check it with | Expected | Get it from |
|---|---|---|---|
| Python 3.11, 3.12 or 3.13 | `python --version` | `Python 3.11.x` or newer | python.org (tick "Add python.exe to PATH") |
| Git Bash | `git --version` | any recent version | git-scm.com |
| Node.js (optional) | `node --version` | v18 or newer | nodejs.org. Only one test uses it; without Node it is skipped, not failed |
| make (optional) | `make --version` | any | Not in Git Bash by default. Every `make` target has a plain command below |
| Docker (optional) | `docker --version` | any | docker.com |
| Ollama (optional) | `ollama --version` | any | ollama.com |

If `python --version` opens the Microsoft Store or prints nothing, try
`py --version`. If `py` works, use `py` wherever this guide says `python`
until the virtual environment is active (after that, `python` works).

---

## Part 1: set up (once)

**T1:**

1. Go to the project folder (use your own path; Git Bash writes `C:\` as `/c/`):
   ```bash
   cd /c/Users/<you>/projects/cricket-ai
   ```
2. Create the virtual environment (a private folder of packages for this project):
   ```bash
   python -m venv .venv
   ```
   Expected: no output, and a new `.venv` folder.
3. Activate it:
   ```bash
   source .venv/Scripts/activate      # Windows Git Bash
   source .venv/bin/activate          # macOS / Linux
   ```
   Expected: your prompt now starts with `(.venv)`.
4. Install the packages:
   ```bash
   python -m pip install --upgrade pip
   python -m pip install -r requirements-dev.txt
   ```
   Expected: ends with `Successfully installed ...`. Takes 1–3 minutes.

---

## Part 2: run the automated tests (no key, no internet)

**T1:**

```bash
python -m pytest
```

Expected (the dots are passing tests; the count may grow as tests are added):

```
........................................................................ [ 15%]
...
476 passed in 12.31s
```

On the very first run you may see `476 passed, 2 warnings` with a
`SyntaxWarning: invalid escape sequence` from `google/genai/types.py`. That
comes from Google's SDK while Python compiles it once; it is harmless and
disappears on the next run.

Useful variations:

```bash
python -m pytest tests/core            # only one folder
python -m pytest -k sql_guard          # only tests whose name contains "sql_guard"
python -m pytest -x                    # stop at the first failure
python -m pytest -v                    # one line per test, with its name
python -m pytest tests/clips/test_service.py::test_review_revalidates_approvals_on_the_server
```

Then the style checks:

```bash
python -m ruff check .                 # expected: All checks passed!
python -m ruff format --check .        # expected: NN files already formatted
```

### What the test folders cover

| Folder | Tests | What a failure there means |
|---|---|---|
| `tests/core` | config, SQL guard, read-only DB, model adapter and retries, Gemini/Ollama request shapes, prompts loader, JSON parsing, grounding, text limits | A shared building block broke; expect failures elsewhere too |
| `tests/data` | Cricsheet loader, derived columns (wides, no-balls, byes, retired hurt, penalty runs, super overs), duplicate names, seed validation, QA script, downloader safety | Numbers in answers could be wrong |
| `tests/stats` | name resolver, the whole stats pipeline with a scripted model, call budget, cache, routes, few-shot SQL, schema docs | The stats assistant behaves differently than designed |
| `tests/clips` | language detection, copy rules, drafting, repair loop, review, export, browser/server counter parity | The clip drafter behaves differently than designed |
| `tests/eval` | golden-set reference SQL, result comparison | The evaluation would mis-score |
| `tests/app` | health check, security headers, rate limit, error envelope, log redaction, import boundaries, CLI helpers | A security or structure rule broke |

How the tests avoid the network: every model call goes to `FakeProvider`, a
scripted stand-in. In strict mode it fails the test if the code makes a model
call nobody scripted, so the tests also prove the "at most 3 calls" rule. The
database is built from three invented matches in `tests/fixtures/matches/`.

---

## Part 3: offline demo in the browser (no key)

**T1** – build the tiny demo database and check it:

```bash
python -m scripts.build_db --raw-dir tests/fixtures/matches --db data/fixture.duckdb \
  --seed tests/fixtures/player_attributes.csv
python -m scripts.qa_db --db data/fixture.duckdb --missing-top 0
```

Expected (abridged):

```
  loaded this run     : 3 (718 deliveries)
  seed rows applied   : 30 of 31
  seed names not found: Not In Database      <- deliberate, tests the warning
...
  PASS  innings totals match Cricsheet targets - 0 of 3 matches differ
  PASS  winning margins match our totals - 0 of 2 matches differ
Result: OK (0 failing check(s))
```

**T2** – start the server in demo mode:

```bash
source .venv/Scripts/activate
DB_PATH=data/fixture.duckdb APP_STATE_DB=data/demo_state.sqlite LLM_PROVIDER=fake \
  LLM_FALLBACKS= python -m flask --app app run --port 8000
```

Expected: `Running on http://127.0.0.1:8000`. Leave it running.

Open http://127.0.0.1:8000. A yellow banner says "Offline demo mode". Try:

| Where | Do this | You should see |
|---|---|---|
| Stats | Type `Top run scorers`, press Ask | A canned answer, the SQL on the right, a 5-row table (T Okafor 98 at the top) |
| Stats | Type `Verma strike rate` | "More than one player matches 'Verma'" with two buttons, AK Verma and S Verma. **No model call is made** for this |
| Stats | Type `Rohan Mehtaa sixes` | The answer runs; "Assumptions made" says it read "Mehtaa" as a misspelling of RD Mehta |
| Clips | Paste `Rohan Mehta hits a six over long-on in the 18th over to bring up his fifty.`, players `Rohan Mehta`, What happens `Six`, tick the database box, press Draft copy | A "Number from the database" box: 2 sixes, with its SQL; nine demo items with counters |
| Clips | Type in a headline box until the counter passes 65 | The counter turns red, Approve is disabled |
| Clips | Approve one, reject one, Save decisions | "Saved 2 decisions", then two download links |

In demo mode the text is canned. The database lookups, validation, counters,
review and export are all real.

**T1** – the same checks from the command line:

```bash
curl -s http://127.0.0.1:8000/healthz
```

Expected: `{"catalog_present":...,"db_ok":true,...,"provider":"fake","status":"ok"}`

```bash
curl -s -X POST http://127.0.0.1:8000/api/stats/ask \
  -H "Content-Type: application/json" -d '{"question": "Verma strike rate"}'
```

Expected: `"status":"needs_clarification"` and two `candidates`.

```bash
curl -s -X POST http://127.0.0.1:8000/api/clips/validate \
  -H "Content-Type: application/json" \
  -d '{"field": "headline", "text": "This headline is deliberately written to be far longer than sixty-five characters"}'
```

Expected: `"ok":false`, `"over_by"`, and a `"suggestion"` that fits.

```bash
curl -s -i -X POST http://127.0.0.1:8000/api/stats/ask -d 'question=hi' | head -1
```

Expected: `HTTP/1.1 400` – form posts are refused (this blocks cross-site form attacks).

Stop the server with **Ctrl+C in T2**.

---

## Part 4: real data

**T1:**

```bash
python -m scripts.download_cricsheet     # 1. ~1 minute
python -m scripts.build_db               # 2. 1–3 minutes, prints progress every 200 files
python -m scripts.qa_db                  # 3. must end with "Result: OK"
python -m scripts.build_value_catalog    # 4. writes prompts/_generated/value_catalog.md
```

Expected highlights:

* download: `extracted NNNN files to data/raw/ipl_json`
* build: `loaded this run : ~1100+ (~260,000 deliveries)`; a few `skipped` lines
  (non-T20 or women's files, if any) are normal
* qa: every line `PASS`; at most a `WARN` on "innings totals" if a handful of
  real scorecards disagree with their own targets (tolerance 1%)
* coverage: "Balls with known bowler style" around 60–80% with the
  provided seed. That number is how much of the data matchup questions can see.

Running `build_db` again prints `already in database : NNNN` and loads 0 –
the build is safe to repeat. Use `--force` to reload everything.

---

## Part 5: connect a free model

### Option A: Gemini (free tier)

1. Get a key at https://aistudio.google.com/ ("Get API key").
2. **T1:** `cp .env.example .env`, then open `.env` in an editor and set:
   ```
   GEMINI_API_KEY=your-key-here
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
3. List the model names your key can use, and test one call:
   ```bash
   python -m scripts.check_llm --list --provider gemini
   python -m scripts.check_llm --provider gemini
   ```
   Expected: `OK in 900 ms, 1 attempt(s)` and `parsed reply : {'status': 'ok', 'answer': 4}`.
   If the model name is not in the list, copy a Flash or Flash-Lite name from
   the list into `GEMINI_MODEL`.

### Option B: Ollama (local, no quota)

1. Install Ollama, then in **T3**: `ollama serve` (on Windows the installer
   usually starts it for you; if `ollama serve` says the address is in use, it
   is already running).
2. **T1:** `ollama pull qwen2.5:7b` (about 4.7 GB, once).
3. `python -m scripts.check_llm --provider ollama` → `OK`.

### Start the real app

**T2:** `python -m flask --app app run --port 8000`, then use the examples on
the Stats page. The SQL panel shows `Model calls: 1 (gemini)` or similar.

---

## Part 6: run the evaluations

**T1** – first check the reference answers against your database (no model):

```bash
python -m eval.run_stats_eval --check-references
```

Expected: one `ok` line per case and `0 reference queries failed`. A case may
say `(no matching data in this database)` if its players are missing.

Then the real runs (they throttle to 8 calls a minute and cache every
answer in `eval/.cache/`, so you can stop and resume without spending quota):

```bash
python -m eval.run_stats_eval --provider gemini --limit 5    # try 5 first
python -m eval.run_stats_eval --provider gemini              # all 37, ~10–15 minutes
python -m eval.run_clips_eval --provider gemini
```

Reports are written to `eval/results/stats_gemini.md` (and `.json`). Copy the
numbers into the README tables. For clips, a rubric file
`eval/results/clips_rubric_gemini.csv` is written: score each item 1–5 for
accuracy, clarity and tone, then:

```bash
python -m eval.run_clips_eval --score-rubric eval/results/clips_rubric_gemini.csv
```

If the free daily quota runs out mid-run, the runner prints
`Stopping: the provider's quota is exhausted` and writes a partial report.
Run the same command tomorrow; finished cases come from the cache.

---

## Part 7: Docker (optional)

The image builds its own database during `docker build`, which needs internet
access and takes a few minutes. To use the database you already built instead:

```bash
docker build --build-arg BAKE_DB=0 -t cricket-ai .
docker run --rm -p 7860:7860 --env-file .env \
  -e DB_PATH=/srv/app/data/cricket.duckdb \
  -v "$(pwd)/data/cricket.duckdb:/srv/app/data/cricket.duckdb:ro" cricket-ai
```

On Git Bash, if the volume path is mangled, prefix the command with
`MSYS_NO_PATHCONV=1`. Open http://127.0.0.1:7860/healthz.

---

## `make` targets and their plain equivalents

| make | Plain command |
|---|---|
| `make setup` | `python -m pip install -r requirements-dev.txt` |
| `make test` | `python -m pytest` |
| `make lint` | `python -m ruff check . && python -m ruff format --check .` |
| `make data` | the four commands in part 4 |
| `make fixture-db` | the two commands at the top of part 3 |
| `make demo` | part 3, server command |
| `make run` | `python -m flask --app app run --host 127.0.0.1 --port 8000` |
| `make check-llm` | `python -m scripts.check_llm` |
| `make eval-stats` / `make eval-clips` | `python -m eval.run_stats_eval` / `python -m eval.run_clips_eval` |

---

## Debugging guide

| Symptom | Likely cause | Fix |
|---|---|---|
| `FileNotFoundError` from `ssl.create_default_context` when calling Gemini | Anaconda's `(base)` set `SSL_CERT_FILE` to a file that does not exist | `unset SSL_CERT_FILE SSL_CERT_DIR` for now; permanently `conda config --set auto_activate_base false` and open a new terminal |
| `HTTP/1.1 503 Service Unavailable` lines, slow answers, then "The language model is not responding" | Gemini's free tier is overloaded for that model | Try another model in `GEMINI_MODEL` (`gemini-3.5-flash-lite` worked best in testing) |
| A test count one lower than expected after replacing files | A downloaded file went to the wrong folder or kept a `(1)` suffix | `grep -c` a phrase from the new file in its expected path; move or rename it |
| Excel shows `?` instead of Hindi or emoji in a saved rubric | Saved as plain CSV | Save As → **CSV UTF-8 (Comma delimited)** |
| `ModuleNotFoundError: No module named 'flask'` (or duckdb, app, scripts) | Virtual env not active, or you are not in the project folder | `cd` to the project, `source .venv/Scripts/activate`, run with `python -m ...` |
| `python: command not found` / Store opens | Python not on PATH in Git Bash | Use `py -3.11 -m venv .venv`, then activate; or reinstall Python with "Add to PATH" |
| `source: .venv/bin/activate: No such file` on Windows | Windows uses `Scripts`, not `bin` | `source .venv/Scripts/activate` |
| Test `test_js_parity` shows `s` (skipped) | Node is not installed | Fine. Install Node to run it |
| `/healthz` says `"status":"degraded"`, `"db_ok":false` | The database file is missing or `DB_PATH` points elsewhere | Run part 4 (or part 3 for the demo DB); check `DB_PATH` in `.env` |
| Page error "The cricket database is not available" | Same as above | Same as above |
| `IO Error: Could not set lock on file ... cricket.duckdb` | The server is running while you rebuild the database | Stop T2 (Ctrl+C), rebuild, start again |
| `check_llm`: `GEMINI_MODEL is not set` | Model name left empty | Set `GEMINI_MODEL` in `.env`; `--list` shows valid names |
| `check_llm`: `[llm_unavailable] ... 404 ... model` | Model name retired or misspelt | `python -m scripts.check_llm --list --provider gemini` and copy a current name |
| `[llm_rate_limited]` / "free quota is exhausted" | Gemini per-minute or per-day limit | Wait a minute (per-minute) or until midnight Pacific time (per-day); or start Ollama as the fallback |
| `Ollama is not reachable at http://localhost:11434` | Ollama not running | T3: `ollama serve`; check `curl http://localhost:11434/api/tags` |
| Ollama answers very slowly, then `timed out` | 7B model on a CPU | Raise `LLM_TIMEOUT_S=120` in `.env`, or try `qwen2.5:3b` (less accurate) |
| Stats answer "Style data unavailable" | The bowlers involved are not in the seed file | Add rows to `data/seed/player_attributes.csv`, then `python -m scripts.build_db` |
| Question about a player gives "I could not match ..." | Name spelt differently from the scorecard | Use the scorecard form (e.g. `V Kohli`) or click a suggestion |
| HTTP 429 in the browser | Rate limit (20/minute by default) | Wait a minute; raise `RATE_LIMIT` in `.env` for local use |
| HTTP 400 "must be JSON" from curl | Missing `-H "Content-Type: application/json"` | Add the header |
| `qa_db` FAIL on "innings totals" for many matches | Loader bug or a changed Cricsheet format | Open an issue with the match ids printed; do not use the database until fixed |
| Eval says `(no matching data in this database)` for many cases | Player seed missing, or a non-IPL download | Re-run `build_db`; check the coverage report |
| Port 8000 already in use | Another server still running | Close the other T2, or use `--port 8001` |
| `docker: invalid reference format` on Git Bash | Path conversion | `MSYS_NO_PATHCONV=1 docker run ...` |
| Clip export opens with garbled Hindi in Excel | Old Excel ignoring encoding | The CSV has a UTF-8 marker; use Data → From Text/CSV and choose UTF-8 |

To see what happened on a request, look at T2: every request prints one JSON
log line with `request_id`, status, timings, model calls and prompt versions.
The same `request_id` is returned in the `X-Request-ID` response header.
