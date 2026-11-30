"""Process-wide wiring.

:func:`init` takes one :class:`Settings` object and configures every core
service from it: logging, the read-only database, the writable state store,
the prompt loader and the LLM client. The web app, the command-line scripts
and the test suite all start through this one function, so they cannot drift
into wiring things differently.

Features read configuration through :func:`settings` instead of touching the
environment.
"""

from __future__ import annotations

from app.config import Settings
from app.core import db, llm, prompts, state
from app.core.llm import LLMClient
from app.core.logging import configure_logging

_settings: Settings | None = None


def init(
    settings: Settings, *, llm_client: LLMClient | None = None, configure_logs: bool = True
) -> Settings:
    """Configure all core services for this process.

    Args:
        settings: Validated configuration.
        llm_client: A pre-built client; tests pass one wired to fake providers.
        configure_logs: Scripts that print their own reports can turn the JSON
            log handler off.
    """
    global _settings
    _settings = settings
    if configure_logs:
        configure_logging(settings)
    prompts.configure(settings.prompts_dir)
    db.configure(settings)
    state.configure(settings)
    llm.configure(settings, client=llm_client)
    return settings


def settings() -> Settings:
    """Return the active settings.

    Raises:
        RuntimeError: If :func:`init` has not run, which is a programming error.
    """
    if _settings is None:
        raise RuntimeError("app.runtime.init() must be called before using the application")
    return _settings
