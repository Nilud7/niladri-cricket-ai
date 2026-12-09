"""HTTP routes for the stats assistant.

Routes stay thin on purpose: read the request, call the service, return JSON.
All validation, model calls and SQL safety live in ``service.py`` and the core
modules, where they can be tested without HTTP.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, render_template

from app.core.http import json_body
from app.features.stats import service

bp = Blueprint("stats", __name__)


@bp.get("/stats")
def stats_page():
    """Serve the single-page stats assistant."""
    return render_template(
        "stats.html",
        active="stats",
        max_chars=service.MAX_QUESTION_CHARS,
        coverage=service.coverage_line(),
    )


@bp.post("/api/stats/ask")
def ask():
    """Answer one question. See docs/USER_MANUAL.md for the response fields."""
    body = json_body()
    return jsonify(service.ask(body.get("question")))


@bp.get("/api/stats/examples")
def examples():
    """Example questions shown as clickable chips."""
    return jsonify({"examples": service.example_questions()})


@bp.get("/api/stats/schema")
def schema():
    """View and column descriptions for the help panel."""
    return jsonify(service.schema_info())
