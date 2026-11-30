"""Landing page and health check."""

from __future__ import annotations

from flask import Blueprint, jsonify, render_template

from app import runtime
from app.core import db, prompts
from app.core.errors import AppError
from app.core.prompts import PromptError

bp = Blueprint("home", __name__)


@bp.get("/")
def index():
    """Landing page linking to the two tools."""
    return render_template("index.html", active="home")


def _catalog_state(db_ok: bool) -> tuple[bool, bool | None]:
    """Return ``(present, stale)`` for the generated value catalog.

    The catalog records the database version it was generated from. A
    mismatch means the model would be shown out-of-date team names or years.
    """
    try:
        front_matter = prompts.read_front_matter(prompts.VALUE_CATALOG_PROMPT)
    except PromptError:
        return False, None
    if not db_ok:
        return True, None
    try:
        return True, front_matter.get("db_version") != db.db_version()
    except AppError:
        return True, None


@bp.get("/healthz")
def healthz():
    """Liveness and readiness in one small JSON document.

    Reports which provider is configured and whether the database opens. It
    never returns a key; it only says whether one is set.
    """
    settings = runtime.settings()
    db_ok = db.get_db().ping()
    provider = settings.llm_provider
    keys = {"gemini": settings.gemini_api_key, "anthropic": settings.anthropic_api_key}
    catalog_present, catalog_stale = _catalog_state(db_ok)
    return jsonify(
        {
            # A missing or stale catalog file is survivable (the app renders the
            # catalog from the live database), so only the database decides this.
            "status": "ok" if db_ok else "degraded",
            "db_ok": db_ok,
            "provider": provider,
            "model": settings.model_for(provider),
            "fallbacks": list(settings.llm_fallbacks),
            "key_configured": bool(keys[provider]) if provider in keys else None,
            "catalog_present": catalog_present,
            "catalog_stale": catalog_stale,
            "env": settings.app_env,
        }
    )
