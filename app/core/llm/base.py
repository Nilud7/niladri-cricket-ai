"""Shared types for the LLM adapter.

A *provider* is a small class that knows how to talk to one model service. It
implements the :class:`Provider` protocol: take a :class:`LLMRequest`, return a
:class:`ProviderReply`, and translate that service's failures into the typed
errors in ``app/core/errors.py``. Everything provider-independent (retries,
fallbacks, JSON validation, bookkeeping) lives in ``app/core/llm/__init__.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.core.errors import LLMUnavailable


@dataclass(frozen=True)
class LLMRequest:
    """One model call, expressed without reference to any provider."""

    system: str
    user: str
    json_schema: dict[str, Any] | None = None
    temperature: float = 0.0
    max_tokens: int = 1024


@dataclass(frozen=True)
class ProviderReply:
    """What a provider returns: raw text plus token accounting."""

    text: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMResult:
    """The value returned by :func:`app.core.llm.generate`.

    Attributes:
        text: Raw model output.
        parsed: Validated JSON (a ``dict``) when a schema was requested.
        provider: Name of the provider that produced the reply.
        model: Model identifier reported by the provider.
        latency_ms: Wall-clock time for the whole call, including retries.
        usage: Token counts when the provider reports them.
        attempts: Provider invocations made, counting retries and fallbacks.
    """

    text: str
    parsed: Any | None
    provider: str
    model: str
    latency_ms: int
    usage: dict[str, int] = field(default_factory=dict)
    attempts: int = 1


@runtime_checkable
class Provider(Protocol):
    """Interface every model provider implements."""

    name: str
    model: str

    def complete(self, request: LLMRequest) -> ProviderReply:
        """Send one request and return the reply.

        Raises:
            LLMRateLimited: Quota or rate limit hit (HTTP 429).
            LLMUnavailable: Network error, timeout, 5xx or bad configuration.
            ProviderDisabled: The provider is a stub or switched off.
            LLMBadOutput: The service answered but the reply is unusable.
        """
        ...


def unavailable(message: str, *, retryable: bool) -> LLMUnavailable:
    """Build an :class:`LLMUnavailable` tagged as worth retrying or not.

    A timeout or a 503 may succeed on the next attempt. A missing API key or
    an unknown model never will, so the adapter skips straight to the next
    provider instead of sleeping through pointless retries.
    """
    error = LLMUnavailable(detail=message)
    error.retryable = retryable  # type: ignore[attr-defined]
    return error
