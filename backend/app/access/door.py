"""The single door for student-owned rows.

The rule this module exists to enforce
--------------------------------------
Every function here takes a session and ids. None takes a `user_id` or a
`student_profile_id` argument, and none ever will. Identity comes from the
transaction (`app_current_user_id()`, set by app.core.db.student_session), and
ownership is enforced by the RLS policies in migration 0004.

Why this matters more than style: the careless break is a new route that reads a
file id out of the request and trusts it. Written the obvious way, that route
does `SELECT * FROM documents WHERE id = :id` and is safe only if someone
remembered the ownership clause. Written through this module, the query has no
ownership clause to forget, because the database applies it.

Two consequences worth stating:

- These functions must be given a session from `get_student_db`. Handed the
  privileged session, they would return everything, and the safety would be
  imaginary. That is checked in tests/test_rls.py.
- A row the caller may not see is reported as NotFound, never as Forbidden.
  Saying "forbidden" confirms the row exists, which is itself a leak.

Nothing in this module reaches for a service key. Student requests never need
one, and the only code that may hold one lives under app/jobs/ (enforced by
scripts/check_service_key_usage.py).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import NotFound
from app.modules.academic.models import ClassSession, StudentProfile, Subject
from app.modules.library.models import Chunk, Document, DocumentBlob, DocumentPage, Segment


def student_id(db: Session) -> uuid.UUID:
    """The caller's id, read from the transaction rather than from the request."""
    from sqlalchemy import text

    from app.core.errors import Unauthorized

    value = db.execute(text("SELECT app_current_user_id()")).scalar()
    if value is None:
        raise Unauthorized("token is not valid")
    return value


# --------------------------------------------------------------------- profile
def find_profile(db: Session) -> StudentProfile | None:
    """The caller's profile, or None when they have not created one yet."""
    return db.scalar(select(StudentProfile).where(StudentProfile.user_id == student_id(db)))


def require_profile(db: Session) -> StudentProfile:
    profile = find_profile(db)
    if profile is None:
        raise NotFound("لسه مفيش ملف دراسي محفوظ. كمّل بياناتك الدراسية الأول وبعدين جرّب تاني.")
    return profile


# -------------------------------------------------------------------- subjects
def list_subjects(db: Session) -> list[Subject]:
    return list(
        db.scalars(
            select(Subject)
            .where(Subject.student_profile_id == require_profile(db).id)
            .order_by(Subject.created_at, Subject.title_ar)
        )
    )


def get_subject(db: Session, subject_id: uuid.UUID) -> Subject:
    """By id only. A subject belonging to someone else simply is not there."""
    subject = db.scalar(select(Subject).where(Subject.id == subject_id))
    if subject is None:
        raise NotFound("المادة دي مش موجودة عندك. اختار مادة من قايمتك.")
    return subject


def get_session(db: Session, session_id: uuid.UUID) -> ClassSession:
    row = db.scalar(select(ClassSession).where(ClassSession.id == session_id))
    if row is None:
        raise NotFound("class session not found")
    return row


# -------------------------------------------------------------------- library
def list_documents(db: Session) -> list[Document]:
    return list(
        db.scalars(
            select(Document)
            .where(Document.student_profile_id == require_profile(db).id)
            .order_by(Document.created_at.desc())
        )
    )


def get_document(db: Session, document_id: uuid.UUID) -> Document:
    """The exact shape of the attack the security review described.

    A student pastes someone else's document id into the URL. This returns
    NotFound because the policy on documents filters the row out, not because
    this function remembered to compare owners.
    """
    document = db.scalar(select(Document).where(Document.id == document_id))
    if document is None:
        raise NotFound("document not found")
    return document


def get_blob(db: Session, blob_id: uuid.UUID) -> DocumentBlob:
    blob = db.scalar(select(DocumentBlob).where(DocumentBlob.id == blob_id))
    if blob is None:
        raise NotFound("document not found")
    return blob


def get_page(db: Session, document_id: uuid.UUID, page_number: int) -> DocumentPage:
    """Page text for the reader. Scoped by walking through an owned document."""
    document = get_document(db, document_id)
    page = db.scalar(
        select(DocumentPage).where(
            DocumentPage.blob_id == document.blob_id,
            DocumentPage.page_number == page_number,
        )
    )
    if page is None:
        raise NotFound("page not found")
    return page


def list_page_segments(db: Session, document_id: uuid.UUID, page_number: int) -> list[Segment]:
    """Segments on one page, in reading order, for the reader.

    Scoped by walking through an owned document first, so a page number from
    someone else's book returns nothing.
    """
    document = get_document(db, document_id)
    return list(
        db.scalars(
            select(Segment)
            .where(
                Segment.blob_id == document.blob_id,
                Segment.page_number == page_number,
            )
            .order_by(Segment.order_index)
        )
    )


def get_segment(db: Session, segment_id: uuid.UUID) -> Segment:
    segment = db.scalar(select(Segment).where(Segment.id == segment_id))
    if segment is None:
        raise NotFound("segment not found")
    return segment


def get_chunk(db: Session, chunk_id: uuid.UUID) -> Chunk:
    chunk = db.scalar(select(Chunk).where(Chunk.id == chunk_id))
    if chunk is None:
        raise NotFound("chunk not found")
    return chunk
