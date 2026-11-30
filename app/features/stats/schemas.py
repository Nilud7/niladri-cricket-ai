"""Shapes of the JSON the model returns to the stats pipeline.

Each class is used twice by the LLM adapter: converted to JSON Schema for the
provider's structured-output mode, and used to validate the reply. Fields have
defaults so that a model omitting an empty field does not fail validation,
while the schema sent to the provider still marks every field as required.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SqlGeneration(BaseModel):
    """Reply to the SQL-generation and SQL-repair prompts."""

    status: Literal["ok", "needs_clarification", "unanswerable"]
    sql: str = ""
    assumptions: list[str] = Field(default_factory=list)
    clarifying_question: str = ""
    unanswerable_reason: str = ""


class KeyNumber(BaseModel):
    """One headline figure in an answer."""

    # Models often return 142.86 instead of "142.86"; accept both.
    model_config = ConfigDict(coerce_numbers_to_str=True)

    label: str
    value: str


class AnswerDraft(BaseModel):
    """Reply to the answer prompt."""

    answer: str
    key_numbers: list[KeyNumber] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
