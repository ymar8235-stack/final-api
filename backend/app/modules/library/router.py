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

from fastapi import APIRouter, Depends, File, Form, Header, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import door
from app.api.deps import current_claims, student_db
from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, NotFound, Unavailable, ValidationFailed
from app.jobs.intake import intake_blob
from app.modules.library import booklet_books, booklet_service, quality, render, storage
from final_engine import booklet_spec
from app.modules.library.models import BookletJob, ContentJob, Document, DocumentBlob
from app.modules.library.schemas import (
    BookletJobOut,
    BookletRequest,
    DocumentOut,
    JobOut,
    PageOut,
    QualityOut,
    SegmentOut,
    UploadResultOut,
    BookletChapterOut,
)

router = APIRouter(prefix="/library", tags=["library"])
settings = get_settings()

ALLOWED_KINDS = {"textbook", "lecture_notes", "slides", "past_exam", "handout", "other"}


def _file_type(mime_type: str | None) -> str | None:
    """The badge the library row shows, decided where the mime type is known.

    A student's file name is not stored - the blob is content-addressed - so the
    app cannot read an extension off it. The server knows the type, so it says it.
    """
    if not mime_type:
        return None
    lowered = mime_type.lower()
    for needle, label in (
        ("pdf", "PDF"),
        ("presentation", "PPT"),
        ("powerpoint", "PPT"),
        ("wordprocessing", "DOC"),
        ("msword", "DOC"),
        ("spreadsheet", "XLS"),
        ("excel", "XLS"),
        ("image/", "IMG"),
        ("text/", "TXT"),
    ):
        if needle in lowered:
            return label
    return "FILE"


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


_UNSET = object()


def _document_out(
    db: Session,
    document: Document,
    blob: DocumentBlob | None | object = _UNSET,
    job: ContentJob | None | object = _UNSET,
    progress: "booklet_service.BookletProgress | None" = None,
) -> DocumentOut:
    """One library row. The list passes the batch results in, so nothing here
    has to query per book."""
    if blob is _UNSET:
        blob = db.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
    if job is _UNSET:
        job = db.scalar(
            select(ContentJob)
            .where(ContentJob.blob_id == document.blob_id, ContentJob.stage == "ingest")
            .order_by(ContentJob.created_at.desc())
        )
    progress = progress or booklet_service.shelf_progress(db, [document.id])[document.id]
    return DocumentOut(
        chapters_ready=progress.chapters_ready,
        has_booklet=progress.has_booklet,
        chapters_planned=progress.chapters_planned,
        page_budget=progress.page_budget,
        chapters=progress.chapters,
        id=document.id,
        blob_id=document.blob_id,
        subject_id=document.subject_id,
        title=document.title,
        author=document.author,
        kind=document.kind,
        language=document.language,
        status=document.status,
        page_count=blob.page_count if blob else None,
        size_bytes=blob.byte_size if blob else None,
        file_type=_file_type(blob.mime_type if blob else None),
        quality=_quality_out(blob),
        job=JobOut.model_validate(job) if job else None,
        created_at=document.created_at,
    )


@router.get("/documents", response_model=list[DocumentOut])
def list_documents(db: Session = Depends(student_db)):
    """The shelf, in a fixed number of queries.

    This used to be three statements per book: the blob, the ingest job and the
    booklet counts. On a phone that is the whole cost of opening the library, so
    the three reads are batched for the whole shelf instead.
    """
    documents = door.list_documents(db)
    if not documents:
        return []
    blob_ids = [d.blob_id for d in documents]
    blobs = {
        b.id: b
        for b in db.scalars(select(DocumentBlob).where(DocumentBlob.id.in_(blob_ids)))
    }
    jobs: dict[uuid.UUID, ContentJob] = {}
    for row in db.scalars(
        select(ContentJob)
        .where(ContentJob.blob_id.in_(blob_ids), ContentJob.stage == "ingest")
        .order_by(ContentJob.created_at)
    ):
        # ascending, so the newest job for a blob is the one left standing
        jobs[row.blob_id] = row
    progress = booklet_service.shelf_progress(db, [d.id for d in documents])
    return [
        _document_out(
            db,
            d,
            blob=blobs.get(d.blob_id),
            job=jobs.get(d.blob_id),
            progress=progress.get(d.id),
        )
        for d in documents
    ]


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: uuid.UUID, db: Session = Depends(student_db)):
    return _document_out(db, door.get_document(db, document_id))


