"""Library: upload, job polling, document reads, page reads.

The upload route is the one place two sessions are used in a single request, and
the split is deliberate:

- file intake (store bytes, deduplicate, enqueue) is system work with no student
  data in it, and it needs to see blobs the caller does not own, so it runs on
  the privileged session inside app/jobs/intake.py;
- the library row, which says this student has this book, is student data and is
  created through the student session, under RLS.

Everything else here is a read through app.access.door on the student session.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import door
from app.api.deps import student_db
from app.core.config import get_settings
from app.core.errors import Conflict, ValidationFailed
from app.jobs.intake import intake_blob
from app.modules.library import quality, storage
from app.modules.library.models import ContentJob, Document, DocumentBlob
from app.modules.library.schemas import (
    DocumentOut,
    JobOut,
    PageOut,
    QualityOut,
    SegmentOut,
    UploadResultOut,
)

router = APIRouter(prefix="/library", tags=["library"])
settings = get_settings()

ALLOWED_KINDS = {"textbook", "lecture_notes", "slides", "past_exam", "handout", "other"}


def _quality_out(blob: DocumentBlob | None) -> QualityOut | None:
    if blob is None or not blob.quality:
        return None
    return QualityOut(
        level=blob.quality_level or "ok",
        mean_confidence=float(blob.mean_confidence) if blob.mean_confidence is not None else None,
        numbers_dropped=blob.numbers_dropped,
        uncertain_numbers=blob.uncertain_numbers,
        pages_without_page_label=blob.pages_without_page_label,
        warnings=quality.warnings_for(blob.quality),
        engine=quality.engine_label(blob.extraction),
        source_format=blob.source_format,
    )


def _document_out(db: Session, document: Document) -> DocumentOut:
    blob = db.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
    job = db.scalar(
        select(ContentJob)
        .where(ContentJob.blob_id == document.blob_id, ContentJob.stage == "ingest")
        .order_by(ContentJob.created_at.desc())
    )
    return DocumentOut(
        id=document.id,
        blob_id=document.blob_id,
        subject_id=document.subject_id,
        title=document.title,
        author=document.author,
        kind=document.kind,
        language=document.language,
        status=document.status,
        page_count=blob.page_count if blob else None,
        quality=_quality_out(blob),
        job=JobOut.model_validate(job) if job else None,
        created_at=document.created_at,
    )


@router.get("/documents", response_model=list[DocumentOut])
def list_documents(db: Session = Depends(student_db)):
    return [_document_out(db, d) for d in door.list_documents(db)]


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: uuid.UUID, db: Session = Depends(student_db)):
    return _document_out(db, door.get_document(db, document_id))


@router.get("/documents/{document_id}/pages/{page_number}", response_model=PageOut)
def get_page(document_id: uuid.UUID, page_number: int, db: Session = Depends(student_db)):
    """Page text for the reader. This is where a citation lands."""
    return PageOut.model_validate(door.get_page(db, document_id, page_number))


@router.get(
    "/documents/{document_id}/pages/{page_number}/segments",
    response_model=list[SegmentOut],
)
def get_page_segments(document_id: uuid.UUID, page_number: int, db: Session = Depends(student_db)):
    """Segments on a page, with crop rectangles.

    A client renders these directly: text, and for anything numeric a crop at
    `crop_bbox` so the student reads the number off the page rather than
    trusting ours.
    """
    return [SegmentOut.from_row(s) for s in door.list_page_segments(db, document_id, page_number)]


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: uuid.UUID, db: Session = Depends(student_db)):
    """Poll an ingest job.

    Safe to expose because of the policy added in migration 0005: a student can
    only see the job behind a document they own.
    """
    job = db.scalar(select(ContentJob).where(ContentJob.id == job_id))
    if job is None:
        from app.core.errors import NotFound

        raise NotFound("job not found")
    return JobOut.model_validate(job)


@router.post(
    "/documents",
    response_model=UploadResultOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    kind: str = Form(default="textbook"),
    subject_id: uuid.UUID | None = Form(default=None),
    db: Session = Depends(student_db),
):
    """Accept a file, store it content-addressed, and queue extraction.

    Returns 202 with a job id: ingestion is 13-25 seconds per page on one CPU,
    so it cannot happen inside the request. If the exact bytes are already in
    the system and already extracted, this returns immediately with status
    ready, which is the dedupe payoff.
    """
    profile = door.require_profile(db)

    if kind not in ALLOWED_KINDS:
        raise ValidationFailed(f"kind must be one of {sorted(ALLOWED_KINDS)}")

    data = await file.read()
    if not data:
        raise ValidationFailed("the uploaded file is empty")
    if len(data) > settings.max_upload_bytes:
        raise ValidationFailed(f"file is larger than {settings.max_upload_bytes // (1024 * 1024)}MB")

    sha256 = storage.sha256_of(data)
    filename = file.filename or "upload"
    mime_type = file.content_type or "application/octet-stream"

    intake = intake_blob(data=data, sha256=sha256, mime_type=mime_type, filename=filename)

    existing = db.scalar(
        select(Document).where(
            Document.student_profile_id == profile.id,
            Document.blob_id == intake.blob_id,
        )
    )
    if existing is not None:
        raise Conflict("this file is already in your library")

    document = Document(
        student_profile_id=profile.id,
        blob_id=intake.blob_id,
        subject_id=subject_id,
        title=(title or filename)[:300],
        kind=kind,
        language="ar",
        status="ready" if intake.already_extracted else "processing",
    )
    db.add(document)
    db.commit()
    db.refresh(document)

    return UploadResultOut(
        document_id=document.id,
        job_id=intake.job_id,
        status=document.status,
        deduplicated=intake.deduplicated,
        page_count=intake.page_count,
        message=(
            "هذا الملف موجود بالفعل في النظام، وتم ربطه بمكتبتك دون إعادة معالجته."
            if intake.already_extracted
            else "الملف قيد المعالجة. تابع حالة المهمة للاطلاع على التقدم."
        ),
    )
