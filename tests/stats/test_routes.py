"""HTTP-level tests for the stats endpoints."""

from __future__ import annotations

from app.core import db
from app.core.errors import LLMRateLimited
from tests.helpers import STRIKE_RATE_SQL, sql_reply, unanswerable_reply


def test_stats_page_renders(client):
    response = client.get("/stats")
    assert response.status_code == 200
    assert b"<form" in response.data


def test_ask_returns_the_answer_and_the_sql(client, fake):
    fake.queue(sql_reply(STRIKE_RATE_SQL))
    response = client.post("/api/stats/ask", json={"question": "Rohan Mehta strike rate"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok" and body["sql"].startswith("SELECT")
    assert response.headers["X-Request-ID"]


def test_ask_requires_a_json_body(client):
    response = client.post("/api/stats/ask", data="question=hi")
    assert response.status_code in (400, 415)
    assert "error" in response.get_json()


def test_unanswerable_is_a_422_with_the_error_envelope(client, fake):
    fake.queue(unanswerable_reply("No ball-speed data."))
    response = client.post("/api/stats/ask", json={"question": "Fastest delivery"})
    assert response.status_code == 422
    assert response.get_json()["error"]["code"] == "unanswerable"


def test_provider_quota_is_a_clean_error(client, fake):
    fake.queue(*[LLMRateLimited("quota", retry_after=99)] * 4)
    response = client.post("/api/stats/ask", json={"question": "Rohan Mehta strike rate"})
    assert response.status_code in (429, 502)
    error = response.get_json()["error"]
    assert error["code"]
    assert "Traceback" not in response.get_data(as_text=True)


def test_examples_and_schema_endpoints(client):
    assert client.get("/api/stats/examples").get_json()["examples"]
    views = client.get("/api/stats/schema").get_json()["views"]
    assert {v["name"] for v in views} == {"v_balls", "v_matches", "v_players"}


def test_stats_page_states_the_seasons_from_the_database(client):
    first, last = db.run_internal("SELECT min(match_year), max(match_year) FROM v_matches").rows[0]
    page = client.get("/stats").get_data(as_text=True)
    assert f"Covers every men&#39;s IPL match from {first} to {last}." in page