@router.get("/documents/{document_id}/pages/{page_number}", response_model=PageOut)
def get_page(document_id: uuid.UUID, page_number: int, db: Session = Depends(student_db)):
    """Page text for the reader. This is where a citation lands."""
    return PageOut.model_validate(door.get_page(db, document_id, page_number))


@router.get(
    "/documents/{document_id}/pages/{page_number}/image",
    responses={200: {"content": {"image/jpeg": {}, "image/png": {}}}},
)
def get_page_image(
    document_id: uuid.UUID,
    page_number: int,
    dpi: int = render.DEFAULT_DPI,
    box: str | None = None,
    format: str = "jpeg",
    db: Session = Depends(student_db),
):
    """The page as a raster, or just one rectangle of it.

    This is what a citation is drawn on. A scanned page has no text to render, and
    for a number we will not state ourselves the product shows the crop instead of
    the number, so the client needs pixels from the page itself.

    Pass `box=x0,y0,x1,y1` in PDF points to get only the region a citation needs:
    it is smaller, sharper at the same dpi, and cheaper on a phone than a whole
    page. Both forms are private to the document's owner and cacheable.
    """
    document = door.get_document(db, document_id)
    blob = db.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
    if blob is None or blob.extraction_state != "extracted":
        raise NotFound("this document has not been extracted yet")

    rect: list[float] | None = None
    if box:
        try:
            rect = [float(part) for part in box.split(",")]
        except ValueError as exc:
            raise ValidationFailed("box must be four numbers: x0,y0,x1,y1") from exc

    try:
        path = storage.materialize(blob.storage_key)
        rendered = render.render_page(path, page_number, dpi=dpi, box=rect, image_format=format)
    except render.RenderError as exc:
        raise ValidationFailed(str(exc)) from exc
    except storage.StorageUnavailable as exc:
        raise NotFound(str(exc)) from exc

    # The bytes for a given page, dpi and rectangle never change, because the key
    # is the content hash. A phone that re-asks for the same citation should not
    # pay for it twice.
    etag = f'"{blob.storage_key}-p{page_number}-d{dpi}-{box or "full"}-{format}"'
    return Response(
        content=rendered.data,
        media_type=f"image/{format}",
        headers={
            "cache-control": "private, max-age=86400",
            "etag": etag,
            # The rectangle these pixels actually cover, in points, and whether it
            # had to be cut to fit the page. A client that asked for more than the
            # page holds can tell the difference between "this is the region" and
            # "this is part of it".
            "x-crop-box": ",".join(str(v) for v in rendered.clip),
            "x-crop-clipped": "true" if rendered.clipped else "false",
        },
    )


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


# ---------------------------------------------------------------------------
# Booklets (مذكرة): a generated study booklet for one document.
#
# The work is minutes on a big book and holds the whole document in memory, so
# the route never builds one. It queues a row in booklet_jobs and returns it;
# `python -m app.jobs.booklet_worker` claims the row, and the client polls this
# same shape until status is done and download_url appears.


