"""Ollama provider: a model running on the developer's own machine.

Ollama exposes a small HTTP API on ``localhost:11434``. There is no quota and
no data leaves the machine, which makes it the natural fallback when a hosted
free tier is exhausted and the right choice for running the full evaluation.

Only the ``/api/chat`` endpoint is used. Structured output is requested by
passing the JSON Schema in the ``format`` field.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.core.errors import LLMBadOutput, LLMRateLimited
from app.core.llm.base import LLMRequest, ProviderReply, unavailable

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class OllamaProvider:
    """Talks to an Ollama server over HTTP."""

    name = "ollama"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._transport = transport  # tests inject httpx.MockTransport here
        # A proxy configured for the internet must not intercept localhost calls.
        self._trust_env = urlparse(self._base_url).hostname not in _LOCAL_HOSTS

    @classmethod
    def from_settings(cls, settings: Settings) -> OllamaProvider:
        return cls(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            timeout_s=settings.llm_timeout_s,
        )

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            timeout=self._timeout_s,
            transport=self._transport,
            trust_env=self._trust_env,
        )

    def complete(self, request: LLMRequest) -> ProviderReply:
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "options": {"temperature": request.temperature, "num_predict": request.max_tokens},
        }
        if request.json_schema is not None:
            payload["format"] = request.json_schema

        try:
            with self._client() as client:
                response = client.post("/api/chat", json=payload)
        except httpx.ConnectError as exc:
            raise unavailable(
                f"Ollama is not reachable at {self._base_url}. Start it with: ollama serve",
                retryable=False,
            ) from exc
        except httpx.TimeoutException as exc:
            raise unavailable(
                f"Ollama did not answer within {self._timeout_s:g} seconds "
                "(the first call after a model loads can be slow).",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise unavailable(
                f"Ollama request failed: {type(exc).__name__}", retryable=True
            ) from exc

        if response.status_code == 404:
            raise unavailable(
                f"Ollama has no model named {self.model!r}. Pull it with: ollama pull {self.model}",
                retryable=False,
            )
        if response.status_code == 429:
            raise LLMRateLimited(detail="Ollama reported too many requests.")
        if response.status_code >= 500:
            raise unavailable(f"Ollama returned HTTP {response.status_code}.", retryable=True)
        if response.status_code >= 400:
            raise unavailable(
                f"Ollama rejected the request (HTTP {response.status_code}): "
                f"{_error_text(response)}",
                retryable=False,
            )

        try:
            data = response.json()
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMBadOutput(detail="Ollama returned an unexpected response body.") from exc
        if not isinstance(text, str) or not text.strip():
            raise LLMBadOutput(detail="Ollama returned an empty reply.")
        usage = {
            "input_tokens": int(data.get("prompt_eval_count") or 0),
            "output_tokens": int(data.get("eval_count") or 0),
        }
        return ProviderReply(text=text, model=str(data.get("model") or self.model), usage=usage)

    def list_models(self) -> list[str]:
        """Names of locally pulled models (used by ``scripts/check_llm.py``)."""
        try:
            with self._client() as client:
                response = client.get("/api/tags")
            response.raise_for_status()
            return sorted(model["name"] for model in response.json().get("models", []))
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise unavailable(
                f"Could not list Ollama models at {self._base_url}: {type(exc).__name__}",
                retryable=False,
            ) from exc


def _error_text(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", ""))[:200]
    except ValueError:
        return response.text[:200]
