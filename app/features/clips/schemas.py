"""Request and model-reply shapes for the clip drafter.

Request models reject unknown keys and oversized values at the edge, so the
service never has to wonder what it was handed. Model-reply classes are used
by the LLM adapter for structured output and validation.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.errors import InvalidInput

MAX_CLIP_CHARS = 4000
MAX_NOTE_CHARS = 200
FIELDS = ("headline", "description", "caption")
FieldName = Literal["headline", "description", "caption"]
EventType = Literal["", "wicket", "six", "four", "fifty", "hundred", "catch", "run out", "other"]

# C0 controls other than tab, newline and carriage return; and UTF-16 surrogates.
_FORBIDDEN_CODES = frozenset({*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F})


def _plain(value: str) -> str:
    """Reject control characters and unpaired surrogates in any text field."""
    for char in value:
        code = ord(char)
        if code in _FORBIDDEN_CODES or 0xD800 <= code <= 0xDFFF:
            raise ValueError("contains characters that are not allowed")
    return value


class _Request(BaseModel):
    """Base for request bodies: strict about unknown keys."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ClipContext(_Request):
    """Optional facts the editor supplies alongside the clip text."""

    match: str = Field(default="", max_length=120)
    teams: list[str] = Field(default_factory=list, max_length=2)
    event_type: EventType = ""
    players: list[str] = Field(default_factory=list, max_length=6)
    over: str = Field(default="", max_length=10)
    score: str = Field(default="", max_length=40)

    @field_validator("match", "over", "score")
    @classmethod
    def _check_text(cls, value: str) -> str:
        return _plain(value)

    @field_validator("teams", "players")
    @classmethod
    def _check_names(cls, values: list[str]) -> list[str]:
        cleaned = [_plain(value.strip()) for value in values if value and value.strip()]
        if any(len(value) > 60 for value in cleaned):
            raise ValueError("each name must be 60 characters or fewer")
        return cleaned

    def as_facts(self) -> dict[str, Any]:
        """Only the fields the editor actually filled in."""
        return {key: value for key, value in self.model_dump().items() if value}


class DraftRequest(_Request):
    """Body of ``POST /api/clips/draft``."""

    clip_text: str = Field(min_length=1, max_length=MAX_CLIP_CHARS)
    language: Literal["auto", "hi", "en"] = "auto"
    context: ClipContext = Field(default_factory=ClipContext)
    tone: Literal["neutral", "energetic", "analytical"] = "neutral"
    verify_stats: bool = False

    @field_validator("clip_text")
    @classmethod
    def _check_clip_text(cls, value: str) -> str:
        return _plain(value)


class ValidateRequest(_Request):
    """Body of ``POST /api/clips/validate``."""

    # Text is checked as typed, so whitespace must not be stripped here.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    field: FieldName
    text: str = Field(max_length=MAX_CLIP_CHARS)


class RegenerateRequest(_Request):
    """Body of ``POST /api/clips/regenerate``."""

    clip_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    field: FieldName
    item_id: str = Field(pattern=r"^[hdc][1-9]$")
    note: str = Field(default="", max_length=MAX_NOTE_CHARS)

    @field_validator("note")
    @classmethod
    def _check_note(cls, value: str) -> str:
        return _plain(value)


class Decision(_Request):
    """One editor decision inside a review."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    item_id: str = Field(pattern=r"^[hdc][1-9]$")
    text: str = Field(max_length=MAX_CLIP_CHARS)
    outcome: Literal["approved", "rejected"]

    @field_validator("text")
    @classmethod
    def _check_text(cls, value: str) -> str:
        return _plain(value)


class ReviewRequest(_Request):
    """Body of ``POST /api/clips/review``."""

    clip_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    decisions: list[Decision] = Field(min_length=1, max_length=20)


def parse_request(model: type[BaseModel], payload: Any) -> Any:
    """Validate a request body, turning pydantic's error into a 400.

    Only the first problem is reported, phrased for a person rather than as a
    schema path, and the offending value is never echoed back.
    """
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        if first["type"] == "extra_forbidden":
            # The location here is a key the client invented; do not echo it.
            raise InvalidInput("The request body contains a field that is not accepted.") from exc
        location = ".".join(str(part) for part in first["loc"]) or "body"
        raise InvalidInput(f"'{location}': {first['msg']}.") from exc


# --------------------------------------------------------------------------
# Model replies
# --------------------------------------------------------------------------
class DraftItem(BaseModel):
    """One candidate piece of copy."""

    text: str
    angle: str = ""
    facts_used: list[str] = Field(default_factory=list)


class ClipDraft(BaseModel):
    """Reply to the drafting prompt."""

    headlines: list[DraftItem]
    descriptions: list[DraftItem]
    captions: list[DraftItem]


class Entity(BaseModel):
    """A name found while translating Hindi clip text."""

    text: str
    english: str
    kind: Literal["player", "team", "venue", "other"] = "other"


class Translation(BaseModel):
    """Reply to the Hindi translation prompt."""

    gloss: str
    entities: list[Entity] = Field(default_factory=list)


class RepairedItem(BaseModel):
    id: str
    text: str


class RepairResult(BaseModel):
    """Reply to the repair prompt."""

    items: list[RepairedItem]
