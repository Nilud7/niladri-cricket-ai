"""Structured-output helpers: schema conversion, tolerant parsing, validation."""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import BaseModel, Field

from app.core.validators.json_schema import parse_json_reply, to_provider_schema, validate_reply


class Item(BaseModel):
    text: str
    tags: list[str] = Field(default_factory=list)


class Reply(BaseModel):
    status: Literal["ok", "error"]
    items: list[Item] = Field(default_factory=list)
    note: str = ""


def test_schema_is_flat_portable_and_marks_every_property_required():
    schema = to_provider_schema(Reply)
    assert schema["type"] == "object"
    assert schema["required"] == ["status", "items", "note"]
    assert schema["properties"]["status"]["enum"] == ["ok", "error"]
    item = schema["properties"]["items"]["items"]
    assert item["type"] == "object" and item["required"] == ["text", "tags"]
    flat = str(schema)
    for unsupported in ("$ref", "$defs", "title", "default"):
        assert unsupported not in flat


@pytest.mark.parametrize(
    "text",
    [
        '{"a": 1}',
        '  {"a": 1}  ',
        '```json\n{"a": 1}\n```',
        '```\n{"a": 1}\n```',
        'Here is the JSON you asked for:\n{"a": 1}\nHope that helps.',
        '<think>Let me reason {about} this.</think>{"a": 1}',
    ],
)
def test_common_wrappers_are_tolerated(text):
    assert parse_json_reply(text) == {"a": 1}


@pytest.mark.parametrize("text", ["", "   ", "no json here", '{"a": ', "```json\n```"])
def test_unrecoverable_text_raises(text):
    with pytest.raises(ValueError):
        parse_json_reply(text)


def test_validation_with_a_model_returns_a_plain_dict_with_defaults():
    data = validate_reply({"status": "ok", "items": [{"text": "x"}]}, Reply)
    assert data == {"status": "ok", "items": [{"text": "x", "tags": []}], "note": ""}


def test_validation_errors_name_the_field():
    with pytest.raises(ValueError, match="status"):
        validate_reply({"status": "maybe"}, Reply)
    with pytest.raises(ValueError, match=r"items\.0\.text"):
        validate_reply({"status": "ok", "items": [{}]}, Reply)


def test_raw_schema_checks_shape_and_required_keys():
    schema = {"type": "object", "required": ["a", "b"]}
    assert validate_reply({"a": 1, "b": 2}, schema) == {"a": 1, "b": 2}
    with pytest.raises(ValueError, match="missing required keys: b"):
        validate_reply({"a": 1}, schema)
    with pytest.raises(ValueError, match="must be a JSON object"):
        validate_reply([1, 2], schema)
