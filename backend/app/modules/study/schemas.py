"""The assistant's HTTP shapes.

The engine's own schema.json is the contract for what the engine returns; it is
validated at the boundary in answer_service. These models are the projection the
client sees, which adds one thing the engine does not carry: how to render the
page. That is `display_page` and `page_source`, and they follow a single rule.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field


class PageRef(BaseModel):
    document_id: uuid.UUID
    document_title: str
    file_page: int = Field(ge=1, description="Page inside the file. Always present.")
    page_label: str | None = Field(
        default=None, description="Number printed on the page, when it could be read."
    )
    display_page: str = Field(description="What to show the student.")
    page_source: str = Field(description="'printed' when the label was used, else 'file'.")


class CitationOut(PageRef):
    segment_id: uuid.UUID | None = None
    heading: str | None = None
    quote: str = Field(min_length=1, description="Verbatim. Never re-worded.")
    confidence: float | None = None


class RefusalOut(BaseModel):
    """A refusal a client can render without understanding a single code."""

    reason: str
    label: str = Field(description="Short Arabic label. Never show `reason` to a student.")
    is_failure: bool = Field(
        default=True,
        description="False when the refusal is a normal end of topic, not an error.",
    )
    unknown: list[str] = []
    nearest: list[PageRef] = []
    message: str | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    document_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None


class UnreadableOut(BaseModel):
    """We could not read the page, which is not the same as "not in the book".

    The distinction is the most important one in the product: a refusal says the
    material does not answer the question, this says we failed to read it. Telling
    a student the first when the truth is the second is how they stop trusting the
    answers that are right.
    """

    scope: str = Field(description="document or page")
    page: int | None = None
    page_label: str | None = None
    confidence: float | None = None
    unreadable_segments: int = 0
    nearest: list[PageRef] = []


class AnswerOut(BaseModel):
    """Three states, mutually exclusive, and the client must never confuse them.

    answered: every claim carries a page and a verbatim quote.
    refused: the book does not contain the answer.
    unreadable: the page could not be read, so we do not know what it contains.
    """

    conversation_id: uuid.UUID
    status: str = Field(
        description="'answered', 'refused' or 'unreadable'. Branch on this, not on text."
    )
    intent: str
    message: str
    citations: list[CitationOut] = []
    binding: dict[str, Any] | None = None
    followup: Any = None
    refusal: RefusalOut | None = None
    unreadable: UnreadableOut | None = None
    page_rule: str = Field(description="printed_label | file_page | mixed")
    document: PageRef | None = None
    session_state: dict[str, Any]
