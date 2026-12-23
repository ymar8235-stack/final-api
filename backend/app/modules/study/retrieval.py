"""Retrieval over a student's own documents.

Two-tier on purpose:

1. Strict: every term in the question must appear. These are the only passages
   allowed to become claims.
2. Loose: if strict finds nothing, the terms are OR-ed, and the result is used
   only to show the student the nearest pages so they can see what their book
   does cover. Loose hits never become claims.

Both run on the student session, so the RLS policies on segments and documents
already restrict the search to this student's library. There is no ownership
clause in the SQL because there is no way to write one that the database would
believe: a segment belonging to someone else is simply not visible.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

# Segments the pipeline already told us are unreliable never become claims.
EXCLUDED_FLAGS = ("low_confidence", "not_read")
EXCLUDED_KINDS = ("unreadable", "figure", "header", "footer", "page_number")

# Shorter than this and the term is almost certainly an Arabic function word
# (ما، هو، في، من) that would match half the book.
MIN_LOOSE_TERM_LENGTH = 3


@dataclass(frozen=True)
class SegmentHit:
    segment_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    blob_id: uuid.UUID
    file_page: int
    page_label: str | None
    kind: str
    text: str
    confidence: float | None
    rank: float
    flags: list[str]


_SEARCH_SQL = text(
    """
    WITH q AS (
        SELECT websearch_to_tsquery('simple', final_ar_normalize(:question)) AS query
    )
    SELECT s.id, s.page_number, s.page_label, s.kind, s.text, s.confidence, s.flags,
           ts_rank_cd(s.tsv, q.query) AS rank,
           d.id AS document_id, d.title AS document_title, d.blob_id
    FROM segments s
    JOIN documents d ON d.blob_id = s.blob_id
    CROSS JOIN q
    WHERE s.tsv @@ q.query
      AND s.kind <> ALL(:excluded_kinds)
      AND NOT (s.flags && :excluded_flags)
      AND (:document_id IS NULL OR d.id = :document_id)
      AND (:subject_id IS NULL OR d.subject_id = :subject_id)
    ORDER BY rank DESC, s.page_number ASC, s.order_index ASC
    LIMIT :limit
    """
)

_NEAREST_SQL = text(
    """
    WITH terms AS (
        SELECT array_agg(DISTINCT t) AS words
        FROM regexp_split_to_table(final_ar_normalize(:question), '\\s+') AS t
        WHERE length(t) >= :min_len
    ),
    q AS (
        SELECT to_tsquery('simple', array_to_string(words, ' | ')) AS query
        FROM terms WHERE words IS NOT NULL
    )
    SELECT s.id, s.page_number, s.page_label, s.kind, s.text, s.confidence, s.flags,
           ts_rank_cd(s.tsv, q.query) AS rank,
           d.id AS document_id, d.title AS document_title, d.blob_id
    FROM segments s
    JOIN documents d ON d.blob_id = s.blob_id
    CROSS JOIN q
    WHERE s.tsv @@ q.query
      AND s.kind <> ALL(:excluded_kinds)
      AND NOT (s.flags && :excluded_flags)
      AND (:document_id IS NULL OR d.id = :document_id)
      AND (:subject_id IS NULL OR d.subject_id = :subject_id)
    ORDER BY rank DESC, s.page_number ASC
    LIMIT :limit
    """
)


def _rows_to_hits(rows) -> list[SegmentHit]:
    return [
        SegmentHit(
            segment_id=r.id,
            document_id=r.document_id,
            document_title=r.document_title,
            blob_id=r.blob_id,
            file_page=r.page_number,
            page_label=r.page_label,
            kind=r.kind,
            text=r.text,
            confidence=float(r.confidence) if r.confidence is not None else None,
            rank=float(r.rank),
            flags=list(r.flags or []),
        )
        for r in rows
    ]


def search(
    db: Session,
    question: str,
    *,
    limit: int = 5,
    document_id: uuid.UUID | None = None,
    subject_id: uuid.UUID | None = None,
) -> list[SegmentHit]:
    """Strict match. Only these become claims."""
    if not question.strip():
        return []
    rows = db.execute(
        _SEARCH_SQL,
        {
            "question": question,
            "limit": limit,
            "document_id": document_id,
            "subject_id": subject_id,
            "excluded_kinds": list(EXCLUDED_KINDS),
            "excluded_flags": list(EXCLUDED_FLAGS),
        },
    ).all()
    return _rows_to_hits(rows)


def nearest(
    db: Session,
    question: str,
    *,
    limit: int = 3,
    document_id: uuid.UUID | None = None,
    subject_id: uuid.UUID | None = None,
) -> list[SegmentHit]:
    """Loose match, shown to the student as 'nearest pages'. Never cited."""
    if not question.strip():
        return []
    rows = db.execute(
        _NEAREST_SQL,
        {
            "question": question,
            "limit": limit,
            "document_id": document_id,
            "subject_id": subject_id,
            "min_len": MIN_LOOSE_TERM_LENGTH,
            "excluded_kinds": list(EXCLUDED_KINDS),
            "excluded_flags": list(EXCLUDED_FLAGS),
        },
    ).all()
    return _rows_to_hits(rows)
