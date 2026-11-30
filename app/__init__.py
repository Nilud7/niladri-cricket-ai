"""Cricket AI by Niladri Deb: a natural-language stats assistant and a clip copy drafter.

:func:`create_app` is the application factory. Building the app inside a
function (instead of at import time) lets tests create isolated instances with
their own settings, and lets ``flask --app app run`` and gunicorn share one
entry point.
"""

from __future__ import annotations

from flask import Flask

from app import runtime
from app.config import Settings, get_settings
from app.core.errors import register_error_handlers
from app.core.llm import LLMClient
from app.core.logging import init_request_logging
from app.core.security import init_security

__all__ = ["create_app"]


def create_app(settings: Settings | None = None, *, llm_client: LLMClient | None = None) -> Flask:
    """Build and configure the Flask application.

    Args:
        settings: Configuration to use. Defaults to the environment (and
            ``.env``), read once.
        llm_client: A pre-built LLM client. Tests pass one wired to fake
            providers so that no test touches the network.
    """
    settings = runtime.init(settings or get_settings(), llm_client=llm_client)

    app = Flask(__name__)
    # Return non-ASCII text (player names, Hindi glosses) as-is, not \\u escapes.
    app.json.ensure_ascii = False  # type: ignore[attr-defined]
    app.config["TEMPLATES_AUTO_RELOAD"] = settings.app_env == "dev"

    init_request_logging(app)
    register_error_handlers(app)
    app.extensions["limiter"] = init_security(app, settings)

    @app.context_processor
    def _template_globals() -> dict[str, object]:
        """Values every page needs."""
        return {
            "offline_demo": settings.llm_provider == "fake",
            "provider_name": settings.llm_provider,
        }

    # One blueprint per feature. Imported here, after runtime.init(), so that
    # importing a feature module can never run before configuration exists.
    from app.features.clips.routes import bp as clips_bp
    from app.features.home.routes import bp as home_bp
    from app.features.stats.routes import bp as stats_bp

    app.register_blueprint(home_bp)
    app.register_blueprint(stats_bp)
    app.register_blueprint(clips_bp)
    return app
