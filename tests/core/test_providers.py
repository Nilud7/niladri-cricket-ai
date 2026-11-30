"""Provider wrappers: request shape and error translation.

The real services are never contacted. Ollama is tested through httpx's
``MockTransport``; Gemini through a stand-in object with the same call shape
as the SDK client. These tests pin down what we send and how each failure is
mapped to a typed error. They cannot prove that the live services still
behave this way, which is what ``python -m scripts.check_llm`` is for.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors

from app.core.errors import LLMBadOutput, LLMRateLimited, LLMUnavailable
from app.core.llm.base import LLMRequest
from app.core.llm.gemini import GeminiProvider
from app.core.llm.ollama import OllamaProvider

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
REQUEST = LLMRequest(
    system="be brief", user="hello", json_schema=SCHEMA, temperature=0.0, max_tokens=64
)


# ------------------------------------------------------------------ Ollama
def ollama_with(handler) -> OllamaProvider:
    return OllamaProvider(
        base_url="http://localhost:11434",
        model="qwen2.5:7b",
        timeout_s=5,
        transport=httpx.MockTransport(handler),
    )


def test_ollama_sends_chat_request_with_schema_and_options():
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5:7b",
                "message": {"content": '{"a": "x"}'},
                "prompt_eval_count": 12,
                "eval_count": 5,
            },
        )

    reply = ollama_with(handler).complete(REQUEST)
    assert seen["url"] == "http://localhost:11434/api/chat"
    body = seen["body"]
    assert body["model"] == "qwen2.5:7b" and body["stream"] is False
    assert body["format"] == SCHEMA
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "hello"},
    ]
    assert body["options"] == {"temperature": 0.0, "num_predict": 64}
    assert reply.text == '{"a": "x"}'
    assert reply.usage == {"input_tokens": 12, "output_tokens": 5}


def test_ollama_omits_format_for_plain_text():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "format" not in json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "hi"}})

    assert ollama_with(handler).complete(LLMRequest(system="s", user="u")).text == "hi"


def test_ollama_not_running_is_unavailable_and_not_retried():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(LLMUnavailable) as error:
        ollama_with(handler).complete(REQUEST)
    assert error.value.retryable is False  # type: ignore[attr-defined]
    assert "ollama serve" in (error.value.detail or "")


def test_ollama_timeout_is_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMUnavailable) as error:
        ollama_with(handler).complete(REQUEST)
    assert error.value.retryable is True  # type: ignore[attr-defined]


def test_ollama_missing_model_tells_the_user_how_to_pull_it():
    provider = ollama_with(lambda request: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(LLMUnavailable) as error:
        provider.complete(REQUEST)
    assert "ollama pull qwen2.5:7b" in (error.value.detail or "")


@pytest.mark.parametrize(
    ("status", "expected", "retryable"),
    [(429, LLMRateLimited, None), (500, LLMUnavailable, True), (400, LLMUnavailable, False)],
)
def test_ollama_http_errors_are_translated(status, expected, retryable):
    provider = ollama_with(lambda request: httpx.Response(status, json={"error": "nope"}))
    with pytest.raises(expected) as error:
        provider.complete(REQUEST)
    if retryable is not None:
        assert error.value.retryable is retryable  # type: ignore[attr-defined]


@pytest.mark.parametrize("body", [{"unexpected": True}, {"message": {"content": "   "}}])
def test_ollama_unusable_body_is_bad_output(body):
    provider = ollama_with(lambda request: httpx.Response(200, json=body))
    with pytest.raises(LLMBadOutput):
        provider.complete(REQUEST)


def test_ollama_lists_pulled_models():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}, {"name": "gemma"}]})

    assert ollama_with(handler).list_models() == ["gemma", "qwen2.5:7b"]


# ------------------------------------------------------------------ Gemini
class StubModels:
    """Stands in for ``client.models`` and replays scripted outcomes."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def gemini_response(text: str | None, finish: str = "STOP") -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        model_version="gemini-test-001",
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))],
        usage_metadata=SimpleNamespace(
            prompt_token_count=20, candidates_token_count=7, thoughts_token_count=3
        ),
    )


def api_error(code: int, message: str, details: list[dict[str, Any]] | None = None) -> Exception:
    body = {"error": {"code": code, "message": message, "status": "ERR", "details": details or []}}
    return genai_errors.APIError(code, body)


def gemini_with(outcomes: list[Any], **overrides: Any) -> tuple[GeminiProvider, StubModels]:
    models = StubModels(outcomes)
    options = {
        "api_key": "test-key",
        "model": "gemini-test",
        "timeout_s": 5,
        "client": SimpleNamespace(models=models),
    }
    options.update(overrides)
    return GeminiProvider(**options), models


