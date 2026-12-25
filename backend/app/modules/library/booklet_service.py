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

from dataclasses import dataclass, field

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
    writer: str | None = None,
    questions: str | None = None,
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
    if chapters_en or brief or writer or questions:
        params = {}
        if chapters_en:
            params["chapters_en"] = chapters_en
        if brief:
            params["brief"] = booklet_spec.normalize(brief)
        if writer:
            if writer not in ("model_first", "extraction_first"):
                raise Conflict("مفيش كاتب بالاسم ده.")
            params["writer"] = writer
        if questions:
            if questions not in ("from_book", "writer"):
                raise Conflict("مفيش مصدر أسئلة بالاسم ده.")
            params["questions"] = questions
    if regenerate:
        # A rebuild is a rebuild: the worker must not resume a chapter that a
        # previous run left finished, whether it lives in this row's `result` or
        # in its own row. Without this, regenerate returned the old booklet with
        # the old questions and zero model calls, and looked like a success.
        params = dict(params or {})
        params["rebuild"] = True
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
        _set_params_privileged(job.id, params)
    if regenerate:
        # `regenerate` has to mean rebuild. The row keeps every chapter it has
        # written in `result`, so a requeued job found its own previous chapter,
        # skipped the writer, and returned the old booklet with the old questions
        # - a regenerate that regenerated nothing. The checkpoint exists so a
        # crash or a quota wall resumes; asking again is not resuming.
        _clear_result_privileged(job.id)
    _requeue_privileged(job.id)
    db.refresh(job)
    return job, True


def _clear_result_privileged(job_id: uuid.UUID) -> None:
    """Drop the chapters and drafts a previous attempt checkpointed."""
    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        session.execute(
            sql_text(
                "UPDATE booklet_jobs SET result = '{}'::jsonb, pages = NULL, "
                "pdf_sha256 = NULL, pdf_storage_key = NULL, pdf_byte_size = NULL, "
                "updated_at = now() WHERE id = :id"
            ),
            {"id": job_id},
        )
        session.commit()
    finally:
        session.close()


def _set_params_privileged(job_id: uuid.UUID, params: dict) -> None:
    """Store the caller's options on the privileged session.

    The student role cannot UPDATE this table by design, and writing `params`
    through the caller's session raised a permission error that reached the
    router as an exception - where a second defect turned it into a bare 500.
    Options are ours to write, like the requeue, after the router has proved the
    document belongs to the caller.
    """
    import json

    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        session.execute(
            sql_text(
                "UPDATE booklet_jobs SET params = CAST(:params AS jsonb), "
                "updated_at = now() WHERE id = :id"
            ),
            {"params": json.dumps(params), "id": job_id},
        )
        session.commit()
    finally:
        session.close()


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


@dataclass
class BookletProgress:
    """What the library row knows about a document's booklet, derived from the
    job rows and never stored beside them."""

    chapters_ready: int = 0
    has_booklet: bool = False
    chapters_planned: int | None = None
    page_budget: int | None = None
    chapters: list[dict] = field(default_factory=list)


