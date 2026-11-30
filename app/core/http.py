"""Small request helpers shared by every blueprint."""

from __future__ import annotations

import re
from typing import Any

from flask import request

from app.core.errors import InvalidInput

# C0 controls other than tab, newline and carriage return, plus DEL.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Unpaired UTF-16 surrogates are legal in JSON escapes but cannot be stored
# or encoded as UTF-8, so they are rejected at the edge.
_SURROGATES = re.compile(r"[\ud800-\udfff]")


def json_body() -> dict[str, Any]:
    """Return the request body as a JSON object.

    Requiring ``Content-Type: application/json`` is also a cross-site request
    forgery defence: a plain HTML form on another site cannot send that
    content type without a CORS preflight, which this app never approves.

    Raises:
        InvalidInput: If the body is missing, not JSON, or not an object.
    """
    if not request.is_json:
        raise InvalidInput("Send the request body as JSON with Content-Type: application/json.")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise InvalidInput("The request body must be a JSON object.")
    return body


def clean_text(value: Any, *, field: str, max_chars: int, allow_empty: bool = False) -> str:
    """Validate one plain-text input field and return it stripped.

    Args:
        value: The raw value from the request body.
        field: Field name, used in error messages.
        max_chars: Maximum length in Unicode code points.
        allow_empty: Whether an empty string is acceptable.

    Raises:
        InvalidInput: If the value is not text, is empty, is too long or
            contains control characters.
    """
    if not isinstance(value, str):
        raise InvalidInput(f"'{field}' must be text.")
    if _SURROGATES.search(value) or _CONTROL_CHARS.search(value):
        raise InvalidInput(f"'{field}' contains characters that are not allowed.")
    text = value.strip()
    if not text and not allow_empty:
        raise InvalidInput(f"'{field}' must not be empty.")
    if len(text) > max_chars:
        raise InvalidInput(
            f"'{field}' is too long: {len(text)} characters, the maximum is {max_chars}."
        )
    return text
