"""Typed application settings.

This is the only module in the project that reads environment variables. Every
other module receives a :class:`Settings` instance, which keeps configuration
explicit, makes tests hermetic (they build a ``Settings`` from a plain dict) and
gives us one place to validate values before the app starts serving requests.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parent.parent

VALID_ENVS = ("dev", "test", "prod")
# "fake" is the canned, offline provider used by tests and the offline demo mode.
VALID_PROVIDERS = ("gemini", "ollama", "anthropic", "fake")
VALID_THINKING_LEVELS = ("", "minimal", "low", "medium", "high")

# Flask-Limiter accepts "20/minute" and "20 per minute"; we validate early so a
# typo fails at startup instead of on the first request.
_RATE_LIMIT_RE = re.compile(r"^\s*\d+\s*(/|per)\s*(second|minute|hour|day)\s*$", re.IGNORECASE)


class ConfigError(ValueError):
    """Raised when an environment variable holds an unusable value.

    The message names the variable but never echoes a secret's value.
    """


@dataclass(frozen=True)
class Settings:
    """Immutable, validated configuration for one process."""

    app_env: str = "dev"

    # --- storage ---------------------------------------------------------
    db_path: Path = REPO_ROOT / "data" / "cricket.duckdb"
    app_state_db: Path = REPO_ROOT / "data" / "app_state.sqlite"

    # --- LLM providers ---------------------------------------------------
    llm_provider: str = "gemini"
    llm_fallbacks: tuple[str, ...] = ("ollama",)
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = ""
    gemini_thinking_level: str = ""
    gemini_min_output_tokens: int = 4096
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    anthropic_api_key: str = field(default="", repr=False)
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 3

    # --- query safety ----------------------------------------------------
    max_rows: int = 200
    query_timeout_s: float = 10.0
    # DuckDB resource caps. Lower them on small hosts (Render free: 512 MB RAM).
    db_memory_limit_mb: int = 512
    db_threads: int = 2

    # --- HTTP edge -------------------------------------------------------
    rate_limit: str = "20/minute"
    trusted_proxy_hops: int = 0
    frame_ancestors: str = "'none'"
    log_level: str = "INFO"

    # --- clip copy limits (the only place these numbers are defined) -----
    headline_max: int = 65
    description_max: int = 180
    caption_max: int = 280

    # --- repository paths (not environment-driven; tests override them) --
    prompts_dir: Path = REPO_ROOT / "prompts"
    seed_dir: Path = REPO_ROOT / "data" / "seed"

    @property
    def text_limits(self) -> dict[str, int]:
        """Character limits per clip field, keyed the way the API exposes them."""
        return {
            "headline": self.headline_max,
            "description": self.description_max,
            "caption": self.caption_max,
        }

    @property
    def provider_chain(self) -> tuple[str, ...]:
        """Primary provider followed by fallbacks, without duplicates."""
        chain: list[str] = []
        for name in (self.llm_provider, *self.llm_fallbacks):
            if name not in chain:
                chain.append(name)
        return tuple(chain)

    def secret_values(self) -> tuple[str, ...]:
        """Non-empty secrets, used by the log redactor. Never log this tuple."""
        return tuple(s for s in (self.gemini_api_key, self.anthropic_api_key) if s)

    def model_for(self, provider: str) -> str:
        """Configured model name for a provider (empty when not applicable)."""
        return {
            "gemini": self.gemini_model,
            "ollama": self.ollama_model,
            "fake": "fake-canned",
        }.get(provider, "")


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build :class:`Settings` from a mapping of environment variables.

    Args:
        env: Variables to read. When omitted, values come from the process
            environment layered over ``.env`` in the repository root (real
            environment variables win, matching twelve-factor conventions).

    Raises:
        ConfigError: If any variable fails validation.
    """
    if env is None:
        file_values = {k: v for k, v in dotenv_values(REPO_ROOT / ".env").items() if v is not None}
        env = {**file_values, **os.environ}
    reader = _EnvReader(env)

    app_env = reader.choice("APP_ENV", "dev", VALID_ENVS)
    provider = reader.choice("LLM_PROVIDER", "gemini", VALID_PROVIDERS)
    fallbacks = reader.csv("LLM_FALLBACKS", ("ollama",))
    for name in fallbacks:
        if name not in VALID_PROVIDERS:
            raise ConfigError(f"LLM_FALLBACKS contains unknown provider {name!r}")

    rate_limit = reader.text("RATE_LIMIT", "20/minute")
    if not _RATE_LIMIT_RE.match(rate_limit):
        raise ConfigError("RATE_LIMIT must look like '20/minute' or '100 per hour'")

    return Settings(
        app_env=app_env,
        db_path=reader.path("DB_PATH", "data/cricket.duckdb"),
        app_state_db=reader.path("APP_STATE_DB", "data/app_state.sqlite"),
        llm_provider=provider,
        llm_fallbacks=tuple(name for name in fallbacks if name != provider),
        gemini_api_key=reader.text("GEMINI_API_KEY", ""),
        gemini_model=reader.text("GEMINI_MODEL", ""),
        gemini_thinking_level=reader.choice("GEMINI_THINKING_LEVEL", "", VALID_THINKING_LEVELS),
        gemini_min_output_tokens=reader.integer("GEMINI_MIN_OUTPUT_TOKENS", 4096, minimum=256),
        ollama_base_url=reader.text("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=reader.text("OLLAMA_MODEL", "qwen2.5:7b"),
        anthropic_api_key=reader.text("ANTHROPIC_API_KEY", ""),
        llm_timeout_s=reader.number("LLM_TIMEOUT_S", 30.0, minimum=1.0),
        llm_max_retries=reader.integer("LLM_MAX_RETRIES", 3, minimum=0),
        max_rows=reader.integer("MAX_ROWS", 200, minimum=1),
        query_timeout_s=reader.number("QUERY_TIMEOUT_S", 10.0, minimum=0.05),
        db_memory_limit_mb=reader.integer("DB_MEMORY_LIMIT_MB", 512, minimum=64),
        db_threads=reader.integer("DB_THREADS", 2, minimum=1),
        rate_limit=rate_limit.strip(),
        trusted_proxy_hops=reader.integer("TRUSTED_PROXY_HOPS", 0, minimum=0),
        frame_ancestors=_csp_source(reader.text("FRAME_ANCESTORS", "'none'")),
        log_level=reader.text("LOG_LEVEL", "INFO").upper(),
        headline_max=reader.integer("HEADLINE_MAX", 65, minimum=1),
        description_max=reader.integer("DESCRIPTION_MAX", 180, minimum=1),
        caption_max=reader.integer("CAPTION_MAX", 280, minimum=1),
    )


def _csp_source(value: str) -> str:
    """Normalise a Content-Security-Policy source list.

    The keywords ``none`` and ``self`` must be single-quoted in the header, but
    ``.env`` parsers strip quotes, so ``FRAME_ANCESTORS=none`` is accepted and
    quoted here. Anything else (a list of origins) is passed through.
    """
    cleaned = value.strip() or "'none'"
    if cleaned.strip("'\"").lower() in ("none", "self"):
        return "'" + cleaned.strip("'\"").lower() + "'"
    if any(ch in cleaned for ch in ";,\n\r"):
        raise ConfigError("FRAME_ANCESTORS must be 'none', 'self' or space-separated origins")
    return cleaned


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, read from the environment exactly once."""
    return load_settings()


def reset_settings_cache() -> None:
    """Forget cached settings. Only tests and long-lived scripts need this."""
    get_settings.cache_clear()


class _EnvReader:
    """Small typed accessor over a string mapping with consistent error messages."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = env

    def text(self, name: str, default: str) -> str:
        value = self._env.get(name)
        return default if value is None else value.strip()

    def choice(self, name: str, default: str, allowed: tuple[str, ...]) -> str:
        value = self.text(name, default).lower()
        if value not in allowed:
            shown = ", ".join(repr(a) for a in allowed)
            raise ConfigError(f"{name} must be one of {shown}")
        return value

    def integer(self, name: str, default: int, *, minimum: int) -> int:
        raw = self.text(name, str(default))
        try:
            value = int(raw)
        except ValueError as exc:
            raise ConfigError(f"{name} must be a whole number") from exc
        if value < minimum:
            raise ConfigError(f"{name} must be at least {minimum}")
        return value

    def number(self, name: str, default: float, *, minimum: float) -> float:
        raw = self.text(name, str(default))
        try:
            value = float(raw)
        except ValueError as exc:
            raise ConfigError(f"{name} must be a number") from exc
        if value < minimum:
            raise ConfigError(f"{name} must be at least {minimum}")
        return value

    def csv(self, name: str, default: tuple[str, ...]) -> tuple[str, ...]:
        raw = self._env.get(name)
        if raw is None:
            return default
        return tuple(part.strip().lower() for part in raw.split(",") if part.strip())

    def path(self, name: str, default: str) -> Path:
        """Resolve a path; relative values are anchored at the repository root."""
        candidate = Path(self.text(name, default) or default)
        return candidate if candidate.is_absolute() else REPO_ROOT / candidate
