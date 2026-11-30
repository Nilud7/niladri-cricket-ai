"""LLM adapter: the single doorway between features and any language model.

Features call :func:`generate` and nothing else. They never import a provider
SDK and never know which provider answered. That indirection (the *adapter
pattern*) is what lets the same code run on Gemini's free tier, on a local
Ollama model, or on a scripted fake in tests, selected purely by configuration.

What ``generate`` adds on top of a raw provider call:

* **Retry with exponential backoff and jitter** on rate limits (429) and
  transient failures (timeouts, 5xx).
* **Fallback chain.** When a provider is exhausted, the next one in
  ``LLM_FALLBACKS`` is tried.
* **Structured output.** When a schema is given, the provider's JSON mode is
  used and the reply is parsed and validated. An unusable reply gets exactly
  one automatic retry, then raises :class:`LLMBadOutput`.
* **Bookkeeping.** Every call is recorded on the request trace for logs and
  for the ``llm`` block in API responses.

Adding a provider is one new file implementing ``Provider`` plus one line in
``PROVIDER_FACTORIES``.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

from app.config import Settings
from app.core.errors import (
    LLMBadOutput,
    LLMError,
    LLMRateLimited,
    LLMUnavailable,
    ProviderDisabled,
)
from app.core.llm.anthropic_stub import AnthropicStub
from app.core.llm.base import LLMRequest, LLMResult, Provider, ProviderReply
from app.core.llm.fake import FakeProvider
from app.core.llm.gemini import GeminiProvider
from app.core.llm.ollama import OllamaProvider
from app.core.logging import current_trace
from app.core.validators.json_schema import parse_json_reply, to_provider_schema, validate_reply

__all__ = [
    "PROVIDER_FACTORIES",
    "FakeProvider",
    "LLMClient",
    "LLMRequest",
    "LLMResult",
    "Provider",
    "ProviderReply",
    "configure",
    "generate",
    "get_client",
]

# The provider registry. One line per provider.
PROVIDER_FACTORIES: dict[str, Callable[[Settings], Provider]] = {
    "gemini": GeminiProvider.from_settings,
    "ollama": OllamaProvider.from_settings,
    "anthropic": AnthropicStub.from_settings,
    "fake": FakeProvider.from_settings,
}

_BACKOFF_BASE_S = 1.0
_BACKOFF_CAP_S = 8.0
# A web request cannot sit and wait for a long quota window; beyond this we
# give up on the provider and let the client (or the eval runner) wait instead.
_MAX_INLINE_WAIT_S = 10.0
_BAD_OUTPUT_RETRIES = 1

JsonSchema = dict[str, Any] | type[BaseModel]


class LLMClient:
    """Provider-agnostic model client with retries, fallbacks and validation."""

    def __init__(
        self,
        settings: Settings,
        *,
        providers: Mapping[str, Provider] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        """
        Args:
            settings: Supplies the provider chain, retry count and timeouts.
            providers: Pre-built providers keyed by name. Tests pass fakes
                here; in production providers are built lazily from the
                registry on first use.
            sleep: Injected so tests do not actually wait during backoff.
            jitter: Returns a float in [0, 1); injected for deterministic tests.
        """
        self._settings = settings
        self._providers: dict[str, Provider] = dict(providers or {})
        self._sleep = sleep
        self._jitter = jitter

    # -- provider lookup ---------------------------------------------------
    def provider(self, name: str) -> Provider:
        """Return the provider called ``name``, building it on first use."""
        if name not in self._providers:
            factory = PROVIDER_FACTORIES.get(name)
            if factory is None:
                raise ProviderDisabled(detail=f"Unknown provider {name!r}.")
            self._providers[name] = factory(self._settings)
        return self._providers[name]

    # -- public API --------------------------------------------------------
    def generate(
        self,
        system: str,
        user: str,
        *,
        json_schema: JsonSchema | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        provider: str | None = None,
    ) -> LLMResult:
        """Run one model call through the provider chain.

        Args:
            system: Instructions for the model (always from ``prompts/``).
            user: The data to act on. Features pass a JSON document here.
            json_schema: A pydantic model class (preferred) or a raw JSON
                Schema dict. With a model class the reply is fully validated
                and returned as a dict in ``LLMResult.parsed``.
            temperature: Sampling temperature; 0 for repeatable output.
            max_tokens: Upper bound on visible output tokens.
            provider: Force one provider and disable fallbacks (used by the
                evaluation runner to measure providers separately).

        Raises:
            LLMBadOutput: The reply was unusable twice in a row.
            LLMRateLimited | LLMUnavailable | ProviderDisabled: Every provider
                in the chain failed; the primary provider's error is raised
                with ``detail`` summarising all of them.
        """
        schema_dict = (
            to_provider_schema(json_schema)
            if isinstance(json_schema, type) and issubclass(json_schema, BaseModel)
            else json_schema
        )
        request = LLMRequest(
            system=system,
            user=user,
            json_schema=schema_dict,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        chain = (provider,) if provider else self._settings.provider_chain
        started = time.perf_counter()
        attempts = 0
        failures: list[tuple[str, LLMError]] = []

        for name in chain:
            try:
                reply, parsed, used = self._call_provider(self.provider(name), request, json_schema)
            except LLMBadOutput as exc:
                # Deliberately no fallback: bad output is a prompt or model
                # problem, and hiding it behind another provider would mask it.
                attempts += getattr(exc, "attempts", 1)
                current_trace().record_llm_failure(attempts)
                raise
            except (LLMRateLimited, LLMUnavailable, ProviderDisabled) as exc:
                attempts += getattr(exc, "attempts", 0)
                failures.append((name, exc))
                continue
            attempts += used
            result = LLMResult(
                text=reply.text,
                parsed=parsed,
                provider=name,
                model=reply.model,
                latency_ms=int((time.perf_counter() - started) * 1000),
                usage=reply.usage,
                attempts=attempts,
            )
            current_trace().record_llm(result.provider, result.model, attempts)
            return result

        current_trace().record_llm_failure(attempts)
        raise self._combine_failures(failures)

    # -- internals ---------------------------------------------------------
    def _call_provider(
        self, provider: Provider, request: LLMRequest, schema: JsonSchema | None
    ) -> tuple[ProviderReply, Any, int]:
        """Call one provider with retries. Returns ``(reply, parsed, attempts)``."""
        attempts = 0
        transport_retries = 0
        bad_output_retries = 0
        while True:
            attempts += 1
            try:
                reply = provider.complete(request)
                parsed = self._parse(reply.text, schema) if schema is not None else None
                return reply, parsed, attempts
            except LLMBadOutput as exc:
                if bad_output_retries < _BAD_OUTPUT_RETRIES:
                    bad_output_retries += 1
                    continue
                exc.attempts = attempts  # type: ignore[attr-defined]
                raise
            except (LLMRateLimited, LLMUnavailable) as exc:
                delay = self._retry_delay(exc, transport_retries)
                if delay is None:
                    exc.attempts = attempts  # type: ignore[attr-defined]
                    raise
                transport_retries += 1
                self._sleep(delay)
            except ProviderDisabled as exc:
                exc.attempts = attempts - 1  # type: ignore[attr-defined]
                raise

    def _retry_delay(self, exc: LLMError, retries_so_far: int) -> float | None:
        """Seconds to wait before retrying, or ``None`` to stop retrying."""
        if retries_so_far >= self._settings.llm_max_retries:
            return None
        if not getattr(exc, "retryable", True):
            return None
        if exc.retry_after is not None and exc.retry_after > _MAX_INLINE_WAIT_S:
            return None
        # Exponential backoff: 1s, 2s, 4s ... capped, plus up to 50% jitter so
        # that many clients hitting the same limit do not retry in lockstep.
        backoff = min(_BACKOFF_CAP_S, _BACKOFF_BASE_S * (2**retries_so_far))
        delay = backoff * (1 + 0.5 * self._jitter())
        if exc.retry_after is not None:
            delay = max(delay, float(exc.retry_after))
        return delay

    @staticmethod
    def _parse(text: str, schema: JsonSchema) -> Any:
        try:
            return validate_reply(parse_json_reply(text), schema)
        except ValueError as exc:
            raise LLMBadOutput(detail=str(exc)) from exc

    @staticmethod
    def _combine_failures(failures: list[tuple[str, LLMError]]) -> LLMError:
        """Raise the primary provider's error, annotated with the whole chain."""
        if not failures:
            return LLMUnavailable(detail="No model provider is configured.")
        _, primary = failures[0]
        summary = " | ".join(f"{name}: {error.detail or error.message}" for name, error in failures)
        combined = type(primary)(detail=summary, retry_after=primary.retry_after)
        return combined


# --------------------------------------------------------------------------
# Process-wide default client
# --------------------------------------------------------------------------
_default: LLMClient | None = None


def configure(settings: Settings, *, client: LLMClient | None = None) -> LLMClient:
    """Install the process-wide client (called by ``create_app``)."""
    global _default
    _default = client or LLMClient(settings)
    return _default


def get_client() -> LLMClient:
    if _default is None:
        raise LLMUnavailable(detail="The LLM client was used before it was configured.")
    return _default


def generate(
    system: str,
    user: str,
    *,
    json_schema: JsonSchema | None = None,
    temperature: float = 0.0,
    max_tokens: int = 1024,
    provider: str | None = None,
) -> LLMResult:
    """Module-level entry point used by every feature. See :meth:`LLMClient.generate`."""
    return get_client().generate(
        system,
        user,
        json_schema=json_schema,
        temperature=temperature,
        max_tokens=max_tokens,
        provider=provider,
    )
