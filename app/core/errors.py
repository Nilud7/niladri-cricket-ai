"""Typed application errors and their mapping to JSON error responses.

Every failure a client can see is an :class:`AppError` subclass carrying a
stable machine-readable ``code`` and an HTTP status. Routes never build error
payloads by hand; they raise, and :func:`register_error_handlers` renders the
single shape documented in the API reference::

    {"error": {"code": "...", "message": "for the user", "detail": "optional"}}
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Base class for errors that are safe to describe to the client."""

    code = "internal_error"
    http_status = 500
    default_message = "Something went wrong on our side."

    def __init__(
        self,
        message: str | None = None,
        *,
        detail: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message or self.default_message)
        self.message = message or self.default_message
        self.detail = detail
        self.retry_after = retry_after

    def to_dict(self) -> dict[str, Any]:
        """Render the documented error envelope."""
        return {"error": {"code": self.code, "message": self.message, "detail": self.detail}}


# --- 400: the request itself is wrong ---------------------------------------
class InvalidInput(AppError):
    code = "invalid_input"
    http_status = 400
    default_message = "The request was not valid."


class NotFound(AppError):
    code = "not_found"
    http_status = 404
    default_message = "That resource does not exist."


# --- 422: the request is well-formed but cannot be answered ------------------
class Unanswerable(AppError):
    code = "unanswerable"
    http_status = 422
    default_message = "This question cannot be answered from the available data."


class GuardRejected(AppError):
    """The SQL guard refused a statement. ``detail`` holds the rule that failed."""

    code = "guard_rejected"
    http_status = 422
    default_message = "The generated query was blocked by the safety check."


class QueryFailed(AppError):
    code = "query_failed"
    http_status = 422
    default_message = "The generated query could not be run."


class QueryTimeout(AppError):
    code = "query_timeout"
    http_status = 422
    default_message = "The query took too long and was stopped."


# --- 429: this client is sending too many requests ---------------------------
class RateLimited(AppError):
    code = "rate_limited"
    http_status = 429
    default_message = "Too many requests. Please wait a moment and try again."


# --- 502: the upstream model provider failed after retries and fallbacks -----
class LLMError(AppError):
    code = "llm_error"
    http_status = 502
    default_message = "The language model could not be reached."


class LLMRateLimited(LLMError):
    code = "llm_rate_limited"
    default_message = "The language model's free quota is exhausted for now. Try again shortly."


class LLMUnavailable(LLMError):
    code = "llm_unavailable"
    default_message = "The language model is unavailable right now."


class LLMBadOutput(LLMError):
    code = "llm_bad_output"
    default_message = "The language model returned an unusable reply."


class ProviderDisabled(LLMError):
    code = "provider_disabled"
    default_message = "This model provider is not enabled."


# --- 500: our own deployment is broken ---------------------------------------
class DatabaseUnavailable(AppError):
    code = "database_unavailable"
    http_status = 500
    default_message = "The cricket database is not available. Has it been built?"


class ServiceMisconfigured(AppError):
    code = "service_misconfigured"
    http_status = 500
    default_message = "The service is not configured correctly."


def register_error_handlers(app: Flask) -> None:
    """Attach handlers so every error leaves the app in the documented shape."""

    @app.errorhandler(AppError)
    def _handle_app_error(error: AppError):
        response = jsonify(error.to_dict())
        response.status_code = error.http_status
        if error.retry_after is not None:
            response.headers["Retry-After"] = str(max(1, int(error.retry_after)))
        if error.http_status >= 500:
            logger.warning("app error %s: %s (%s)", error.code, error.message, error.detail)
        return response

    @app.errorhandler(HTTPException)
    def _handle_http_exception(error: HTTPException):
        # Framework-level failures (404, 405, 413, 415...) get the same envelope.
        status = error.code or 500
        code = {
            400: "invalid_input",
            404: "not_found",
            405: "method_not_allowed",
            413: "payload_too_large",
            415: "unsupported_media_type",
            429: "rate_limited",
        }.get(status, "http_error")
        message = (
            RateLimited.default_message if status == 429 else (error.description or error.name)
        )
        response = jsonify({"error": {"code": code, "message": message, "detail": None}})
        response.status_code = status
        # Flask-Limiter attaches Retry-After to its own response object.
        original = error.get_response()
        if "Retry-After" in original.headers:
            response.headers["Retry-After"] = original.headers["Retry-After"]
        return response

    @app.errorhandler(Exception)
    def _handle_unexpected(error: Exception):
        # Never leak internals to the client; the traceback goes to the log only.
        logger.exception("unhandled exception: %s", type(error).__name__)
        response = jsonify(AppError().to_dict())
        response.status_code = 500
        return response
