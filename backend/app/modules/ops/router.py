"""Operator diagnostics for the booklet queue.

Three times in one evening a failed job had to be diagnosed from a log somebody
else could read: the row already stores the attempts list, the per-call timings
and the raw failure text, and the API deliberately does not expose any of it to a
student. This route returns it to an operator behind a key of its own.

Two rules, both learned the hard way:

- **404, never 403, when the key is missing or wrong.** A 403 advertises that the
  route exists; an ops surface nobody can enumerate is an ops surface nobody
  probes.
- **The key is its own setting** (`FINAL_BOOKLET_OPS_KEY`), so it can be rotated
  or removed without touching a student-facing credential.
"""

from __future__ import annotations

import hmac
import traceback
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import NotFound
from app.modules.academic.models import StudentProfile
from app.modules.library.models import BookletJob, Document, Segment

router = APIRouter(prefix="/ops", tags=["ops"])


def _draft_text(result: dict):
    """The chapter as it was written, whichever key the worker managed to fill."""
    for key in ("chapter", "chapters"):
        if result.get(key):
            return result[key]
    drafts = result.get("drafts") or {}
    if not isinstance(drafts, dict) or not drafts:
        return None
    # the lowest chapter number with a draft: a job writes one chapter at a time
    for chapter_n in sorted(drafts, key=lambda k: (len(str(k)), str(k))):
        draft = drafts[chapter_n]
        if isinstance(draft, dict) and (draft.get("sections") or draft.get("intro")):
            return draft
    return None


def require_service_key(x_service_key: str = Header(default="")) -> None:
    """The one gate in front of the whole ops surface.

    Attached at router level rather than per route, and that is the point: a
    route's own parameters are validated after the dependencies that guard it, so
    a request that forgot `user_id` used to be answered with a 422 that named the
    missing field - request validation running ahead of any credential check, on a
    route that grants a book. Every route here is behind this dependency, so no
    request reaches a signature or a body model until the key has been compared.

    A missing or wrong key answers 401. The per-route checks below still exist as
    a second layer, and they keep answering 404 for an authorised caller asking
    about a job that does not exist, which is a fact about the row, not the key.
    """
    if not _authorised(x_service_key):
        raise HTTPException(
            status_code=401,
            detail="unauthorized",
            headers={"WWW-Authenticate": "ServiceKey"},
        )


def _authorised(key: str) -> bool:
    expected = (get_settings().booklet_ops_key or "").strip()
    if not expected or not key:
        return False
    return hmac.compare_digest(key.strip(), expected)


@router.get("/booklet/{job_id}")
def booklet_job_detail(
    job_id: uuid.UUID,
    x_service_key: str = Header(default=""),
    db: Session = Depends(get_db),
) -> dict:
    """Everything the row knows about one booklet job, including why it failed."""
    if not _authorised(x_service_key):
        raise NotFound("no such job")
    job = db.scalar(select(BookletJob).where(BookletJob.id == job_id))
    if job is None:
        raise NotFound("no such job")
    result = job.result or {}
    return {
        "id": str(job.id),
        "document_id": str(job.document_id),
        "chapter": job.chapter_n,
        "status": job.status,
        "stage": job.stage,
        "progress_pct": job.progress_pct,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "claimed_at": job.claimed_at,
        "updated_at": job.updated_at,
        "pages": job.pages,
        "error": job.error,
        "error_detail": result.get("error_detail"),
        "calls": result.get("calls") or [],
        "models": result.get("models"),
        "verification": result.get("verification"),
        # the text itself, not a summary of it. A failed job's writing is the one
        # thing an operator most needs to read, and a list of chapter numbers is
        # not that. A chapter that never passed the verifier has no `chapters`
        # entry at all — its writing lives in the per-section drafts — so the
        # drafts are the fallback, and without them a dropped chapter reads as an
        # empty job.
        "draft_text": _draft_text(result),
        "drafts": result.get("drafts") or {},
    }

@router.post("/booklet/{job_id}/cancel")
def cancel_booklet(job_id: uuid.UUID) -> dict:
    """Stop a running booklet job at its next checkpoint.

    A job that cannot be cancelled is not acceptable on a metered pool: a
    whole-book run started by mistake had no way to be stopped from outside, and
    the only lever left was deleting the source document. The worker reads this
    flag between chapters and unwinds.
    """
    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        session.execute(
            sql_text(
                "UPDATE booklet_jobs SET status = 'failed', stage = 'failed', "
                "error = :msg, updated_at = now() WHERE id = :id "
                "AND status IN ('queued','running')"
            ),
            {"msg": "اتلغت بطلب من المشغّل.", "id": job_id},
        )
        session.commit()
    finally:
        session.close()
    return {"cancelled": True, "job_id": str(job_id)}


