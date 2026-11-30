"""Gemini provider (Google AI Studio free tier) through the ``google-genai`` SDK.

Notes that explain the less obvious choices below:

* **Model name is configuration.** Google renames and retires models often, so
  nothing here hardcodes one; ``GEMINI_MODEL`` must be set.
* **Thinking tokens count against the output cap.** Gemini's
  ``max_output_tokens`` covers the model's hidden reasoning as well as the
  visible reply, so a small cap can produce an empty or cut-off answer. The
  wrapper therefore never asks for fewer than ``GEMINI_MIN_OUTPUT_TOKENS`` and
  exposes ``GEMINI_THINKING_LEVEL`` as the intended way to reduce cost.
* **Parameters differ by model.** Newer Flash models deprecate ``temperature``
  and reject some thinking levels. If the API answers 400 and names one of
  those parameters, the wrapper drops it and retries once, then remembers the
  decision for the rest of the process.
* **Free-tier data use.** Google may use free-tier prompts to improve its
  products. Only public Cricsheet data and editor-pasted clip text should be
  sent here; see the README.

The SDK is imported lazily so that importing this module (and therefore the
whole app) never requires network access or a configured key.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.config import Settings
from app.core.errors import LLMBadOutput, LLMError, LLMRateLimited
from app.core.llm.base import LLMRequest, ProviderReply, unavailable

_RETRY_DELAY = re.compile(r"^(\d+(?:\.\d+)?)s$")
_MAX_PARAMETER_DOWNGRADES = 2


class GeminiProvider:
    """Calls ``client.models.generate_content`` and normalises the outcome."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_s: float,
        thinking_level: str = "",
        min_output_tokens: int = 4096,
        client: Any | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._thinking_level = thinking_level
        self._min_output_tokens = min_output_tokens
        self._client = client  # tests inject a stand-in with the same call shape
        self._send_temperature = True
        self._send_thinking = bool(thinking_level)

    @classmethod
    def from_settings(cls, settings: Settings) -> GeminiProvider:
        return cls(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            timeout_s=settings.llm_timeout_s,
            thinking_level=settings.gemini_thinking_level,
            min_output_tokens=settings.gemini_min_output_tokens,
        )

    # -- client ------------------------------------------------------------
    def _get_client(self) -> Any:
        if not self.model:
            raise unavailable(
                "GEMINI_MODEL is not set. Put a current Flash-class model name in .env "
                "(python -m scripts.check_llm --list shows the names your key can use).",
                retryable=False,
            )
        if self._client is None:
            if not self._api_key:
                raise unavailable(
                    "GEMINI_API_KEY is not set. Create a free key in Google AI Studio "
                    "and add it to .env.",
                    retryable=False,
                )
            from google import genai
            from google.genai import types

            self._client = genai.Client(
                api_key=self._api_key,
                # The SDK expects milliseconds.
                http_options=types.HttpOptions(timeout=int(self._timeout_s * 1000)),
            )
        return self._client

    def _build_config(self, request: LLMRequest) -> Any:
        from google.genai import types

        options: dict[str, Any] = {
            "system_instruction": request.system,
            "max_output_tokens": max(request.max_tokens, self._min_output_tokens),
        }
        if self._send_temperature:
            options["temperature"] = request.temperature
        if self._send_thinking:
            options["thinking_config"] = types.ThinkingConfig(thinking_level=self._thinking_level)
        if request.json_schema is not None:
            options["response_mime_type"] = "application/json"
            options["response_json_schema"] = request.json_schema
        return types.GenerateContentConfig(**options)

    # -- request -----------------------------------------------------------
    def complete(self, request: LLMRequest) -> ProviderReply:
        from google.genai import errors

        client = self._get_client()
        response = None
        for _ in range(_MAX_PARAMETER_DOWNGRADES + 1):
            config = self._build_config(request)
            try:
                response = client.models.generate_content(
                    model=self.model, contents=request.user, config=config
                )
                break
            except errors.APIError as exc:
                if self._downgrade_parameters(exc):
                    continue
                raise self._translate(exc) from exc
            except httpx.TimeoutException as exc:
                raise unavailable(
                    f"Gemini did not answer within {self._timeout_s:g} seconds.", retryable=True
                ) from exc
            except (httpx.HTTPError, OSError) as exc:
                raise unavailable(
                    f"Could not reach Gemini: {type(exc).__name__}", retryable=True
                ) from exc
        if response is None:
            raise unavailable("Gemini kept rejecting the request parameters.", retryable=False)

        finish_reason = _finish_reason(response)
        text = getattr(response, "text", None)
        if not text or not str(text).strip():
            raise LLMBadOutput(detail=f"Gemini returned no text (finish reason: {finish_reason}).")
        if finish_reason == "MAX_TOKENS":
            raise LLMBadOutput(
                detail="Gemini stopped at the output token cap, so the reply is incomplete. "
                "Raise GEMINI_MIN_OUTPUT_TOKENS or lower GEMINI_THINKING_LEVEL."
            )
        return ProviderReply(
            text=str(text),
            model=str(getattr(response, "model_version", None) or self.model),
            usage=_usage(response),
        )

    def _downgrade_parameters(self, exc: Any) -> bool:
        """Drop an optional parameter the model rejected. Returns True to retry."""
        if getattr(exc, "code", None) != 400:
            return False
        message = str(getattr(exc, "message", "") or "").lower()
        if self._send_temperature and "temperature" in message:
            self._send_temperature = False
            return True
        if self._send_thinking and "thinking" in message:
            self._send_thinking = False
            return True
        return False

    def _translate(self, exc: Any) -> LLMError:
        """Map an SDK ``APIError`` onto the application's typed errors."""
        code = getattr(exc, "code", None)
        status = getattr(exc, "status", None) or "error"
        message = " ".join(str(getattr(exc, "message", "") or "").split())[:300]
        if code == 429:
            return LLMRateLimited(
                detail=f"Gemini free-tier quota or rate limit reached ({status}). "
                "Per-minute limits clear within a minute; daily limits reset at midnight Pacific.",
                retry_after=_retry_after(getattr(exc, "details", None)),
            )
        if code in (401, 403):
            return unavailable(
                f"Gemini rejected the API key (HTTP {code}). Check GEMINI_API_KEY.",
                retryable=False,
            )
        if code == 404:
            return unavailable(
                f"Gemini has no model named {self.model!r}. Check GEMINI_MODEL "
                "(python -m scripts.check_llm --list shows valid names).",
                retryable=False,
            )
        if code == 400:
            return unavailable(f"Gemini rejected the request: {message}", retryable=False)
        if code == 408 or (isinstance(code, int) and code >= 500):
            return unavailable(f"Gemini returned HTTP {code} ({status}).", retryable=True)
        return unavailable(f"Gemini returned HTTP {code} ({status}).", retryable=False)

    def list_models(self) -> list[str]:
        """Model names this key can call (used by ``scripts/check_llm.py``)."""
        from google.genai import errors

        client = self._get_client() if self.model else self._client_without_model_check()
        try:
            names = []
            for model in client.models.list():
                actions = getattr(model, "supported_actions", None) or []
                if not actions or "generateContent" in actions:
                    names.append(str(model.name).removeprefix("models/"))
            return sorted(names)
        except errors.APIError as exc:
            raise self._translate(exc) from exc
        except (httpx.HTTPError, OSError) as exc:
            raise unavailable(
                f"Could not reach Gemini: {type(exc).__name__}", retryable=False
            ) from exc

    def _client_without_model_check(self) -> Any:
        """Listing models must work before GEMINI_MODEL has been chosen."""
        self.model, original = "placeholder", self.model
        try:
            return self._get_client()
        finally:
            self.model = original


def _finish_reason(response: Any) -> str:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return "NO_CANDIDATES"
    reason = getattr(candidates[0], "finish_reason", None)
    return str(getattr(reason, "name", reason) or "UNKNOWN")


def _usage(response: Any) -> dict[str, int]:
    metadata = getattr(response, "usage_metadata", None)
    if metadata is None:
        return {}
    return {
        "input_tokens": int(getattr(metadata, "prompt_token_count", 0) or 0),
        "output_tokens": int(getattr(metadata, "candidates_token_count", 0) or 0),
        "thinking_tokens": int(getattr(metadata, "thoughts_token_count", 0) or 0),
    }


def _retry_after(details: Any) -> int | None:
    """Extract ``RetryInfo.retryDelay`` (for example ``"34s"``) from an error body."""
    try:
        entries = details.get("error", details).get("details", [])
        for entry in entries:
            match = _RETRY_DELAY.match(str(entry.get("retryDelay", "")))
            if match:
                return max(1, round(float(match.group(1))))
    except AttributeError:
        return None
    return None
