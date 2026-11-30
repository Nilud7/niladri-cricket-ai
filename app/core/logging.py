"""Structured request logging and the per-request trace.

Two responsibilities live here:

1. A :class:`RequestTrace` stored in a ``ContextVar``. The LLM adapter and the
   prompt loader record what they did into the current trace, so features do
   not have to thread bookkeeping through every call.
2. A JSON log formatter and Flask hooks that emit exactly one line per request
   with route, provider, model, prompt versions, LLM call count and latency.

Secrets are redacted defensively: even if a key ends up inside an exception
message from a provider SDK, it is masked before the line is written.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from flask import Flask, g, request

from app.config import Settings

REQUEST_LOGGER = "cricket_ai.request"
_REDACTED = "***redacted***"


@dataclass
class RequestTrace:
    """Mutable record of what happened while serving one request."""

    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    llm_calls: int = 0
    llm_attempts: int = 0
    providers: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    prompt_versions: dict[str, int] = field(default_factory=dict)
    timings_ms: dict[str, int] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)

    def record_llm(self, provider: str, model: str, attempts: int) -> None:
        """Called by the LLM adapter after every successful ``generate()``."""
        self.llm_calls += 1
        self.llm_attempts += attempts
        self.providers.append(provider)
        self.models.append(model)

    def record_llm_failure(self, attempts: int) -> None:
        """A failed ``generate()`` still consumed provider attempts (and quota)."""
        self.llm_calls += 1
        self.llm_attempts += attempts

    def record_prompt(self, name: str, version: int) -> None:
        self.prompt_versions[name] = version

    def bump(self, counter: str) -> None:
        """Count a pipeline event such as a guard rejection or a repair call."""
        self.counters[counter] = self.counters.get(counter, 0) + 1

    def add_timing(self, stage: str, elapsed_ms: int) -> None:
        self.timings_ms[stage] = self.timings_ms.get(stage, 0) + elapsed_ms

    @contextmanager
    def timed(self, stage: str) -> Iterator[None]:
        """Accumulate wall-clock time for a named pipeline stage."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.add_timing(stage, int((time.perf_counter() - started) * 1000))

    def llm_metadata(self) -> dict[str, Any]:
        """The ``llm`` object returned to API clients."""
        return {
            "provider": self.providers[-1] if self.providers else None,
            "model": self.models[-1] if self.models else None,
            "calls": self.llm_calls,
            "attempts": self.llm_attempts,
        }


_current_trace: ContextVar[RequestTrace | None] = ContextVar("cricket_ai_trace", default=None)


def current_trace() -> RequestTrace:
    """Return the active trace, creating a detached one outside a request."""
    trace = _current_trace.get()
    if trace is None:
        trace = RequestTrace()
        _current_trace.set(trace)
    return trace


@contextmanager
def trace_scope() -> Iterator[RequestTrace]:
    """Run a block with a fresh trace (used by scripts, evals and tests)."""
    trace = RequestTrace()
    token = _current_trace.set(trace)
    try:
        yield trace
    finally:
        _current_trace.reset(token)


class _Redactor:
    """Masks configured secret values anywhere in a log record."""

    def __init__(self, secrets: Iterable[str]) -> None:
        # Very short values would cause false positives; real keys are long.
        self._secrets = tuple(s for s in secrets if len(s) >= 6)

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, _REDACTED)
        return text


_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


class JsonFormatter(logging.Formatter):
    """Render each record as a single JSON object on one line."""

    def __init__(self, redact: _Redactor) -> None:
        super().__init__()
        self._redact = redact

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            # Terminal colour codes (Werkzeug's banner) are noise in JSON.
            "message": _ANSI_ESCAPE.sub("", record.getMessage()),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return self._redact(json.dumps(payload, ensure_ascii=False, default=str))


def configure_logging(settings: Settings) -> None:
    """Install the JSON log handler on the root logger (idempotent).

    Only a handler installed by an earlier call is replaced. Handlers added
    by anything else (a test runner capturing logs, a hosting platform) are
    left alone.
    """
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter(_Redactor(settings.secret_values())))
    handler.cricket_ai_handler = True  # type: ignore[attr-defined]
    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, "cricket_ai_handler", False):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(getattr(logging, settings.log_level, logging.INFO))
    # sqlglot warns whenever it meets a statement it parses as a generic
    # command; the SQL guard rejects those anyway, so the warning is noise.
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    # Werkzeug's access log would duplicate our own request line, but its
    # start-up messages ("Running on http://...") must stay visible.
    werkzeug_logger = logging.getLogger("werkzeug")
    werkzeug_logger.setLevel(logging.INFO)
    if not any(isinstance(f, _DropAccessLog) for f in werkzeug_logger.filters):
        werkzeug_logger.addFilter(_DropAccessLog())
    # httpx (and httpx2, used by google-genai) logs every request URL at INFO;
    # google_genai logs an "AFC is enabled" line per call. Both are noise: our
    # own request line already records provider, attempts and timings.
    for noisy in ("httpx", "httpx2", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class _DropAccessLog(logging.Filter):
    """Drop Werkzeug's per-request access lines; keep everything else.

    Werkzeug builds access lines as ``"<client> - - [<time>] <request>"`` at
    INFO level; start-up messages and errors never contain that marker.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.levelno == logging.INFO and " - - [" in str(record.msg))


def init_request_logging(app: Flask) -> None:
    """Start a trace before each request and log one line after it."""
    request_logger = logging.getLogger(REQUEST_LOGGER)

    @app.before_request
    def _start_trace() -> None:
        trace = RequestTrace()
        g.trace_token = _current_trace.set(trace)
        g.trace = trace
        g.started_at = time.perf_counter()

    @app.after_request
    def _log_request(response):
        trace: RequestTrace | None = g.get("trace")
        if trace is None:  # before_request did not run (very early failure)
            return response
        latency_ms = int((time.perf_counter() - g.started_at) * 1000)
        response.headers["X-Request-ID"] = trace.request_id
        request_logger.info(
            "request",
            extra={
                "fields": {
                    "request_id": trace.request_id,
                    "method": request.method,
                    # The URL rule, not the raw path, so ids do not explode cardinality.
                    "route": request.url_rule.rule if request.url_rule else request.path,
                    "status": response.status_code,
                    "latency_ms": latency_ms,
                    "provider": trace.providers[-1] if trace.providers else None,
                    "model": trace.models[-1] if trace.models else None,
                    "prompt_versions": trace.prompt_versions,
                    "llm_calls": trace.llm_calls,
                    "llm_attempts": trace.llm_attempts,
                    "timings_ms": trace.timings_ms,
                    "counters": trace.counters,
                }
            },
        )
        return response

    @app.teardown_request
    def _end_trace(_exc: BaseException | None) -> None:
        token = g.pop("trace_token", None)
        if token is not None:
            try:
                _current_trace.reset(token)
            except ValueError:
                # Teardown ran in a different context (streamed response); the
                # variable is already out of scope there, so just clear it.
                _current_trace.set(None)