def _booklet_out(job: BookletJob, *, reused: bool = False) -> BookletJobOut:
    ready = job.status == "done" and bool(job.pdf_storage_key)
    return BookletJobOut(
        id=job.id,
        document_id=job.document_id,
        status=job.status,
        stage=job.stage,
        progress_pct=job.progress_pct,
        pages=job.pages,
        byte_size=job.pdf_byte_size,
        error=job.error,
        attempts=job.attempts or 0,
        max_attempts=job.max_attempts or 0,
        claimed_at=job.claimed_at,
        chapter=job.chapter_n,
        chapter_ready=bool((job.result or {}).get("chapter")),
        download_url=booklet_service.download_path(job) if ready else None,
        reused=reused,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def _operator(key: str) -> bool:
    """Whether this request carries the booklet service key."""
    import hmac

    expected = (get_settings().booklet_ops_key or "").strip()
    if not expected or not key:
        return False
    return hmac.compare_digest(key.strip(), expected)


@router.post(
    "/documents/{document_id}/booklet",
    response_model=BookletJobOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_booklet(
    document_id: uuid.UUID,
    body: BookletRequest | None = None,
    db: Session = Depends(student_db),
    x_service_key: str = Header("", alias="x-service-key"),
):
    """Ask for this document's booklet, or get the one that already exists.

    Idempotent by document: a second call returns the same job with
    `reused: true` instead of building a second copy. A failed job is retried in
    place, and `regenerate: true` rebuilds a finished one.

    Refused with 409 while the book is still being ingested, because a booklet
    built from half a book has an index that is missing chapters and page
    numbers that point at pages nobody read.
    """
    document = door.get_document(db, document_id)
    asked = {} if body is None else body.model_dump(exclude_none=True, exclude_defaults=True)
    if not asked:
        # Nothing to act on. The app's button sends an empty body, and an empty
        # body is asking for the most expensive run in the system by accident:
        # the answer is a sentence that says what to send, not a forbidden the
        # client cannot act on.
        raise ValidationFailed("حدد الفصل اللي عايزه، مثال: {\"chapter\": 3}.")
    if body.chapter is None:
        # A whole book is an operator action, not something a student taps on a
        # phone: five chapters of a real textbook is tens of thousands of tokens.
        # `BookletRequest` no longer carries a `whole_book` flag - omitting the
        # chapter is the only way to ask - so the credential is what decides.
        if not _operator(x_service_key):
            raise Forbidden(
                "المذكرة الكاملة بتتعمل من عندنا مش من التطبيق. اطلب الفصل اللي عايزه."
            )
    try:
        job, fresh = booklet_service.request(
            db,
            document,
            regenerate=bool(body and body.regenerate),
            chapter=(body.chapter if body else None),
            chapters_en=(body.chapters_en if body else None),
            brief=(body.brief if body else None),
            writer=(body.writer if body else None),
            questions=(body.questions if body else None),
        )
    except (Conflict, Unavailable):
        raise
    except Exception as exc:  # noqa: BLE001 - a student must not read a traceback
        # Whatever went wrong, the student gets a sentence and the log keeps the
        # detail. A bare 500 is the failure mode this replaces.
        import traceback as _tb

        _tb.print_exc()
        raise Unavailable(
            "حصلت مشكلة وإحنا بنطلب المذكرة، فما اتعملتش. جرّب تاني، ولو كررت "
            "نفس المشكلة قول لنا."
        ) from exc
    return _booklet_out(job, reused=not fresh)


@router.get("/documents/{document_id}/booklet", response_model=BookletJobOut)
def get_booklet(
    document_id: uuid.UUID,
    chapter: int | None = Query(None, ge=1),
    db: Session = Depends(student_db),
):
    """Poll one booklet job: a chapter's, or the whole book's when chapter is omitted."""
    door.get_document(db, document_id)
    job = booklet_service.get(db, document_id, chapter)
    if job is None:
        raise NotFound("no booklet has been asked for on this document")
    return _booklet_out(job)


@router.get("/documents/{document_id}/booklet/chapter", response_model=BookletChapterOut)
def get_booklet_chapter(
    document_id: uuid.UUID,
    chapter: int | None = Query(None, ge=1),
    db: Session = Depends(student_db),
):
    """The structured chapter the app renders, not a picture of it.

    Every claim arrives with its page as a number beside the document id, so a
    tap can open the book where the claim came from. The PDF stays the export and
    print artifact; this is the reading surface.

    **The chapter comes from the job when the job is usable, and from the store
    otherwise.** A chapter written by the fill is readable as a PDF and has no
    finished job behind it, so keying this route to the job alone hid the quiz on
    exactly the chapters we have.
    """
    try:
        payload = booklet_service.chapter_for(db, document_id, chapter)
    except booklet_books.ChapterOnWrongPages as exc:
        raise Conflict(exc.sentence) from exc
    if payload is not None:
        return payload

    job = booklet_service.get(db, document_id, chapter)
    if job is None:
        raise NotFound("no booklet has been asked for on this document")
    if job.status in ("queued", "running"):
        raise Conflict("المذكرة لسه بتتعمل، جرّب تاني بعد شوية.")
    if job.status == "failed":
        raise NotFound(job.error or "the booklet could not be built for this document")
    raise NotFound("this job has no chapter content stored")


@router.get("/books/{blob_id}/chapters/{chapter_n}.pdf")
def download_stored_chapter(
    blob_id: uuid.UUID,
    chapter_n: int,
    tier: str = Query("standard"),
    db: Session = Depends(student_db),
    claims: dict = Depends(current_claims),
):
    """A chapter of a book, written once, served to whoever asks for it.

    The store holds the chapter and not the PDF, so this renders the reader's own
    cover in front of the shared pages: one page rendered per reader, and a 404
    that names the chapter and the tier rather than a 500 when it was never
    written. A student should never see a stack trace where a booklet should be.
    """
    if tier not in booklet_spec.QUALITY_TIERS:
        raise ValidationFailed(f"المستوى لازم يكون واحد من: {', '.join(booklet_spec.QUALITY_TIERS)}.")
    try:
        chapter = booklet_books.stored(db, blob_id, chapter_n, tier)
    except booklet_books.ChapterOnWrongPages as exc:
        # The row exists and is not this book's to serve. The sentence is the one
        # the fill job writes, so the route and the app never tell the student two
        # different stories about the same chapter.
        raise Conflict(exc.sentence) from exc
    except booklet_books.ChapterNotStored as exc:
        raise NotFound(
            f"الفصل {chapter_n} من المستوى «{tier}» لسه ما اتكتبش. جرّب تطلب مذكرة الفصل، "
            "وهيتكتب ويفضل محفوظ لكل الطلبة."
        ) from exc

    blob = db.get(DocumentBlob, blob_id)
    if blob is None:
        raise NotFound("الكتاب مش موجود.")
    document = db.scalars(
        select(Document).where(Document.blob_id == blob_id).limit(1)
    ).first()
    title_ar = (document.title if document else "") or "الكتاب"
    student = claims.get("name") or claims.get("email") or ""
    data = booklet_books.compose(
        chapter,
        blob_id=blob_id,
        student=student,
        title_ar=title_ar,
        source_pages=blob.page_count or 0,
        book_title=title_ar,
        tier=tier,
        chapter_n=chapter_n,
    )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "content-disposition": f'inline; filename="chapter-{chapter_n}.pdf"',
            "cache-control": "private, max-age=600",
        },
    )


@router.get("/documents/{document_id}/booklet/pdf")
def download_booklet(
    document_id: uuid.UUID,
    chapter: int | None = Query(None, ge=1),
    db: Session = Depends(student_db),
):
    """The booklet itself, as a PDF.

    Served from the same content-addressed store as the uploaded book, so a
    student who generated a booklet yesterday still has it today.
    """
    document = door.get_document(db, document_id)
    job = booklet_service.get(db, document_id, chapter)
    if job is None:
        raise NotFound("no booklet has been asked for on this document")
    if job.status in ("queued", "running"):
        raise Conflict("المذكرة لسه بتتعمل، جرّب تاني بعد شوية.")
    if job.status == "failed" or not job.pdf_storage_key:
        raise NotFound("the booklet could not be built for this document")
    try:
        path = storage.materialize(job.pdf_storage_key)
    except storage.StorageUnavailable as exc:
        raise NotFound(str(exc)) from exc

    name = f"مذكرة-{(document.title or 'الكتاب').strip()[:40]}.pdf"
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=name,
        headers={"cache-control": "private, max-age=3600"},
    )