def test_gemini_sends_system_instruction_schema_and_token_floor():
    provider, models = gemini_with([gemini_response('{"a": "x"}')], min_output_tokens=4096)
    reply = provider.complete(REQUEST)
    call = models.calls[0]
    assert call["model"] == "gemini-test" and call["contents"] == "hello"
    config = call["config"]
    assert config.system_instruction == "be brief"
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == SCHEMA
    assert config.temperature == 0.0
    # 64 was requested, but thinking tokens share the cap, so the floor applies.
    assert config.max_output_tokens == 4096
    assert config.thinking_config is None
    assert reply.text == '{"a": "x"}' and reply.model == "gemini-test-001"
    assert reply.usage == {"input_tokens": 20, "output_tokens": 7, "thinking_tokens": 3}


def test_gemini_thinking_level_is_sent_only_when_configured():
    provider, models = gemini_with([gemini_response("ok")], thinking_level="low")
    provider.complete(LLMRequest(system="s", user="u"))
    assert models.calls[0]["config"].thinking_config.thinking_level.value.lower() == "low"


def test_gemini_drops_temperature_when_the_model_rejects_it():
    provider, models = gemini_with(
        [api_error(400, "temperature is not supported for this model"), gemini_response("ok")]
    )
    assert provider.complete(REQUEST).text == "ok"
    assert models.calls[0]["config"].temperature == 0.0
    assert models.calls[1]["config"].temperature is None
    # The decision is remembered, so later calls do not pay for it again.
    models.outcomes.append(gemini_response("again"))
    provider.complete(REQUEST)
    assert models.calls[2]["config"].temperature is None


def test_gemini_drops_thinking_level_when_the_model_rejects_it():
    provider, models = gemini_with(
        [api_error(400, "Invalid thinking level for this model"), gemini_response("ok")],
        thinking_level="minimal",
    )
    assert provider.complete(REQUEST).text == "ok"
    assert models.calls[1]["config"].thinking_config is None


def test_gemini_rate_limit_carries_the_retry_delay():
    retry_info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34s"}
    provider, _ = gemini_with([api_error(429, "quota exceeded", [retry_info])])
    with pytest.raises(LLMRateLimited) as error:
        provider.complete(REQUEST)
    assert error.value.retry_after == 34


@pytest.mark.parametrize(
    ("code", "retryable", "hint"),
    [
        (500, True, "HTTP 500"),
        (503, True, "HTTP 503"),
        (403, False, "GEMINI_API_KEY"),
        (404, False, "GEMINI_MODEL"),
        (400, False, "rejected the request"),
    ],
)
def test_gemini_errors_are_translated_with_actionable_messages(code, retryable, hint):
    provider, _ = gemini_with([api_error(code, "some schema problem")])
    with pytest.raises(LLMUnavailable) as error:
        provider.complete(REQUEST)
    assert error.value.retryable is retryable  # type: ignore[attr-defined]
    assert hint in (error.value.detail or "")


def test_gemini_empty_or_truncated_replies_are_bad_output():
    provider, _ = gemini_with([gemini_response(None, finish="SAFETY")])
    with pytest.raises(LLMBadOutput) as error:
        provider.complete(REQUEST)
    assert "SAFETY" in (error.value.detail or "")

    provider, _ = gemini_with([gemini_response('{"a": "tru', finish="MAX_TOKENS")])
    with pytest.raises(LLMBadOutput) as error:
        provider.complete(REQUEST)
    assert "GEMINI_MIN_OUTPUT_TOKENS" in (error.value.detail or "")


def test_gemini_network_failures_are_retryable():
    provider, _ = gemini_with([httpx.ConnectError("no route")])
    with pytest.raises(LLMUnavailable) as error:
        provider.complete(REQUEST)
    assert error.value.retryable is True  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("overrides", "hint"),
    [({"model": ""}, "GEMINI_MODEL"), ({"api_key": "", "client": None}, "GEMINI_API_KEY")],
)
def test_gemini_missing_configuration_is_reported_without_a_network_call(overrides, hint):
    provider, models = gemini_with([], **overrides)
    with pytest.raises(LLMUnavailable) as error:
        provider.complete(REQUEST)
    assert hint in (error.value.detail or "")
    assert error.value.retryable is False  # type: ignore[attr-defined]
    assert models.calls == []


def test_gemini_error_text_never_contains_the_api_key():
    provider, _ = gemini_with([api_error(403, "API key not valid")], api_key="AIza-secret-value")
    with pytest.raises(LLMUnavailable) as error:
        provider.complete(REQUEST)
    assert "AIza-secret-value" not in (error.value.detail or "") + error.value.message
