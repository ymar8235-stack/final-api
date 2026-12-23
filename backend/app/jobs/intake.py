"""File intake: store bytes, deduplicate, enqueue extraction.

Why this lives in app/jobs/ and not in the library router
--------------------------------------------------------
Intake needs to see blobs the caller does not own, because deduplication means
asking "has anyone already uploaded this exact file?". Under RLS, a student can
only see blobs they have a document for, so that question cannot be answered
from the student's session.

So intake runs on the privileged session, in this folder, which is the one place
that is allowed. What it does is system work with no student data in it: it
writes bytes to content-addressed storage and upserts a row keyed by a hash. It
never returns another student's document, title or library entry, only whether
the bytes already existed.

The student's own library row is still created through the student session in
the router, so the row that says "this student has this book" is still governed
by RLS.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import _session_factory
from app.modules.library import storage
from app.modules.library.models import ContentJob, DocumentBlob


@dataclass(frozen=True)
class IntakeResult:
    blob_id: uuid.UUID
    deduplicated: bool
    already_extracted: bool
    job_id: uuid.UUID | None
    page_count: int | None


def intake_blob(*, data: bytes, sha256: str, mime_type: str, filename: str) -> IntakeResult:
    """Store the bytes if new, and make sure an ingest job is queued."""
    session: Session = _session_factory()()
    try:
        blob = session.scalar(select(DocumentBlob).where(DocumentBlob.sha256 == sha256))
        deduplicated = blob is not None

        if blob is None:
            key = storage.save_bytes(data, sha256, storage.suffix_for(mime_type, filename))
            blob = DocumentBlob(
                sha256=sha256,
                byte_size=len(data),
                mime_type=mime_type,
                storage_backend="local",
                storage_key=key,
                language="ar",
                extraction_state="pending",
            )
            session.add(blob)
            session.commit()
            session.refresh(blob)
        elif not storage.exists(blob.storage_key):
            # The row survived but the bytes did not. That is the normal case on
            # an ephemeral disk: every restart wipes the files while the database
            # keeps pointing at them, so a dedupe hit on the same book would hand
            # back a job whose file is gone and the worker would fail with
            # "stored file is missing" for ever. Re-write the bytes we were just
            # given and let the job run again.
            storage.save_bytes(data, sha256, storage.suffix_for(mime_type, filename))
            blob.extraction_state = "pending"
            session.commit()

        already_extracted = blob.extraction_state == "extracted"

        job_id = None
        if not already_extracted:
            job = session.scalar(
                select(ContentJob).where(ContentJob.blob_id == blob.id, ContentJob.stage == "ingest")
            )
            if job is None:
                job = ContentJob(blob_id=blob.id, stage="ingest", status="queued")
                session.add(job)
                session.commit()
                session.refresh(job)
            # A failed job from an earlier attempt is retried by re-queueing it.
            elif job.status == "failed" and job.attempts < job.max_attempts:
                session.execute(
                    text("UPDATE content_jobs SET status='queued', error=NULL WHERE id = :id"),
                    {"id": job.id},
                )
                session.commit()
            job_id = job.id

        return IntakeResult(
            blob_id=blob.id,
            deduplicated=deduplicated,
            already_extracted=already_extracted,
            job_id=job_id,
            page_count=blob.page_count,
        )
    finally:
        session.close()
