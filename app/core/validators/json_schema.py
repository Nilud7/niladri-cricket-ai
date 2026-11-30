"""Helpers for structured (JSON) model output.

Features describe the reply they expect once, as a pydantic model. From that
single definition this module derives:

* the JSON Schema sent to the provider's structured-output mode
  (:func:`to_provider_schema`), and
* validation of whatever text came back (:func:`parse_json_reply` followed by
  :func:`validate_reply`).

Keeping both directions here means a schema change is made in exactly one place.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

_CODE_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```\s*$", re.DOTALL)
# Reasoning models served locally sometimes prepend their scratchpad.
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
# Keys pydantic emits that providers either ignore or reject.
_DROPPED_KEYS = frozenset({"title", "default", "$defs", "examples"})


def to_provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Convert a pydantic model into a small, portable JSON Schema.

    The result uses only ``type``, ``properties``, ``required``, ``items``,
    ``enum`` and ``description``, which Gemini and Ollama both accept. Nested
    models are inlined (no ``$ref``) and every property is marked required so
    the model always emits the full shape; optionality is expressed with empty
    strings and empty lists instead.
    """
    raw = model.model_json_schema()
    return _simplify(raw, raw.get("$defs", {}))


def _simplify(node: Any, definitions: dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_simplify(item, definitions) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target = node["$ref"].rsplit("/", 1)[-1]
        return _simplify(definitions[target], definitions)
    simplified = {
        key: _simplify(value, definitions)
        for key, value in node.items()
        if key not in _DROPPED_KEYS
    }
    if simplified.get("type") == "object" and "properties" in simplified:
        simplified["required"] = list(simplified["properties"])
    return simplified


def parse_json_reply(text: str) -> Any:
    """Parse model output as JSON, tolerating common wrapping.

    Models occasionally wrap JSON in a Markdown code fence or add a sentence
    around it even in JSON mode. We accept those forms rather than spend
    another model call, but never guess at malformed JSON.

    Raises:
        ValueError: If no JSON value can be recovered.
    """
    cleaned = _THINK_BLOCK.sub("", text or "").strip()
    fenced = _CODE_FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    if not cleaned:
        raise ValueError("the reply was empty")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # Fall back to the outermost {...} span when prose surrounds the object.
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"the reply was not valid JSON: {exc.msg}") from exc
    raise ValueError("the reply did not contain a JSON object")


def validate_reply(data: Any, schema: dict[str, Any] | type[BaseModel]) -> Any:
    """Validate parsed JSON against a pydantic model or a raw schema dict.

    With a pydantic model the data is fully validated and returned as a plain
    dict (``model_dump``). With a raw schema dict only the top-level shape is
    checked: the value must be an object containing every ``required`` key.

    Raises:
        ValueError: With a short, model-readable description of the problem.
    """
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        try:
            return schema.model_validate(data).model_dump()
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '(root)'}: {error['msg']}"
                for error in exc.errors()[:5]
            )
            raise ValueError(f"the reply did not match the expected shape: {problems}") from exc
    if schema.get("type") == "object":
        if not isinstance(data, dict):
            raise ValueError("the reply must be a JSON object")
        missing = [key for key in schema.get("required", []) if key not in data]
        if missing:
            raise ValueError(f"the reply is missing required keys: {', '.join(missing)}")
    return data
