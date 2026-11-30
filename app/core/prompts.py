"""Prompt loader.

Prompts are Markdown files under ``prompts/`` and nowhere else; no prompt text
lives in Python. Each file starts with YAML front matter carrying an integer
``version`` and is rendered with Jinja2::

    ---
    version: 3
    description: One line on what this prompt is for.
    ---
    You are ... The limit is {{ headline_max }} characters.

Rendering is strict in both directions: a variable the template needs but did
not receive is an error, and so is a variable that was passed but is not used.
The second check catches the quiet bug where a prompt edit drops a placeholder
and the model silently stops receiving, say, the schema.

Every load records ``name -> version`` on the current request trace, so each
log line and API response can be tied to exact prompt revisions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined, meta
from jinja2.exceptions import TemplateError

from app.config import REPO_ROOT
from app.core.logging import current_trace

# Name of the generated value catalog. It is read by the stats feature (to
# build its SQL prompt) and by the health check (to report staleness), so the
# name lives here rather than in either feature.
VALUE_CATALOG_PROMPT = "_generated/value_catalog"

_NAME = re.compile(r"^[a-z0-9_]+(/[a-z0-9_]+)*$")
_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)

_env = Environment(
    undefined=StrictUndefined,
    autoescape=False,  # noqa: S701 - prompts are plain text for a model, not HTML
    keep_trailing_newline=True,
)
_prompts_dir: Path = REPO_ROOT / "prompts"
_cache: dict[tuple[Path, int], tuple[dict[str, Any], str, frozenset[str]]] = {}


class PromptError(Exception):
    """A prompt file is missing, malformed, or was rendered incorrectly."""


@dataclass(frozen=True)
class LoadedPrompt:
    """A rendered prompt plus the metadata needed to trace it."""

    name: str
    version: int
    text: str
    meta: dict[str, Any]


def configure(prompts_dir: Path) -> None:
    """Point the loader at a prompts directory (tests use a temporary copy)."""
    global _prompts_dir
    _prompts_dir = Path(prompts_dir)
    _cache.clear()


def prompts_dir() -> Path:
    return _prompts_dir


def load_prompt(name: str, /, **variables: Any) -> LoadedPrompt:
    """Read ``prompts/<name>.md``, fill its variables and return the result.

    Args:
        name: Path relative to the prompts directory without the extension,
            for example ``"stats/sql_system"``.
        **variables: Values for every ``{{ placeholder }}`` in the file.

    Raises:
        PromptError: If the file is missing or malformed, a variable is
            missing, or an unused variable was supplied.
    """
    if not _NAME.match(name):
        raise PromptError(f"invalid prompt name {name!r}")
    path = _prompts_dir / f"{name}.md"
    front_matter, body, declared = _read(path, name)

    provided = set(variables)
    missing = declared - provided
    if missing:
        raise PromptError(f"prompt {name!r} is missing variable(s): {', '.join(sorted(missing))}")
    unused = provided - declared
    if unused:
        raise PromptError(f"prompt {name!r} does not use variable(s): {', '.join(sorted(unused))}")

    try:
        text = _env.from_string(body).render(**variables)
    except TemplateError as exc:
        raise PromptError(f"prompt {name!r} failed to render: {exc}") from exc

    version = front_matter["version"]
    current_trace().record_prompt(name, version)
    return LoadedPrompt(name=name, version=version, text=text.strip() + "\n", meta=front_matter)


def read_front_matter(name: str) -> dict[str, Any]:
    """Return a prompt file's front matter without rendering the body."""
    if not _NAME.match(name):
        raise PromptError(f"invalid prompt name {name!r}")
    return _read(_prompts_dir / f"{name}.md", name)[0]


def _read(path: Path, name: str) -> tuple[dict[str, Any], str, frozenset[str]]:
    """Parse a prompt file, cached by path and modification time."""
    try:
        mtime = path.stat().st_mtime_ns
    except OSError as exc:
        raise PromptError(f"prompt {name!r} was not found at {path}") from exc
    cached = _cache.get((path, mtime))
    if cached is not None:
        return cached

    raw = path.read_text(encoding="utf-8")
    match = _FRONT_MATTER.match(raw)
    if not match:
        raise PromptError(f"prompt {name!r} must start with '---' front matter")
    try:
        front_matter = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise PromptError(f"prompt {name!r} has invalid front matter: {exc}") from exc
    version = front_matter.get("version") if isinstance(front_matter, dict) else None
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise PromptError(f"prompt {name!r} needs an integer 'version' of 1 or more")

    body = raw[match.end() :]
    try:
        declared = frozenset(meta.find_undeclared_variables(_env.parse(body)))
    except TemplateError as exc:
        raise PromptError(f"prompt {name!r} has invalid template syntax: {exc}") from exc
    parsed = (front_matter, body, declared)
    _cache[(path, mtime)] = parsed
    return parsed
