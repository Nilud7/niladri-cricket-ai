"""A provider that never touches the network.

It has two jobs:

* **Tests** queue exact replies (or exceptions) and then assert on the
  requests the code under test made. In strict mode an unexpected call fails
  loudly, which catches accidental extra model calls.
* **Offline demo mode** (``LLM_PROVIDER=fake``) returns small canned replies so
  the whole web flow can be exercised without an API key or a local model.
  The UI shows a banner in this mode; nothing it produces is model output.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from app.config import Settings
from app.core.llm.base import LLMRequest, ProviderReply

Scripted = str | dict[str, Any] | list[Any] | Exception | Callable[[LLMRequest], Any]

_CANNED_SQL = (
    "SELECT batter, SUM(batter_runs) AS runs, "
    "COUNT(*) FILTER (WHERE is_batter_ball) AS balls "
    "FROM v_balls GROUP BY batter ORDER BY runs DESC LIMIT 5"
)
_CANNED_NOTE = "Offline demo mode: this is a canned reply, not a model's answer to your input."


class FakeProvider:
    """Scripted or canned stand-in for a real model provider."""

    name = "fake"

    def __init__(
        self,
        responses: Iterable[Scripted] = (),
        *,
        model: str = "fake-canned",
        name: str = "fake",
        strict: bool = False,
    ) -> None:
        self.name = name
        self.model = model
        self.calls: list[LLMRequest] = []
        self._queue: deque[Scripted] = deque(responses)
        self._strict = strict

    @classmethod
    def from_settings(cls, settings: Settings) -> FakeProvider:
        return cls(model=settings.model_for("fake"))

    def queue(self, *responses: Scripted) -> None:
        """Append replies to be returned by the next calls, in order."""
        self._queue.extend(responses)

    @property
    def pending(self) -> int:
        """Scripted replies not yet consumed (tests assert this reaches zero)."""
        return len(self._queue)

    def complete(self, request: LLMRequest) -> ProviderReply:
        self.calls.append(request)
        if self._queue:
            item = self._queue.popleft()
            if isinstance(item, Exception):
                raise item
            if callable(item):
                item = item(request)
            text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            return ProviderReply(text=text, model=self.model)
        if self._strict:
            raise AssertionError("FakeProvider received a call it had no scripted reply for")
        return ProviderReply(text=_canned_reply(request), model=self.model)


def _canned_reply(request: LLMRequest) -> str:
    """Pick a plausible reply from the shape of the requested JSON schema."""
    properties = (request.json_schema or {}).get("properties", {})
    payload = _payload(request.user)
    if set(properties) == {"status", "answer"}:
        # The connectivity check in scripts/check_llm.py.
        return json.dumps({"status": "ok", "answer": 4})
    if "sql" in properties:
        reply: dict[str, Any] = {
            "status": "ok",
            "sql": _CANNED_SQL,
            "assumptions": [_CANNED_NOTE],
            "clarifying_question": "",
            "unanswerable_reason": "",
        }
    elif "answer" in properties:
        reply = {
            "answer": "Offline demo mode: the table shows the five highest run scorers in the "
            "database, whatever was asked. Set LLM_PROVIDER to gemini or ollama for real answers.",
            "key_numbers": [],
            "caveats": [_CANNED_NOTE],
        }
    elif "gloss" in properties:
        reply = {"gloss": "[offline demo: no translation was performed]", "entities": []}
    elif "headlines" in properties:
        snippet = " ".join(str(payload.get("clip_text", "")).split())[:40]

        def options(label: str) -> list[dict[str, Any]]:
            return [
                {"text": f"Demo {label} {n}: {snippet}", "angle": "offline-demo", "facts_used": []}
                for n in (1, 2, 3)
            ]

        reply = {
            "headlines": options("headline"),
            "descriptions": options("description"),
            "captions": options("caption"),
        }
    elif "items" in properties:
        reply = {
            "items": [
                {"id": item.get("id", ""), "text": str(item.get("text", ""))[: item.get("max", 60)]}
                for item in payload.get("items", [])
            ]
        }
    else:
        return _CANNED_NOTE
    return json.dumps(reply, ensure_ascii=False)


def _payload(user_message: str) -> dict[str, Any]:
    """Features send the user message as a JSON object; tolerate anything else."""
    try:
        data = json.loads(user_message)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
