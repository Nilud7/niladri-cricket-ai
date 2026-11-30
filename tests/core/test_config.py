"""Settings: defaults, parsing, validation and secret hygiene."""

from __future__ import annotations

import pytest

from app.config import REPO_ROOT, ConfigError, load_settings


def test_defaults_match_the_documented_table():
    settings = load_settings({})
    assert settings.app_env == "dev"
    assert settings.llm_provider == "gemini"
    assert settings.llm_fallbacks == ("ollama",)
    assert settings.max_rows == 200
    assert settings.query_timeout_s == 10
    assert settings.rate_limit == "20/minute"
    assert settings.text_limits == {"headline": 65, "description": 180, "caption": 280}
    assert settings.db_path == REPO_ROOT / "data" / "cricket.duckdb"
    # The Gemini model is deliberately not hardcoded anywhere in the code.
    assert settings.gemini_model == ""


def test_relative_paths_are_anchored_at_the_repository_root():
    settings = load_settings({"DB_PATH": "somewhere/else.duckdb"})
    assert settings.db_path == REPO_ROOT / "somewhere" / "else.duckdb"


def test_absolute_paths_are_kept(tmp_path):
    settings = load_settings({"DB_PATH": str(tmp_path / "x.duckdb")})
    assert settings.db_path == tmp_path / "x.duckdb"


def test_provider_chain_puts_primary_first_without_duplicates():
    settings = load_settings({"LLM_PROVIDER": "ollama", "LLM_FALLBACKS": "ollama, gemini"})
    assert settings.provider_chain == ("ollama", "gemini")


def test_empty_fallbacks_means_no_fallback():
    assert load_settings({"LLM_FALLBACKS": ""}).llm_fallbacks == ()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("APP_ENV", "staging"),
        ("LLM_PROVIDER", "openai"),
        ("LLM_FALLBACKS", "ollama,unknown"),
        ("MAX_ROWS", "0"),
        ("MAX_ROWS", "many"),
        ("QUERY_TIMEOUT_S", "-1"),
        ("RATE_LIMIT", "lots"),
        ("HEADLINE_MAX", "0"),
        ("GEMINI_THINKING_LEVEL", "extreme"),
        ("FRAME_ANCESTORS", "https://a.example; script-src *"),
    ],
)
def test_invalid_values_fail_at_startup(name, value):
    with pytest.raises(ConfigError) as error:
        load_settings({name: value})
    assert name in str(error.value)


def test_secrets_never_appear_in_repr():
    settings = load_settings(
        {"GEMINI_API_KEY": "AIza-super-secret", "ANTHROPIC_API_KEY": "sk-ant-x"}
    )
    text = repr(settings)
    assert "AIza-super-secret" not in text
    assert "sk-ant-x" not in text
    assert settings.secret_values() == ("AIza-super-secret", "sk-ant-x")


def test_config_error_does_not_echo_a_secret_value():
    with pytest.raises(ConfigError) as error:
        load_settings({"GEMINI_API_KEY": "AIza-super-secret", "MAX_ROWS": "x"})
    assert "AIza-super-secret" not in str(error.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("none", "'none'"), ("'none'", "'none'"), ("SELF", "'self'"), ("", "'none'")],
)
def test_frame_ancestors_keywords_are_quoted_for_the_csp_header(raw, expected):
    # .env parsers strip quotes, so the bare keyword must be accepted.
    assert load_settings({"FRAME_ANCESTORS": raw}).frame_ancestors == expected


def test_frame_ancestors_accepts_an_origin():
    settings = load_settings({"FRAME_ANCESTORS": "https://huggingface.co"})
    assert settings.frame_ancestors == "https://huggingface.co"


def test_database_resource_caps_are_configurable():
    settings = load_settings({"DB_MEMORY_LIMIT_MB": "200", "DB_THREADS": "1"})
    assert (settings.db_memory_limit_mb, settings.db_threads) == (200, 1)
    assert load_settings({}).db_memory_limit_mb == 512
