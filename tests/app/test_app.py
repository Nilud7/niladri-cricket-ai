"""Application-wide behaviour: health, errors, security headers, rate limits, logs."""

from __future__ import annotations

import json
import logging

import pytest

from app import create_app
from app.core import db
from app.core.llm import FakeProvider, LLMClient
from app.core.logging import JsonFormatter, _Redactor


def test_home_page_renders(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Cricsheet" in response.data


def test_healthz_reports_without_revealing_keys(make_settings, fake):
    settings = make_settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="AIza-super-secret-key-123")
    application = create_app(settings, llm_client=LLMClient(settings, providers={"gemini": fake}))
    try:
        body = application.test_client().get("/healthz").get_json()
    finally:
        db.close()
    assert body["status"] == "ok" and body["db_ok"] is True
    assert body["provider"] == "gemini" and body["key_configured"] is True
    assert "AIza" not in json.dumps(body)


def test_healthz_is_degraded_when_the_database_is_missing(make_settings, tmp_path):
    settings = make_settings(DB_PATH=str(tmp_path / "missing.duckdb"))
    application = create_app(
        settings, llm_client=LLMClient(settings, providers={"fake": FakeProvider()})
    )
    try:
        response = application.test_client().get("/healthz")
    finally:
        db.close()
    assert response.status_code == 200
    assert response.get_json()["status"] == "degraded"


def test_unknown_route_uses_the_error_envelope(client):
    response = client.get("/api/nope")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"]


def test_unexpected_exception_does_not_leak_details(app, monkeypatch):
    from app.features.stats import service

    def explode(*_args, **_kwargs):
        raise RuntimeError("internal path /srv/secret.txt")

    monkeypatch.setattr(service, "ask", explode)
    response = app.test_client().post("/api/stats/ask", json={"question": "hi"})
    assert response.status_code == 500
    assert "/srv/secret.txt" not in response.get_data(as_text=True)


@pytest.mark.parametrize("path", ["/", "/stats", "/clips", "/api/clips/limits"])
def test_security_headers_are_present(client, path):
    headers = client.get(path).headers
    csp = headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["X-Frame-Options"] == "DENY"


def test_api_responses_are_not_cached(client):
    assert client.get("/api/clips/limits").headers["Cache-Control"] == "no-store"


def test_templates_have_no_inline_scripts(client):
    for path in ("/", "/stats", "/clips"):
        html = client.get(path).get_data(as_text=True)
        assert "<script>" not in html and "onclick=" not in html


def test_oversized_body_is_rejected(client):
    response = client.post("/api/clips/validate", json={"field": "headline", "text": "x" * 70_000})
    assert response.status_code == 413


def test_form_posts_are_refused_as_a_csrf_defence(client):
    # A cross-site HTML form can only send form encodings, never application/json.
    response = client.post(
        "/api/clips/review",
        data={"clip_id": "0" * 32},
        content_type="application/x-www-form-urlencoded",
    )
    assert response.status_code in (400, 415)


def test_rate_limit_applies_to_the_api_only(make_settings):
    settings = make_settings(RATE_LIMIT="2/minute")
    application = create_app(
        settings, llm_client=LLMClient(settings, providers={"fake": FakeProvider()})
    )
    client = application.test_client()
    try:
        codes = [client.get("/api/clips/limits").status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        limited = client.get("/api/clips/limits")
        assert limited.get_json()["error"]["code"]
        assert limited.headers.get("Retry-After")
        assert client.get("/clips").status_code == 200  # pages are not limited
    finally:
        db.close()


def test_every_response_gets_a_server_generated_request_id(client):
    # A client-supplied id is ignored so it cannot be used to forge log lines.
    response = client.get("/healthz", headers={"X-Request-ID": "forged-by-client"})
    request_id = response.headers["X-Request-ID"]
    assert request_id != "forged-by-client"
    assert len(request_id) == 12 and int(request_id, 16) >= 0


def test_log_lines_are_json_and_redact_secrets():
    formatter = JsonFormatter(_Redactor(["AIza-super-secret-key-123"]))
    record = logging.LogRecord(
        "t", logging.WARNING, __file__, 1, "key=%s", ("AIza-super-secret-key-123",), None
    )
    line = json.loads(formatter.format(record))
    assert line["level"] == "WARNING"
    assert "AIza" not in json.dumps(line) and "***redacted***" in line["message"]


def test_server_start_message_is_logged_but_access_lines_are_not(caplog):
    from app.core.logging import _DropAccessLog

    keep = logging.LogRecord("werkzeug", logging.INFO, "", 0, " * Running on http://x", (), None)
    drop = logging.LogRecord(
        "werkzeug", logging.INFO, "", 0, '127.0.0.1 - - [25/Nov] "%s" %s %s\n', (), None
    )
    assert _DropAccessLog().filter(keep) is True
    assert _DropAccessLog().filter(drop) is False


def test_colour_codes_are_stripped_from_log_messages():
    formatter = JsonFormatter(_Redactor([]))
    record = logging.LogRecord("w", logging.INFO, "", 0, "\x1b[33mPress CTRL+C\x1b[0m", (), None)
    assert json.loads(formatter.format(record))["message"] == "Press CTRL+C"


@pytest.mark.parametrize("path", ["/", "/stats", "/clips"])
def test_every_page_credits_the_author(client, path):
    html = client.get(path).get_data(as_text=True)
    assert "Cricket AI by Niladri Deb" in html  # browser tab title
    assert '<span class="brand-byline">by Niladri Deb</span>' in html  # header
    assert "Built by Niladri Deb." in html  # footer
    assert 'href="https://github.com/Nilud7/niladri-cricket-ai"' in html
