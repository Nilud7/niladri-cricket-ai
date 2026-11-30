"""HTTP edge hardening: security headers, rate limiting and proxy handling.

The app has no accounts, sessions or cookies, which removes whole classes of
risk. What remains at the edge is handled here:

* **Security headers.** A strict Content-Security-Policy means the pages can
  only load scripts and styles from this origin, so even if model output were
  ever rendered unsafely it could not pull in outside code.
* **Rate limiting.** Every ``/api/*`` route shares one per-client budget,
  which protects the free model quota from a single noisy visitor.
* **Proxy awareness.** Behind a reverse proxy the client address arrives in
  ``X-Forwarded-For``. That header is trusted only when the operator says how
  many proxies sit in front of the app.
"""

from __future__ import annotations

from flask import Flask, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import Settings

API_PREFIX = "/api/"
# Enough for a 4,000-character clip in any script plus context, with headroom.
MAX_REQUEST_BYTES = 64 * 1024


def init_security(app: Flask, settings: Settings) -> Limiter:
    """Apply request limits, headers and rate limiting to ``app``."""
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES

    if settings.trusted_proxy_hops > 0:
        # Without this, every visitor behind the proxy would share one address
        # (and one rate-limit bucket). With it set too high, a client could
        # forge the header, so the default is to trust nothing.
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app, x_for=settings.trusted_proxy_hops, x_proto=settings.trusted_proxy_hops
        )

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        application_limits=[settings.rate_limit],
        # In-memory counters are per process. That is right for a single-worker
        # demo; a multi-worker deployment would point this at Redis instead.
        storage_uri="memory://",
        headers_enabled=True,
    )

    @limiter.request_filter
    def _only_limit_api() -> bool:
        """Pages and static files are cheap; only API calls spend quota."""
        return not request.path.startswith(API_PREFIX)

    csp = "; ".join(
        [
            "default-src 'self'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self' data:",
            "connect-src 'self'",
            "base-uri 'none'",
            "form-action 'self'",
            "object-src 'none'",
            f"frame-ancestors {settings.frame_ancestors}",
        ]
    )

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("Content-Security-Policy", csp)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        if settings.frame_ancestors.strip() == "'none'":
            response.headers.setdefault("X-Frame-Options", "DENY")
        if request.path.startswith(API_PREFIX):
            # API responses can contain pasted clip text; keep them out of caches.
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    return limiter
