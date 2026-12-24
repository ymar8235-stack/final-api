"""Booklet jobs: the row the API writes and the worker claims.

The rules that matter here, and why they are here rather than in the router:

- **A booklet needs a finished ingest.** Generating from half a book produces a
  booklet whose index is missing chapters and whose page numbers are real but
  belong to pages that were never read. That is worse than no booklet, so the
  request is refused with a reason a student can act on, in Arabic.
- **One booklet per (document, chapter).** A student who taps the same button
  twice gets the same job, not two copies and not two PDFs in storage. A failed
  job is retried in place. `regenerate` re-queues a finished one.
- **Chapter first, book later, or the other way round.** A whole-book job takes
  any chapter that already exists as its own row instead of paying for it again,
  and a finished whole-book job leaves a row per chapter behind, so a later
  request for one chapter is a lookup.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, Unavailable
from app.modules.library.models import BookletJob, Document, DocumentBlob

# What the student reads when the button cannot work yet. Arabic on purpose:
# it is the one string in this flow the student is meant to act on.
NOT_READY = (
    "الكتاب لسه بيتجهّز. استنى لما يخلص التجهيز (هتلاقيه في المكتبة جاهز) "
    "وبعدين اعمل المذكرة."
)
FAILED_INGEST = (
    "تجهيز الكتاب فشل، فمش هنقدر نعمل منه مذكرة. ارفع الكتاب تاني أو جرّب كتاب تاني."
)
NO_TEXT = (
    "الكتاب مافيهوش نص كفاية نعمل منه مذكرة: الصفحات مقروءة كصور بس."
)
NO_MODEL = (
    "توليد المذكرة محتاج موديل ذكاء اصطناعي، ولسه مش متظبط على السيرفر. "
    "المشكلة عندنا مش عندك."
)


def get(db: Session, document_id: uuid.UUID, chapter: int | None = None) -> BookletJob | None:
    query = select(BookletJob).where(BookletJob.document_id == document_id)
    if chapter is None:
        query = query.where(BookletJob.chapter_n.is_(None))
    else:
        query = query.where(BookletJob.chapter_n == chapter)
    return db.scalar(query)


def _blob_of(db: Session, document: Document) -> DocumentBlob | None:
    return db.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))


def request(
    db: Session,
    document: Document,
    *,
    regenerate: bool = False,
    chapter: int | None = None,
    chapters_en: dict[str, str] | None = None,
    brief: dict | None = None,
) -> tuple[BookletJob, bool]:
    """Create, reuse or re-queue this document's booklet job.

    Returns the row and whether the caller should expect new work (True when the
    row was just queued for this call).
    """
    from final_engine import llm

    if not llm.configured():
        # Queueing a job that cannot run would show the student a spinner that
        # never ends. Refuse up front and say whose problem it is.
        raise Unavailable(NO_MODEL)

    blob = _blob_of(db, document)
    if blob is None:
        raise Conflict(FAILED_INGEST)
    if blob.extraction_state == "failed":
        raise Conflict(FAILED_INGEST)
    if blob.extraction_state in ("pending", "extracting"):
        raise Conflict(NOT_READY)
    if blob.extraction_state != "extracted":
        # 'skipped' and anything new: there is nothing to build a booklet from.
        raise Conflict(NO_TEXT)

    from final_engine import booklet_spec

    params: dict | None = None
    if chapters_en or brief:
        params = {}
        if chapters_en:
            params["chapters_en"] = chapters_en
        if brief:
            params["brief"] = booklet_spec.normalize(brief)
    job = get(db, document.id, chapter)

    if job is None:
        job = BookletJob(
            document_id=document.id,
            chapter_n=chapter,
            student_profile_id=document.student_profile_id,
            status="queued",
            stage="queued",
            progress_pct=0,
            params=params,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return job, True

    if job.status in ("queued", "running"):
        return job, False

    if job.status == "done" and not regenerate:
        return job, False

    # failed, or a done job the caller asked to rebuild. The student role cannot
    # UPDATE this table by design, so the requeue happens on the privileged
    # session and the caller's session only reads the result back.
    if params:
        job.params = params
        db.commit()
    _requeue_privileged(job.id)
    db.refresh(job)
    return job, True


def _requeue_privileged(job_id: uuid.UUID) -> None:
    """Put a failed or finished job back in the queue, on the privileged session.

    Deliberately not a grant to the student role. `0010` gives `authenticated`
    SELECT and INSERT only, because a client that could UPDATE this row could
    claim its booklet was finished and point `pdf_storage_key` anywhere. The
    requeue is ours to do, not theirs: the router has already proved the document
    belongs to the caller, and this touches one row by id.
    """
    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        session.execute(
            sql_text(
                "UPDATE booklet_jobs SET status = 'queued', stage = 'queued', "
                "progress_pct = 0, error = NULL, attempts = 0, claimed_at = NULL, "
                "updated_at = now() WHERE id = :id"
            ),
            {"id": job_id},
        )
        session.commit()
    finally:
        session.close()


def ready_for(db: Session, document_id: uuid.UUID) -> tuple[int, bool]:
    """How many chapters are readable, and whether a whole-book row exists.

    One query, because the library list needs this for every book on the shelf
    and a client on a metered connection should not ask per book.
    """
    from sqlalchemy import func

    rows = db.execute(
        select(BookletJob.chapter_n, func.count(BookletJob.id))
        .where(BookletJob.document_id == document_id, BookletJob.status == "done")
        .group_by(BookletJob.chapter_n)
    ).all()
    chapters = sum(count for chapter_n, count in rows if chapter_n is not None)
    has_booklet = any(chapter_n is None for chapter_n, _ in rows)
    return chapters, has_booklet


def chapter_payload(job: BookletJob, document_id: uuid.UUID) -> dict | None:
    """The structured chapter, in the shape the app can act on.

    The PDF is what gets printed. This is what gets tapped: every claim carries
    its page as a number next to the document id, so the app can open the book at
    that page instead of parsing «ص ٤٧» out of a sentence.
    """
    chapter = (job.result or {}).get("chapter")
    if not chapter:
        # A job that finished before `chapter` was written kept its text under
        # `chapters`; read it rather than telling the student there is none.
        stored = [c for c in ((job.result or {}).get("chapters") or []) if isinstance(c, dict)]
        chapter = stored[0] if stored else None
    if not chapter:
        return None
    return {
        "document_id": str(document_id),
        "chapter": chapter.get("n"),
        "title_ar": chapter.get("title_ar"),
        "title_en": chapter.get("title_en") or "",
        "page_start": chapter.get("page_start"),
        "page_end": chapter.get("page_end"),
        "thesis": (chapter.get("plan") or {}).get("thesis") or "",
        "intro": chapter.get("intro") or "",
        "sections": [
            {
                "title": s.get("title"),
                "page": s.get("page"),
                "explanation": s.get("explanation") or [],
                "example": s.get("example"),
                "table": s.get("table"),
            }
            for s in (chapter.get("sections") or [])
        ],
        "points": chapter.get("points") or [],
        "definitions": chapter.get("definitions") or [],
        "questions": chapter.get("questions") or [],
        "source": {
            "document_id": str(document_id),
            "pages": [chapter.get("page_start"), chapter.get("page_end")],
        },
        "model": chapter.get("model") or "",
    }


def download_path(job: BookletJob) -> str:
    base = f"/v1/library/documents/{job.document_id}/booklet/pdf"
    return base if job.chapter_n is None else f"{base}?chapter={job.chapter_n}"
