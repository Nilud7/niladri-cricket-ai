"""Import rules that keep the codebase easy to change.

* Only ``app/core/llm`` talks to model SDKs and HTTP clients.
* Only ``app/core/db.py`` imports DuckDB inside the app.
* Features do not import each other, with one documented exception: clips may
  call ``stats.service.verified_stat`` (see docs/DECISIONS.md).
* No prompt text lives in Python: prompts are loaded from ``prompts/``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from app.config import REPO_ROOT

APP = REPO_ROOT / "app"
SDKS = {"google", "httpx", "anthropic", "openai", "requests"}
_SQL = re.compile(r"^\s*(SELECT|WITH|CREATE|INSERT|UPDATE|DELETE)\b", re.IGNORECASE)


def modules() -> list[tuple[Path, ast.Module]]:
    return [(p, ast.parse(p.read_text(encoding="utf-8"))) for p in APP.rglob("*.py")]


def imported(tree: ast.Module) -> list[tuple[str, list[str]]]:
    found: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, []) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.module, [alias.name for alias in node.names]))
    return found


def rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def test_only_the_llm_package_imports_model_sdks():
    offenders = [
        f"{rel(path)} imports {name}"
        for path, tree in modules()
        for name, _ in imported(tree)
        if name.split(".")[0] in SDKS and not rel(path).startswith("app/core/llm/")
    ]
    assert not offenders


def test_only_core_db_imports_duckdb():
    offenders = [
        rel(path)
        for path, tree in modules()
        for name, _ in imported(tree)
        if name.split(".")[0] == "duckdb" and rel(path) != "app/core/db.py"
    ]
    assert not offenders


def test_features_do_not_import_each_other():
    allowed = {("clips", "app.features.stats.service", "verified_stat")}
    offenders = []
    for path, tree in modules():
        parts = rel(path).split("/")
        if parts[:2] != ["app", "features"] or len(parts) < 4:
            continue
        own = parts[2]
        for name, names in imported(tree):
            if not name.startswith("app.features."):
                continue
            other = name.split(".")[2]
            if other == own:
                continue
            if all((own, name, n) in allowed for n in names) and names:
                continue
            offenders.append(f"{rel(path)} imports {name} {names}")
    assert not offenders


def test_core_does_not_depend_on_features():
    offenders = [
        rel(path)
        for path, tree in modules()
        if rel(path).startswith("app/core/")
        for name, _ in imported(tree)
        if name.startswith("app.features")
    ]
    assert not offenders


def test_no_long_prompt_strings_in_python():
    # A prompt is long prose; code strings (messages) stay short. Docstrings
    # and SQL statements (the database layer's own queries) are excluded.
    offenders = []
    for path, tree in modules():
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and len(node.value) > 400
                and not _SQL.match(node.value)
            ):
                offenders.append(f"{rel(path)}:{node.lineno}")
    assert not offenders
