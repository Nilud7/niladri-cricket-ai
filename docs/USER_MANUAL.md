# User manual

Two pages, one rule: the app never makes up a cricket number. Everything it
reports comes from the database, and it shows you how.

To get the app running, see [TESTING_GUIDE.md](TESTING_GUIDE.md). Then open
http://127.0.0.1:8000.

---

## 1. Stats assistant (`/stats`)

### Asking

Type a question in plain English (up to 500 characters) and press **Ask**, or
click one of the example chips. Good questions name:

* **who**: a player ("Virat Kohli", "V Kohli" or "Kohli" all work if only one
  player matches), a team ("Mumbai Indians", "MI") or a venue
* **what**: runs, strike rate, average, economy, wickets, sixes, dot balls, wins
* **when** (optional): a season ("in 2023", "since 2020", "between 2018 and
  2022"), a phase ("powerplay", "middle overs", "death overs"), an over
  ("18th over", "overs 7-10"), innings ("when chasing", "batting first")
* **against what** (optional): "left-arm spin", "off-spinners", "pace",
  "right-arm fast", "left-handers"

Examples that work well:

* "Jasprit Bumrah economy in the death overs since 2020"
* "How does Rohit Sharma fare against left-arm spin in the powerplay?"
* "Who took the most wickets in 2023?"
* "Highest team totals at Wankhede"

### Reading the answer

| Part | What it means |
|---|---|
| **Answer** | One or two sentences. For a single-row result it is filled in from the numbers directly, without the model. For a list or table, the model writes a summary and the app checks that every number in it appears in the table |
| **Assumptions made** | How the app read your question, e.g. "Matched 'Kohli' to V Kohli", "Dismissals count wickets credited to the bowler; run outs are excluded" |
| **Worth knowing** | Caveats: small samples (under 30 balls), missing style data, rows cut off by the 200-row cap, or a summary number that could not be matched to the table ("Trust the table") |
| **SQL that produced it** | The exact query that ran. **Copy SQL** puts it on your clipboard |
| **Model calls** | How many model calls this answer used (never more than 3) and which provider answered |
| **Result table** | The rows the query returned (at most 200). "More rows matched than can be shown" appears if there were more |
| **What the data contains** | The views and columns you can ask about, and the seasons covered |

### When the app asks you something back

* **"More than one player matches 'Sharma'. Which one?"** Click the right
  name. The question is re-asked with the exact scorecard name.
* **"I could not find a player called 'Kohlii'. Did you mean:"** Click a
  suggestion. A misspelt name is never silently guessed.
* **"I could not match 'X' to a player, team or venue."** Use the scorecard
  spelling (initials + surname, e.g. "AB de Villiers").
* **"Read 'Mehtaa' as a misspelling of RD Mehta."** (under Assumptions) The
  first name already identified one player and the surname was a near miss, so
  the app went ahead and told you.

### Other outcomes

| Message | Meaning |
|---|---|
| "No matching data was found" | The query ran correctly and found nothing (e.g. a season before the player debuted) |
| "Style data unavailable" | The question needs bowling style or batting hand, and none of the players involved are in the style seed file |
| "This question cannot be answered from the available data" | e.g. ball speeds, injuries, salaries, future predictions |
| "The generated query was blocked by the safety check" | The model produced SQL that broke a safety rule twice in a row. Rephrase the question |
| "The language model's free quota is exhausted" | Gemini's free limit was hit. Wait a minute, or start Ollama as a fallback |
| "Too many requests. Please wait a moment" | You asked more than 20 questions in a minute |

Identical questions (ignoring case and trailing "?") are answered from a
cache instantly, until the database or the prompts change.

---

## 2. Clip copy drafter (`/clips`)

### Drafting

1. **Clip text**: describe what happens in the clip, in English or Hindi
   (Devanagari), up to 4,000 characters. Example:
   *Rohan Mehta hits a six over long-on in the 18th over to bring up his fifty.*
2. **Optional details** (everything you type here counts as a fact the copy
   may use):
   * *Language*: leave on "Detect automatically" unless detection is wrong.
   * *Tone*: neutral, energetic or analytical.
   * *What happens*, *Match*, *Teams*, *Players*, *Over*, *Score*.
   * *Add one career number from the database*: with a player and an event
     (six, four, wicket, fifty, hundred) filled in, the app reads one career
     figure from the database with fixed SQL, shows it in a "Number from the
     database" box with its SQL and date, and lets the copy use it.
3. Press **Draft copy**.

For Hindi text, the app first writes an English gloss (shown on the page so
you can check it) and matches the names to the database. If a Hindi name does
not match any player, the draft is marked **low confidence**.

### Reviewing

You get three candidates each for:

| Field | Limit | Rules |
|---|---|---|
| Headline | 65 characters | one line |
| Description | 180 characters | |
| Caption | 280 characters | at most 2 hashtags |

All fields: English only (no Devanagari), no links unless your input had one.

For each candidate:

* The **counter** (e.g. `57/65`) counts characters the same way the server
  does: accented letters and emoji count once, runs of spaces count once.
  It turns red past the limit, and **Approve** is disabled.
* **Check:** lines are warnings, not errors: a number, name or quote in the
  copy that is not in your input, or hype ("insane", "unbelievable") your
  input did not use. Decide whether each is fine.
* A **red message** under an item (e.g. "70 characters; the maximum is 65.
  Shorten by at least 5.") means the model could not get it within the rules
  after two automatic repair attempts. Edit it yourself; Approve unlocks once
  it passes.
* **Suggest a trim** offers a shortened version that ends on a whole word.
  It is never applied unless you accept it.
* **Write another**, with an optional note ("mention the over"), asks the
  model for a fresh alternative for that one item.
* Edit any text freely, then **Approve**, **Reject** or **Copy**.

Press **Save decisions**. The server re-checks every approved item; anything
that breaks a rule is refused and listed, and the rest is saved. Then
**Download approved as JSON** or **as CSV**. Nothing is ever posted anywhere.

The CSV opens correctly in Excel (UTF-8 marker), and a cell starting with
`=`, `+`, `-` or `@` gets a leading apostrophe so a spreadsheet never runs it
as a formula.

---

## 3. For developers: the API

All `/api/*` routes take and return JSON. Send `Content-Type: application/json`.
Errors always look like `{"error": {"code": "...", "message": "...", "detail": "..."}}`.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/healthz` | | `status`, `db_ok`, `provider`, `model`, `key_configured` (never the key) |
| POST | `/api/stats/ask` | `{"question": "..."}` | `status` (`ok`, `no_data`, `needs_clarification`), `answer`, `key_numbers`, `sql`, `columns`, `rows`, `assumptions`, `caveats`, `candidates`, `llm`, `cached` |
| GET | `/api/stats/examples` | | example questions |
| GET | `/api/stats/schema` | | view and column docs, coverage |
| GET | `/api/clips/limits` | | `{"headline": 65, "description": 180, "caption": 280}` |
| POST | `/api/clips/draft` | `{"clip_text", "language"?, "context"?, "tone"?, "verify_stats"?}` | `clip_id`, `headlines`, `descriptions`, `captions`, `gloss`, `notices`, `verified_stats` |
| POST | `/api/clips/validate` | `{"field", "text"}` | `length`, `max`, `over_by`, `ok`, `problems`, `suggestion` |
| POST | `/api/clips/regenerate` | `{"clip_id", "field", "item_id", "note"?}` | the new item |
| POST | `/api/clips/review` | `{"clip_id", "decisions": [{"item_id", "text", "outcome"}]}` | `saved`, `invalid`, `invalid_details` |
| GET | `/api/clips/export/<clip_id>?format=json\|csv` | | file download of approved items |

HTTP status codes: 400 bad input, 404 unknown clip, 413 body over 64 KB,
422 question unanswerable or query refused, 429 rate limit (with
`Retry-After`), 502 model provider failed, 500 database missing.

## 4. Settings you may want to change

All in `.env` (copy from `.env.example`, which documents every variable):

| Variable | Default | Change it when |
|---|---|---|
| `LLM_PROVIDER` / `LLM_FALLBACKS` | `gemini` / `ollama` | switching model provider |
| `GEMINI_MODEL` | (required) | Google retires a model name |
| `CAPTION_MAX` | 280 | your platform's caption limit differs |
| `RATE_LIMIT` | `20/minute` | local testing needs more |
| `MAX_ROWS` | 200 | you want longer result tables |
| `QUERY_TIMEOUT_S` | 10 | very slow machine |
| `LLM_TIMEOUT_S` | 30 | Ollama on a CPU (try 120) |
| `DB_MEMORY_LIMIT_MB` / `DB_THREADS` | 512 / 2 | Small hosts (Render free uses 150 / 1) |
