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
import uuid

from fastapi import APIRouter, Depends, Header
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import NotFound
from app.modules.library.models import BookletJob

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
