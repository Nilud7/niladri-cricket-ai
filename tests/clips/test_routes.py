"""HTTP-level tests for the clip endpoints."""

from __future__ import annotations

from tests.helpers import CLIP_TEXT, draft_reply


def test_clips_page_renders(client):
    assert client.get("/clips").status_code == 200


def test_limits_endpoint_matches_settings(client):
    assert client.get("/api/clips/limits").get_json() == {
        "headline": 65,
        "description": 180,
        "caption": 280,
    }


def test_draft_review_export_round_trip(client, fake):
    fake.queue(draft_reply())
    drafted = client.post("/api/clips/draft", json={"clip_text": CLIP_TEXT}).get_json()
    clip_id = drafted["clip_id"]
    headline = drafted["headlines"][0]["text"]

    reviewed = client.post(
        "/api/clips/review",
        json={
            "clip_id": clip_id,
            "decisions": [{"item_id": "h1", "text": headline, "outcome": "approved"}],
        },
    ).get_json()
    assert reviewed["saved"] == 1

    exported = client.get(f"/api/clips/export/{clip_id}?format=csv")
    assert exported.status_code == 200
    assert exported.headers["Content-Disposition"] == f'attachment; filename="clip_{clip_id}.csv"'
    assert exported.headers["Cache-Control"] == "no-store"
    assert exported.data.startswith(b"\xef\xbb\xbf")  # UTF-8 byte-order mark for spreadsheets
    assert headline.encode() in exported.data


def test_validate_endpoint(client):
    body = client.post(
        "/api/clips/validate", json={"field": "headline", "text": "x" * 70}
    ).get_json()
    assert body["ok"] is False and body["over_by"] == 5


def test_bad_body_gives_the_error_envelope_without_echoing_input(client):
    secret_looking = "<script>alert(1)</script>"
    response = client.post("/api/clips/draft", json={"clip_text": CLIP_TEXT, secret_looking: 1})
    assert response.status_code == 400
    assert secret_looking not in response.get_data(as_text=True)