@router.get("/segments/{document_id}/pages/{page_number}")
def page_segments_diagnostic(
    document_id: uuid.UUID,
    page_number: int,
    x_service_key: str = Header(default=""),
    db: Session = Depends(get_db),
):
    """Why the student segments route 500s on one page, with the live data in place.

    The student route is a bare 500 when serialisation throws, and the row that
    caused it cannot be read from a log anybody here can reach. This returns the
    exception and the offending segment's own fields instead, behind the same key
    as the rest of the ops surface, so a real book's real page can be diagnosed
    without handing anybody a database password.
    """
    if not _authorised(x_service_key):
        raise NotFound("no such route")

    document = db.get(Document, document_id)
    if document is None:
        raise NotFound("no such document")

    rows = list(
        db.scalars(
            select(Segment)
            .where(
                Segment.blob_id == document.blob_id,
                Segment.page_number == page_number,
            )
            .order_by(Segment.order_index)
        )
    )
    from app.modules.library.schemas import SegmentOut

    out = []
    for row in rows:
        try:
            # The student route builds SegmentOut.from_row and lets FastAPI
            # validate it. Reading the columns directly proved the rows are
            # clean, so the conversion is what has to be exercised here.
            converted = SegmentOut.from_row(row)
            payload = converted.model_dump(mode="json")
            out.append({"ok": True, "segment": payload})
        except Exception as exc:  # noqa: BLE001 - the point is to report it
            out.append(
                {
                    "ok": False,
                    "segment_id": str(getattr(row, "id", "")),
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc()[-4000:],
                }
            )
    return {
        "document_id": str(document_id),
        "page_number": page_number,
        "segments": len(rows),
        "problems": [item for item in out if not item["ok"]],
        "items": out[:200],
    }


@router.post("/books/{document_id}/fill")
def fill_book(
    document_id: uuid.UUID,
    x_service_key: str = Header(default=""),
    max_chapters: int | None = Query(None, ge=1),
) -> dict:
    """Write this book's chapters into the store, once, for every student.

    An operator action, not a student request: it is minutes of model work per
    chapter and it writes rows every reader of the book is served from.
    `standard` only, because the other tiers are written the first time somebody
    asks for one.

    It returns the fill row rather than the fill's result. A chapter is minutes
    and a book is hours, and a handler that outlives the caller's connection is
    not a design; the run is polled at `GET /v1/ops/books/fills/{job_id}`.
    """
    if not _authorised(x_service_key):
        raise NotFound("no such book")
    from app.jobs.booklet_fill_run import start_fill

    job = start_fill(document_id, max_chapters=max_chapters)
    if job.get("error"):
        raise NotFound("no such book")
    return job


@router.post("/books/{document_id}/grant")
def grant_book(
    document_id: uuid.UUID,
    user_id: uuid.UUID = Query(...),
    x_service_key: str = Header(default=""),
    db: Session = Depends(get_db),
) -> dict:
    """Give one account the book another account already has.

    **The entitlement is the `documents` row.** Row-level security decides what a
    student reads, so a brand-new account sees an empty library and every chapter
    is a 404 until it uploads a book of its own - there is no separate entitlement
    table and no sharing model. This copies the row for a test account so an
    end-to-end run does not have to re-upload and re-ingest a book that is already
    in the store: the blob is content-addressed, so the copy is one row and no
    bytes, and the stored chapters are keyed by blob and served to whoever holds a
    document that points at it.
    """
    if not _authorised(x_service_key):
        raise NotFound("no such book")
    source = db.get(Document, document_id)
    if source is None:
        raise NotFound("no such book")
    profile_id = db.scalar(
        select(StudentProfile.id).where(StudentProfile.user_id == user_id)
    )
    if profile_id is None:
        raise NotFound("no such account")
    existing = db.scalar(
        select(Document).where(
            Document.student_profile_id == profile_id,
            Document.blob_id == source.blob_id,
        )
    )
    if existing is not None:
        return {"document_id": str(existing.id), "created": False}
    row = Document(
        student_profile_id=profile_id,
        blob_id=source.blob_id,
        title=source.title,
        kind=source.kind,
        status=source.status,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"document_id": str(row.id), "created": True, "blob_id": str(source.blob_id)}


@router.get("/books/fills/{job_id}")
def fill_status(job_id: uuid.UUID, x_service_key: str = Header(default="")) -> dict:
    """What the fill did, and whether the process doing it is still alive."""
    if not _authorised(x_service_key):
        raise NotFound("no such fill")
    from app.jobs.booklet_fill_run import job_status

    job = job_status(job_id)
    if job.get("error"):
        raise NotFound("no such fill")
    return job
