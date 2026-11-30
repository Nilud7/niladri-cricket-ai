"""HTTP routes for the clip copy drafter.

As with the stats routes, these only translate between HTTP and the service.
"""

from __future__ import annotations

from flask import Blueprint, Response, jsonify, render_template, request

from app.core.http import json_body
from app.features.clips import service
from app.features.clips.schemas import MAX_CLIP_CHARS

bp = Blueprint("clips", __name__)


@bp.get("/clips")
def clips_page():
    """Serve the editor review page."""
    return render_template("clips.html", active="clips", max_chars=MAX_CLIP_CHARS)


@bp.get("/api/clips/limits")
def limits():
    """Character limits per field, so the browser never hardcodes them."""
    return jsonify(service.limits())


@bp.post("/api/clips/draft")
def draft():
    """Draft headlines, descriptions and captions for one clip."""
    return jsonify(service.draft(json_body()))


@bp.post("/api/clips/validate")
def validate():
    """Check one text against one field's rules."""
    return jsonify(service.validate(json_body()))


@bp.post("/api/clips/regenerate")
def regenerate():
    """Replace one candidate with a fresh alternative."""
    return jsonify(service.regenerate(json_body()))


@bp.post("/api/clips/review")
def review():
    """Save the editor's approve and reject decisions."""
    return jsonify(service.review(json_body()))


@bp.get("/api/clips/export/<clip_id>")
def export(clip_id: str):
    """Download the approved items of one clip as JSON or CSV."""
    fmt = request.args.get("format", "json").lower()
    body, mimetype = service.export(clip_id, fmt)
    if fmt == "csv":
        # utf-8-sig adds a byte-order mark so spreadsheet programs detect UTF-8.
        response = Response(body.encode("utf-8-sig"), mimetype=mimetype)
    else:
        response = Response(body, mimetype=mimetype)
    response.headers["Content-Disposition"] = f'attachment; filename="clip_{clip_id}.{fmt}"'
    # Editor copy should not linger in shared caches.
    response.headers["Cache-Control"] = "no-store"
    return response
