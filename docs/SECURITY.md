# Security

## What there is to protect

| Asset | Where | Risk if lost |
|---|---|---|
| Gemini API key | `.env` / host secret store | Quota theft, bill if billing is enabled |
| The cricket database | `data/cricket.duckdb` | Low (public data), but tampering would make answers wrong |
| Clip drafts and review decisions | `data/app_state.sqlite` | Unpublished editorial copy |
| The free model quota | Google project | Denial of service for real users |
| The host | container | Code execution, file access |

There are **no user accounts and no personal data** (accounts are a non-goal
of the brief).

## Threats and controls

| Threat | Control | Where | Tested in |
|---|---|---|---|
| Prompt injection makes the model write harmful SQL ("ignore instructions, DROP TABLE") | AST allowlist guard; read-only connection; external access disabled; config locked; row cap; timeout | `sql_guard.py`, `db.py` | `test_sql_guard.py`, `test_db.py`, golden case `refused` |
| SQL reads local files or URLs | Function denylist in the guard **and** `enable_external_access=false` | same | `test_db.py::test_file_and_network_access_is_disabled` |
| Expensive query exhausts CPU | Timer interrupt, memory and thread limits | `db.py` | `test_slow_query_is_interrupted` |
| Cross-site scripting through model output | All dynamic text set via `textContent`; CSP `script-src 'self'`, no inline scripts | `common.js`, `security.py` | `test_security_headers_are_present`, `test_templates_have_no_inline_scripts` |
| Cross-site request forgery | JSON-only request bodies; no cookies or sessions to ride on | `http.py` | `test_form_posts_are_refused_as_a_csrf_defence` |
| Clickjacking | `frame-ancestors 'none'`, `X-Frame-Options: DENY` | `security.py` | headers test |
| Quota abuse / flooding | Per-IP rate limit on `/api/*`, 64 KB body cap, input length caps | `security.py`, request models | `test_rate_limit_applies_to_the_api_only`, `test_oversized_body_is_rejected` |
| Secret leakage in logs or responses | Key only from env; `repr=False`; log redaction; `/healthz` reports presence only; generic 500 messages | `config.py`, `logging.py`, `errors.py` | `test_log_lines_are_json_and_redact_secrets`, `test_healthz_reports_without_revealing_keys`, `test_unexpected_exception_does_not_leak_details` |
| Reflected attacker text in errors | Unknown fields refused without echoing names; values never echoed | `clips/schemas.py` | `test_bad_body_gives_the_error_envelope_without_echoing_input` |
| Log injection | Server-generated request IDs | `logging.py` | `test_every_response_gets_a_server_generated_request_id` |
| Spreadsheet formula injection in exports | Apostrophe prefix | `clips/service.py` | `test_export_contains_only_approved_items_and_is_formula_safe` |
| Malicious download (zip slip, zip bomb) | HTTPS only, size caps, flattened names, suffix allowlist | `download_cricsheet.py` | `tests/data/test_download.py` |
| Container escape impact | Non-root user, read-only data, single writable dir | `Dockerfile` | review |
| Secrets in git | `.gitignore` for `.env`, `.env.example` has empty secrets | repo | review |
| Confidential text sent to a free model | README warning; Ollama option keeps data local | docs | n/a |

## Known gaps

* The rate limiter is in memory: fine for one process, not shared across
  replicas.
* Clip ids are random 128-bit values and act as capability URLs: anyone with
  the id can read that clip's approved export. Fine for a demo; a newsroom
  deployment needs authentication (below).
* No HTTPS termination in the app itself; the host (Render, a reverse
  proxy) must provide it.
* Dependency pins should be refreshed and scanned (`pip-audit`) periodically.

## If user login is ever added

What it would take to do it properly, in order of importance:

1. **Don't build password storage yourself if you can avoid it.** Prefer
   single sign-on (Google Workspace / Microsoft Entra via OpenID Connect,
   e.g. with Authlib). The newsroom already manages those identities,
   including MFA and leavers.
2. If you must store passwords: **Argon2id** (`argon2-cffi`) with per-user
   salt, never plain hashes; a minimum length of 12 and a breached-password
   check rather than complexity rules.
3. **Sessions**: server-side or signed cookies with `Secure`, `HttpOnly`,
   `SameSite=Lax`; rotate the session id on login; idle and absolute timeouts;
   `SECRET_KEY` from the secret store.
4. **CSRF tokens** once cookies authenticate requests (Flask-WTF or a
   double-submit token); the JSON-only rule alone is no longer enough.
5. **Brute-force protection**: per-account and per-IP login rate limits,
   generic "invalid credentials" messages, no user enumeration on reset.
6. **Authorisation**: roles (editor, reviewer, admin); every clip row gets an
   owner/team column and every query filters on it, so knowing a clip id no
   longer grants access.
7. **Audit log**: who approved which copy, when (the append-only review table
   is already shaped for this).
8. **Account recovery** via single-use, short-lived, hashed tokens.
9. **Transport**: HTTPS only, HSTS header.
10. **Tests**: login, logout, session fixation, CSRF, access to another user's
    clip (must be 404), lockout.

## Reporting

This is a portfolio project. If you find a problem, open a private issue on
the repository rather than a public one.
