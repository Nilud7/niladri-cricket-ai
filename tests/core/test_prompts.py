"""Prompt loader: strict variables, versioning and safe file names."""

from __future__ import annotations

import pytest

from app.config import REPO_ROOT
from app.core import prompts
from app.core.logging import trace_scope
from app.core.prompts import PromptError, load_prompt


@pytest.fixture
def prompt_dir(tmp_path):
    """Point the loader at an empty temporary directory for one test."""
    previous = prompts.prompts_dir()
    prompts.configure(tmp_path)
    yield tmp_path
    prompts.configure(previous)


def write(directory, name: str, content: str) -> None:
    path = directory / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_variables_are_filled_and_the_version_is_returned(prompt_dir):
    write(prompt_dir, "demo/hello", "---\nversion: 3\n---\nLimit is {{ limit }} for {{ name }}.\n")
    loaded = load_prompt("demo/hello", limit=65, name="headline")
    assert loaded.text == "Limit is 65 for headline.\n"
    assert loaded.version == 3 and loaded.name == "demo/hello"


def test_missing_variable_raises(prompt_dir):
    write(prompt_dir, "p", "---\nversion: 1\n---\n{{ a }} and {{ b }}\n")
    with pytest.raises(PromptError, match=r"missing variable.*b"):
        load_prompt("p", a=1)


def test_unused_variable_raises(prompt_dir):
    # Catches a prompt edit that silently drops a placeholder.
    write(prompt_dir, "p", "---\nversion: 1\n---\n{{ a }}\n")
    with pytest.raises(PromptError, match=r"does not use.*extra"):
        load_prompt("p", a=1, extra=2)


@pytest.mark.parametrize(
    "content",
    [
        "no front matter at all\n",
        "---\ndescription: no version\n---\nbody\n",
        "---\nversion: three\n---\nbody\n",
        "---\nversion: 0\n---\nbody\n",
        "---\nversion: true\n---\nbody\n",
        "---\nversion: [1\n---\nbody\n",
    ],
)
def test_front_matter_must_carry_an_integer_version(prompt_dir, content):
    write(prompt_dir, "p", content)
    with pytest.raises(PromptError):
        load_prompt("p")


def test_missing_file_raises(prompt_dir):
    with pytest.raises(PromptError, match="not found"):
        load_prompt("nowhere")


@pytest.mark.parametrize("name", ["../secrets", "/etc/passwd", "a/../../b", "A/B", "a b", ""])
def test_names_cannot_escape_the_prompts_directory(prompt_dir, name):
    with pytest.raises(PromptError, match="invalid prompt name"):
        load_prompt(name)


def test_variable_values_are_not_rendered_as_templates(prompt_dir):
    # A value containing template syntax (from the database, say) stays text.
    write(prompt_dir, "p", "---\nversion: 1\n---\nValue: {{ value }}\n")
    assert load_prompt("p", value="{{ 7 * 7 }}").text == "Value: {{ 7 * 7 }}\n"


def test_edits_are_picked_up_without_a_restart(prompt_dir):
    write(prompt_dir, "p", "---\nversion: 1\n---\nfirst\n")
    assert load_prompt("p").text == "first\n"
    path = prompt_dir / "p.md"
    path.write_text("---\nversion: 2\n---\nsecond\n", encoding="utf-8")
    import os

    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000))
    reloaded = load_prompt("p")
    assert (reloaded.text, reloaded.version) == ("second\n", 2)


def test_each_load_is_recorded_on_the_trace(prompt_dir):
    write(prompt_dir, "stats/x", "---\nversion: 7\n---\nbody\n")
    with trace_scope() as trace:
        load_prompt("stats/x")
        assert trace.prompt_versions == {"stats/x": 7}


# --- the real prompt files -------------------------------------------------
REAL_PROMPTS = sorted(
    path.relative_to(REPO_ROOT / "prompts").with_suffix("").as_posix()
    for path in (REPO_ROOT / "prompts").rglob("*.md")
    if path.name != "README.md" and "_generated" not in path.parts
)


def test_the_expected_prompt_files_exist():
    assert set(REAL_PROMPTS) >= {
        "stats/sql_system",
        "stats/sql_fewshot",
        "stats/sql_repair",
        "stats/answer_system",
        "stats/catalog_template",
        "clips/clip_system",
        "clips/clip_translate_hi",
        "clips/clip_repair",
    }


@pytest.mark.parametrize("name", REAL_PROMPTS)
def test_every_real_prompt_has_valid_front_matter(name):
    previous = prompts.prompts_dir()
    prompts.configure(REPO_ROOT / "prompts")
    try:
        front_matter = prompts.read_front_matter(name)
    finally:
        prompts.configure(previous)
    assert isinstance(front_matter["version"], int) and front_matter["version"] >= 1
    assert front_matter.get("description"), f"{name} needs a one-line description"
