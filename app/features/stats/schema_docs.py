"""Loads the view documentation in ``prompts/stats/schema.yaml``.

The same file feeds the model (as text inside the SQL prompt) and the UI help
panel (as JSON), so the model and the user are always shown the same schema.
"""

from __future__ import annotations

from typing import Any

import yaml

from app.core import prompts
from app.core.errors import ServiceMisconfigured

_cache: dict[tuple[str, int], dict[str, Any]] = {}


def load_schema_docs() -> dict[str, Any]:
    """Parse the schema file (cached until the file changes).

    Raises:
        ServiceMisconfigured: If the file is missing or not in the expected shape.
    """
    path = prompts.prompts_dir() / "stats" / "schema.yaml"
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError as exc:
        raise ServiceMisconfigured(detail=f"{path} is missing") from exc
    if key not in _cache:
        docs = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(docs, dict) or not isinstance(docs.get("views"), dict):
            raise ServiceMisconfigured(detail="prompts/stats/schema.yaml has no 'views' mapping")
        _cache.clear()
        _cache[key] = docs
    return _cache[key]


def schema_version() -> int:
    return int(load_schema_docs().get("version", 0))


def view_columns() -> dict[str, dict[str, str]]:
    """Return ``{view: {column: TYPE}}`` for drift tests and the API."""
    return {
        view: {name: spec["type"] for name, spec in body["columns"].items()}
        for view, body in load_schema_docs()["views"].items()
    }


def render_schema_text() -> str:
    """Render the documentation as compact Markdown for the SQL prompt."""
    blocks: list[str] = []
    for view, body in load_schema_docs()["views"].items():
        lines = [f"## {view}", str(body["description"]).strip(), ""]
        lines.extend(
            f"- `{name}` ({spec['type']}): {spec['description']}"
            for name, spec in body["columns"].items()
        )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def schema_for_api() -> list[dict[str, Any]]:
    """Return the documentation as a JSON-friendly list for the help panel."""
    return [
        {
            "name": view,
            "description": str(body["description"]).strip(),
            "columns": [
                {"name": name, "type": spec["type"], "description": spec["description"]}
                for name, spec in body["columns"].items()
            ],
        }
        for view, body in load_schema_docs()["views"].items()
    ]