def shelf_progress(
    db: Session, document_ids: list[uuid.UUID]
) -> dict[uuid.UUID, BookletProgress]:
    """Booklet state for a whole shelf, in one query.

    `ready_for` was written for one book and called once per book by the list,
    which is the shape that costs a query per row: twenty books on the shelf was
    sixty statements for one screen. Every document asked for is present in the
    result, so a caller never has to tell "not asked" from "nothing ready".

    Chapters are counted from two places on purpose. A whole-book job keeps its
    chapters in `result.chapters` as it writes them, one checkpoint per chapter,
    and only writes their own rows when it finishes. Reading the rows alone makes
    a job that died at chapter six of nine look like a job that never started,
    which is the state these numbers exist to show. `jsonb_array_length` keeps the
    chapter text out of the query: the count is what is needed, not the content.

    The per-chapter status is the job row's own status, so nothing here can lag
    the write that produced the chapter.
    """
    from sqlalchemy import and_, case, func

    out: dict[uuid.UUID, BookletProgress] = {d: BookletProgress() for d in document_ids}
    if not document_ids:
        return out
    chapters_in_result = case(
        (
            and_(
                BookletJob.chapter_n.is_(None),
                func.jsonb_typeof(BookletJob.result["chapters"]) == "array",
            ),
            func.jsonb_array_length(BookletJob.result["chapters"]),
        ),
        else_=0,
    )
    rows = db.execute(
        select(
            BookletJob.document_id,
            BookletJob.chapter_n,
            BookletJob.status,
            BookletJob.code,
            BookletJob.pages,
            BookletJob.updated_at,
            BookletJob.chapters_planned,
            BookletJob.page_budget,
            chapters_in_result,
        ).where(BookletJob.document_id.in_(document_ids))
    ).all()

    for (document_id, chapter_n, status, code, pages, updated_at,
         planned, budget, in_result) in rows:
        progress = out.get(document_id)
        if progress is None:
            continue
        if chapter_n is None:
            if status == "done":
                progress.has_booklet = True
            if planned:
                progress.chapters_planned = max(progress.chapters_planned or 0, int(planned))
            if budget:
                progress.page_budget = max(progress.page_budget or 0, int(budget))
            # The checkpoints are chapters that exist and are readable even though
            # their own rows have not been written yet.
            known = {c["n"] for c in progress.chapters}
            for n in range(1, int(in_result or 0) + 1):
                if n not in known:
                    progress.chapters.append(
                        {"n": n, "status": "done", "code": None, "pages": None,
                         "updated_at": updated_at, "retryable": False}
                    )
        else:
            progress.chapters.append(
                {"n": int(chapter_n), "status": status, "code": code,
                 "pages": pages, "updated_at": updated_at,
                 # Only a spent quota refills by itself. `no_text` needs a better
                 # upload, `blocked` is usually our bug, `model` needs a different
                 # strategy - none of those is a phone's decision to make.
                 "retryable": code == "quota"}
            )

    for progress in out.values():
        # A chapter that has both a checkpoint and a row is one chapter: keep the
        # row, because it carries the status, the code and the page count.
        by_n: dict[int, dict] = {}
        for chapter in sorted(progress.chapters, key=lambda c: c["n"]):
            by_n[chapter["n"]] = chapter
        progress.chapters = [by_n[n] for n in sorted(by_n)]
        progress.chapters_ready = sum(1 for c in progress.chapters if c["status"] == "done")
        if progress.chapters_planned is None and progress.chapters:
            # No plan was ever recorded: say so rather than guessing the total.
            progress.chapters_planned = None
    return out


def ready_for(db: Session, document_id: uuid.UUID) -> tuple[int, bool]:
    """How many chapters are readable, and whether a whole-book PDF exists."""
    progress = shelf_progress(db, [document_id]).get(document_id)
    if progress is None:
        return 0, False
    return progress.chapters_ready, progress.has_booklet


def ready_for_many(
    db: Session, document_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, bool]]:
    """The same two numbers for a whole shelf, from the one query."""
    return {
        document_id: (p.chapters_ready, p.has_booklet)
        for document_id, p in shelf_progress(db, document_ids).items()
    }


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
    return payload_from_chapter(chapter, document_id)


def chapter_for(
    db: Session,
    document_id: uuid.UUID,
    chapter_n: int | None = None,
    tier: str = "standard",
) -> dict | None:
    """The chapter the app reads, from whichever place actually has it.

    **The job row first, then the stored chapter.** The PDF route has always
    served from the store, so a chapter a student can open was already readable
    while this route answered 404 for the same chapter, because the job behind it
    had failed or been cancelled. That made the quiz unreachable on every chapter
    that was written by the fill rather than by a finished job - which is most of
    them - and the app reads this route for `question_count`.

    So the order is the same one `booklet_books.stored()` uses: the exact thing
    if it is usable, otherwise the real chapter for `(blob, chapter, tier)`. The
    payload is identical either way; only the place it came from differs.
    """
    job = get(db, document_id, chapter_n)
    if job is not None and job.status == "done":
        payload = chapter_payload(job, document_id)
        if payload is not None:
            return payload

    if chapter_n is None:
        # Without a number there is nothing to look up in the store: a whole-book
        # job that is not usable has no single chapter to fall back to.
        return None

    document = db.get(Document, document_id)
    if document is None:
        return None
    blob = _blob_of(db, document)
    if blob is None:
        return None

    from app.modules.library import booklet_books  # local: keeps import order free
    from final_engine import booklet_spec

    tiers = [tier] + [t for t in booklet_spec.QUALITY_TIERS if t != tier]
    for candidate in tiers:
        try:
            chapter = booklet_books.stored(db, blob.id, chapter_n, candidate)
        except booklet_books.ChapterNotStored:
            continue
        return payload_from_chapter(chapter, document_id)
    return None


def payload_from_chapter(chapter: dict | None, document_id: uuid.UUID) -> dict | None:
    """One payload shape, whichever place the chapter came from."""
    if not chapter:
        return None
    return {
        "document_id": str(document_id),
        "chapter": chapter.get("n"),
        # the number the student is quizzed on: the questions this chapter will
        # print, whatever path produced them
        "question_count": len([q for q in (chapter.get("questions") or []) if isinstance(q, dict)]),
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
