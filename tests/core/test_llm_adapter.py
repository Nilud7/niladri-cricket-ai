"""LLM adapter: retries, fallbacks, structured output and provider swapping.

Everything runs against ``FakeProvider``; no test here touches the network.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from app.config import load_settings
from app.core import llm
from app.core.errors import LLMBadOutput, LLMRateLimited, LLMUnavailable, ProviderDisabled
from app.core.llm import FakeProvider, LLMClient
from app.core.llm.anthropic_stub import AnthropicStub
from app.core.llm.base import unavailable
from app.core.logging import trace_scope


class Reply(BaseModel):
    status: str
    count: int


def make_client(env: dict[str, str], **providers: FakeProvider) -> tuple[LLMClient, list[float]]:
    """Build a client whose backoff sleeps are recorded instead of waited."""
    sleeps: list[float] = []
    client = LLMClient(
        load_settings(env), providers=providers, sleep=sleeps.append, jitter=lambda: 0.0
    )
    return client, sleeps


PRIMARY_ONLY = {"LLM_PROVIDER": "gemini", "LLM_FALLBACKS": ""}
WITH_FALLBACK = {"LLM_PROVIDER": "gemini", "LLM_FALLBACKS": "ollama"}


def test_plain_text_call_returns_metadata():
    gemini = FakeProvider(["hello"], name="gemini", model="flash-test", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=gemini)
    result = client.generate("system", "user")
    assert (result.text, result.parsed) == ("hello", None)
    assert (result.provider, result.model, result.attempts) == ("gemini", "flash-test", 1)
    assert gemini.calls[0].system == "system" and gemini.calls[0].temperature == 0.0


def test_pydantic_schema_is_sent_and_the_reply_validated():
    gemini = FakeProvider([{"status": "ok", "count": 3}], name="gemini", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=gemini)
    result = client.generate("s", "u", json_schema=Reply)
    assert result.parsed == {"status": "ok", "count": 3}
    schema = gemini.calls[0].json_schema
    assert schema is not None
    assert schema["required"] == ["status", "count"]
    assert "title" not in schema and "$defs" not in schema


def test_raw_schema_dict_checks_required_keys():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    good = FakeProvider([{"a": "x"}], name="gemini", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=good)
    assert client.generate("s", "u", json_schema=schema).parsed == {"a": "x"}

    bad = FakeProvider([{"b": 1}, {"b": 1}], name="gemini", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=bad)
    with pytest.raises(LLMBadOutput):
        client.generate("s", "u", json_schema=schema)


def test_rate_limit_is_retried_with_exponential_backoff():
    gemini = FakeProvider(
        [LLMRateLimited(), LLMRateLimited(), "finally"], name="gemini", strict=True
    )
    client, sleeps = make_client(PRIMARY_ONLY, gemini=gemini)
    result = client.generate("s", "u")
    assert result.text == "finally" and result.attempts == 3
    assert sleeps == [1.0, 2.0]  # doubling, with jitter pinned to zero


def test_retry_after_from_the_provider_is_honoured():
    gemini = FakeProvider([LLMRateLimited(retry_after=4), "ok"], name="gemini", strict=True)
    client, sleeps = make_client(PRIMARY_ONLY, gemini=gemini)
    client.generate("s", "u")
    assert sleeps == [4.0]


def test_a_long_retry_after_is_not_waited_out_inside_a_request():
    gemini = FakeProvider([LLMRateLimited(retry_after=45)], name="gemini", strict=True)
    client, sleeps = make_client(PRIMARY_ONLY, gemini=gemini)
    with pytest.raises(LLMRateLimited) as error:
        client.generate("s", "u")
    assert sleeps == []
    # The wait is passed on so the HTTP response can carry Retry-After.
    assert error.value.retry_after == 45


def test_retries_stop_at_the_configured_maximum():
    gemini = FakeProvider([LLMRateLimited()] * 4, name="gemini", strict=True)
    client, sleeps = make_client({**PRIMARY_ONLY, "LLM_MAX_RETRIES": "3"}, gemini=gemini)
    with pytest.raises(LLMRateLimited):
        client.generate("s", "u")
    assert len(gemini.calls) == 4 and len(sleeps) == 3


def test_server_errors_are_retried_like_rate_limits():
    gemini = FakeProvider([unavailable("503", retryable=True), "ok"], name="gemini", strict=True)
    client, sleeps = make_client(PRIMARY_ONLY, gemini=gemini)
    assert client.generate("s", "u").text == "ok"
    assert len(sleeps) == 1


def test_non_retryable_errors_fail_fast():
    gemini = FakeProvider([unavailable("no api key", retryable=False)], name="gemini", strict=True)
    client, sleeps = make_client(PRIMARY_ONLY, gemini=gemini)
    with pytest.raises(LLMUnavailable):
        client.generate("s", "u")
    assert sleeps == [] and len(gemini.calls) == 1


def test_fallback_provider_is_used_when_the_primary_is_exhausted():
    gemini = FakeProvider([LLMRateLimited(retry_after=600)], name="gemini", strict=True)
    ollama = FakeProvider(["from ollama"], name="ollama", model="local", strict=True)
    client, _ = make_client(WITH_FALLBACK, gemini=gemini, ollama=ollama)
    result = client.generate("s", "u")
    assert (result.text, result.provider, result.model) == ("from ollama", "ollama", "local")
    assert result.attempts == 2  # one failed attempt plus the successful one


def test_error_after_all_providers_fail_names_each_one():
    gemini = FakeProvider([LLMRateLimited(detail="quota", retry_after=600)], name="gemini")
    ollama = FakeProvider([unavailable("not running", retryable=False)], name="ollama")
    client, _ = make_client(WITH_FALLBACK, gemini=gemini, ollama=ollama)
    with pytest.raises(LLMRateLimited) as error:  # the primary's error type wins
        client.generate("s", "u")
    assert "gemini: quota" in error.value.detail and "ollama: not running" in error.value.detail
    assert error.value.http_status == 502


def test_bad_json_is_retried_once_then_raised_without_fallback():
    gemini = FakeProvider(["not json", "still not json"], name="gemini", strict=True)
    ollama = FakeProvider(strict=True, name="ollama")  # must never be called
    client, sleeps = make_client(WITH_FALLBACK, gemini=gemini, ollama=ollama)
    with pytest.raises(LLMBadOutput):
        client.generate("s", "u", json_schema=Reply)
    assert len(gemini.calls) == 2 and ollama.calls == [] and sleeps == []


def test_bad_json_followed_by_good_json_succeeds():
    gemini = FakeProvider(["oops", {"status": "ok", "count": 1}], name="gemini", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=gemini)
    result = client.generate("s", "u", json_schema=Reply)
    assert result.parsed == {"status": "ok", "count": 1} and result.attempts == 2


def test_schema_mismatch_counts_as_bad_output():
    gemini = FakeProvider([{"status": "ok"}, {"status": "ok"}], name="gemini", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=gemini)
    with pytest.raises(LLMBadOutput) as error:
        client.generate("s", "u", json_schema=Reply)
    assert "count" in (error.value.detail or "")


def test_changing_llm_provider_swaps_providers_without_code_changes():
    def ask(env: dict[str, str]) -> str:
        gemini = FakeProvider(["gemini says hi"], name="gemini")
        ollama = FakeProvider(["ollama says hi"], name="ollama")
        client, _ = make_client(env, gemini=gemini, ollama=ollama)
        return client.generate("s", "u").text

    assert ask({"LLM_PROVIDER": "gemini", "LLM_FALLBACKS": ""}) == "gemini says hi"
    assert ask({"LLM_PROVIDER": "ollama", "LLM_FALLBACKS": ""}) == "ollama says hi"


def test_explicit_provider_argument_disables_fallback():
    gemini = FakeProvider(strict=True, name="gemini")
    ollama = FakeProvider([unavailable("down", retryable=False)], name="ollama", strict=True)
    client, _ = make_client(WITH_FALLBACK, gemini=gemini, ollama=ollama)
    with pytest.raises(LLMUnavailable):
        client.generate("s", "u", provider="ollama")
    assert gemini.calls == []


def test_anthropic_stub_is_disabled_and_falls_through():
    stub = AnthropicStub()
    with pytest.raises(ProviderDisabled):
        stub.complete(llm.LLMRequest(system="s", user="u"))
    ollama = FakeProvider(["local"], name="ollama", strict=True)
    client, sleeps = make_client(
        {"LLM_PROVIDER": "anthropic", "LLM_FALLBACKS": "ollama"}, ollama=ollama
    )
    assert client.generate("s", "u").provider == "ollama"
    assert sleeps == []


def test_every_registered_provider_can_be_built_without_network_or_keys():
    settings = load_settings({})
    for name, factory in llm.PROVIDER_FACTORIES.items():
        provider = factory(settings)
        assert provider.name == name


def test_calls_are_recorded_on_the_request_trace():
    gemini = FakeProvider([LLMRateLimited(), "ok"], name="gemini", model="m1", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=gemini)
    with trace_scope() as trace:
        client.generate("s", "u")
        assert trace.llm_calls == 1 and trace.llm_attempts == 2
        assert trace.llm_metadata()["provider"] == "gemini"
        assert trace.llm_metadata()["model"] == "m1"


def test_module_level_generate_uses_the_configured_client():
    gemini = FakeProvider(["configured"], name="gemini", strict=True)
    client, _ = make_client(PRIMARY_ONLY, gemini=gemini)
    llm.configure(load_settings(PRIMARY_ONLY), client=client)
    assert llm.generate("s", "u").text == "configured"


def test_fake_provider_canned_mode_answers_by_schema_shape():
    canned = FakeProvider()  # not strict: this is the offline demo behaviour
    client, _ = make_client({"LLM_PROVIDER": "fake", "LLM_FALLBACKS": ""}, fake=canned)

    class Sql(BaseModel):
        status: str
        sql: str

    reply = client.generate("s", "{}", json_schema=Sql).parsed
    assert reply["status"] == "ok" and reply["sql"].startswith("SELECT")
