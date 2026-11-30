"""Shared fixtures for the whole test suite.

Two rules hold for every test:

* **No network.** Every model call goes to a scripted ``FakeProvider``. In
  strict mode it fails the test if the code makes a call that was not
  scripted, so an accidental extra model call cannot go unnoticed.
* **No real cricket data.** The database is built from three synthetic
  matches (``tests/fixtures/matches``) by the same loader used in production.

The database and a copy of the prompts directory are built once per test
session; each test gets its own settings, state file and fake provider.
"""

from __future__ import annotations

import dataclasses
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import create_app, runtime
from app.config import REPO_ROOT, Settings, load_settings
from app.core import db
from app.core.llm import FakeProvider, LLMClient
from app.core.logging import trace_scope
from app.features.stats.catalog import CATALOG_PROMPT, render_catalog_file
from scripts.build_db import build

FIXTURES = REPO_ROOT / "tests" / "fixtures"


def build_settings(db_path: Path, prompts_dir: Path, state_path: Path, **env: str) -> Settings:
    """Settings for tests: fake provider, no fallbacks, generous rate limit."""
    values = {
        "APP_ENV": "test",
        "DB_PATH": str(db_path),
        "APP_STATE_DB": str(state_path),
        "LLM_PROVIDER": "fake",
        "LLM_FALLBACKS": "",
        "RATE_LIMIT": "1000/minute",
        "LOG_LEVEL": "WARNING",
    }
    values.update(env)
    return dataclasses.replace(load_settings(values), prompts_dir=prompts_dir, seed_dir=FIXTURES)


@pytest.fixture(scope="session")
def fixture_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The three synthetic matches loaded into a fresh DuckDB file."""
    path = tmp_path_factory.mktemp("db") / "fixture.duckdb"
    report = build(
        FIXTURES / "matches", path, FIXTURES / "player_attributes.csv", log=lambda _msg: None
    )
    assert report.loaded == 3, report.failed
    return path


@pytest.fixture(scope="session")
def prompts_copy(tmp_path_factory: pytest.TempPathFactory, fixture_db: Path) -> Path:
    """A private copy of ``prompts/`` holding a catalog generated for the fixture.

    Tests must not depend on (or overwrite) whatever catalog the developer
    has generated in the real prompts directory.
    """
    root = tmp_path_factory.mktemp("prompts")
    target = root / "prompts"
    shutil.copytree(REPO_ROOT / "prompts", target)
    runtime.init(build_settings(fixture_db, target, root / "s.sqlite"), configure_logs=False)
    catalog = target / f"{CATALOG_PROMPT}.md"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(render_catalog_file(db.get_db()), encoding="utf-8")
    db.close()
    return target


@pytest.fixture(autouse=True)
def _fresh_trace() -> Iterator[None]:
    """Give every test its own request trace, as each web request gets one.

    Without this, service calls made outside a request would share one trace
    and the per-request counters (model calls, repairs) would leak between tests.
    """
    with trace_scope():
        yield


@pytest.fixture
def make_settings(fixture_db: Path, prompts_copy: Path, tmp_path: Path) -> Callable[..., Settings]:
    """Factory for settings with environment overrides, e.g. ``RATE_LIMIT``."""

    def factory(**env: str) -> Settings:
        return build_settings(fixture_db, prompts_copy, tmp_path / "state.sqlite", **env)

    return factory


@pytest.fixture
def settings(make_settings: Callable[..., Settings]) -> Settings:
    return make_settings()


@pytest.fixture
def fake() -> FakeProvider:
    """A strict scripted provider: unscripted calls fail the test."""
    return FakeProvider(strict=True)


def _client_for(settings: Settings, fake: FakeProvider) -> LLMClient:
    # sleep is a no-op so retry tests do not actually wait.
    return LLMClient(settings, providers={"fake": fake}, sleep=lambda _seconds: None)


@pytest.fixture
def wired(settings: Settings, fake: FakeProvider) -> Iterator[Settings]:
    """Core services configured for service-level tests (no Flask app)."""
    runtime.init(settings, llm_client=_client_for(settings, fake), configure_logs=False)
    yield settings
    db.close()


@pytest.fixture
def app(settings: Settings, fake: FakeProvider) -> Iterator[Flask]:
    """The Flask application wired to the fixture database and the fake model."""
    application = create_app(settings, llm_client=_client_for(settings, fake))
    yield application
    db.close()


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()
