"""Helpers shared by the two evaluation runners.

The runners are built for free-tier limits: they space requests out, wait
when the provider says to, save every finished case to disk so an interrupted
run resumes where it stopped, and stop cleanly when the daily quota is gone.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from app import runtime
from app.config import VALID_PROVIDERS, Settings, get_settings
from app.core.errors import LLMRateLimited

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"
CACHE_DIR = EVAL_DIR / ".cache"
# Longer waits than this mean a daily quota, not a per-minute one.
MAX_QUOTA_WAIT_S = 120
T = TypeVar("T")


class QuotaExhausted(RuntimeError):
    """The provider's quota will not recover soon enough to keep going."""


def init_for_provider(provider: str | None) -> Settings:
    """Configure the app for an evaluation run against exactly one provider.

    Fallbacks are switched off so that the numbers describe the provider
    named in the report and nothing else.
    """
    settings = get_settings()
    name = provider or settings.llm_provider
    if name not in VALID_PROVIDERS:
        raise SystemExit(f"Unknown provider {name!r}. Choose from: {', '.join(VALID_PROVIDERS)}")
    settings = dataclasses.replace(settings, llm_provider=name, llm_fallbacks=())
    runtime.init(settings, configure_logs=False)
    return settings


class Throttle:
    """Keeps the average rate of model calls under a requests-per-minute cap."""

    def __init__(self, rpm: float, sleep: Callable[[float], None] = time.sleep) -> None:
        self._seconds_per_call = 60.0 / rpm if rpm > 0 else 0.0
        self._sleep = sleep
        self._started = time.monotonic()

    def start(self) -> None:
        self._started = time.monotonic()

    def settle(self, calls: int) -> None:
        """After a case that made ``calls`` model calls, wait out the remainder."""
        owed = calls * self._seconds_per_call - (time.monotonic() - self._started)
        if owed > 0:
            self._sleep(owed)


def with_quota_retries(
    action: Callable[[], T],
    *,
    max_waits: int = 3,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> T:
    """Run ``action``, waiting and retrying when the provider rate-limits.

    Raises:
        QuotaExhausted: When the wait asked for is too long, or waiting did
            not help. The caller saves partial results and stops.
    """
    for _ in range(max_waits + 1):
        try:
            return action()
        except LLMRateLimited as exc:
            wait = exc.retry_after or 60
            if wait > MAX_QUOTA_WAIT_S:
                raise QuotaExhausted(exc.detail or exc.message) from exc
            log(f"    rate limited; waiting {wait} seconds")
            sleep(wait + 1)
    raise QuotaExhausted("still rate limited after several waits")


def cache_path(kind: str, provider: str, *parts: str) -> Path:
    """Location of one cached case result, keyed by everything that affects it."""
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]
    return CACHE_DIR / kind / provider / f"{digest}.json"


def read_cache(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_cache(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest-rank percentile; ``None`` for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def percent(part: int, whole: int) -> str:
    return f"{100.0 * part / whole:.1f}% ({part}/{whole})" if whole else "n/a"


def seconds(milliseconds: float | None) -> str:
    return "n/a" if milliseconds is None else f"{milliseconds / 1000:.1f}s"


def timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_report(stem: str, payload: dict[str, Any], markdown: str) -> tuple[Path, Path]:
    """Save the full results as JSON and the summary as Markdown."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / f"{stem}.json"
    markdown_path = RESULTS_DIR / f"{stem}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    markdown_path.write_text(markdown, encoding="utf-8")
    return json_path, markdown_path
