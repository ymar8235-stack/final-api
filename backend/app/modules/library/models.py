"""library: uploaded files, their structure, and the citation units.

Two ideas carry this module.

1. Content-addressed blobs. A textbook PDF uploaded by 1,000 students in the
   same faculty is stored once, extracted once, embedded once. Storage is the
   free tier that runs out first, and this is what keeps it from running out.

2. page_number is NOT NULL on every segment and every chunk. There is no way
   to insert content into the knowledge base without a resolvable page, which
   is what makes "every answer cites its page" a property of the schema rather
   than a promise in a prompt.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    ARRAY,
    Computed,
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class DocumentBlob(Base):
    """One physical file, deduplicated by sha256."""

    __tablename__ = "document_blobs"
    __table_args__ = (
        CheckConstraint(
            "extraction_state IN ('pending','extracting','extracted','failed','skipped')",
            name="ck_document_blobs_state",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(20), nullable=False, server_default="local")
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str] = mapped_column(String(5), nullable=False, server_default="ar")
    extraction_state: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    extraction_error: Mapped[str | None] = mapped_column(Text)
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # The ingest quality block, verbatim, plus the counters worth querying.
    # On the blob because extraction happens once per blob: every student who
    # uploaded this file shares the same result.
    quality: Mapped[dict | None] = mapped_column(JSONB)
    quality_level: Mapped[str | None] = mapped_column(String(10))
    numbers_dropped: Mapped[int | None] = mapped_column(Integer)
    uncertain_numbers: Mapped[int | None] = mapped_column(Integer)
    mean_confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    pages_without_page_label: Mapped[int | None] = mapped_column(Integer)
    contract_version: Mapped[str | None] = mapped_column(String(20))
    source_format: Mapped[str | None] = mapped_column(String(20))
    pagination: Mapped[str | None] = mapped_column(String(40))
    extraction: Mapped[dict | None] = mapped_column(JSONB)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Document(Base):
    """A student's library entry pointing at a blob."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("student_profile_id", "blob_id", name="uq_documents_owner_blob"),
        CheckConstraint(
            "kind IN ('textbook','lecture_notes','slides','past_exam','handout','curriculum','other')",
            name="ck_documents_kind",
        ),
        CheckConstraint("status IN ('uploaded','processing','ready','failed')", name="ck_documents_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("student_profiles.id", ondelete="CASCADE"), nullable=False
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="RESTRICT"), nullable=False
    )
    subject_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("subjects.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    author: Mapped[str | None] = mapped_column(String(200))
    edition: Mapped[str | None] = mapped_column(String(50))
    kind: Mapped[str] = mapped_column(String(30), nullable=False, server_default="textbook")
    language: Mapped[str] = mapped_column(String(5), nullable=False, server_default="ar")
    is_primary: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="uploaded")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    blob: Mapped[DocumentBlob] = relationship()


class ContentNode(Base):
    """Chapter / topic tree extracted from a blob.

    One self-referencing table instead of separate chapters and topics tables:
    a deeper tree is a new `kind` value, not a new table and a migration.
    """

    __tablename__ = "content_nodes"
    __table_args__ = (CheckConstraint("kind IN ('chapter','topic','section')", name="ck_content_nodes_kind"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("content_nodes.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(SmallInteger)
    source: Mapped[str] = mapped_column(String(20), nullable=False, server_default="heuristic")


class DocumentPage(Base):
    """One page of a blob, with its extracted text."""

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("blob_id", "page_number", name="uq_document_pages_number"),
        CheckConstraint("page_number >= 1", name="ck_document_pages_number_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # The number printed on the page, when it could be read. Nullable on
    # purpose: it is a convenience, never the identity of the page.
    page_label: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(String(10))
    # Page geometry in PDF points, which is the coordinate space every crop
    # rectangle in this system uses. These columns already existed from the
    # ingest-contract migration; this model just names them so the API can serve
    # them. Nullable: a page without geometry is still a page.
    width_pt: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    height_pt: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    raw_text: Mapped[str | None] = mapped_column(Text)
    char_count: Mapped[int | None] = mapped_column(Integer)
    is_scanned: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    ocr_engine: Mapped[str | None] = mapped_column(String(40))
    ocr_confidence: Mapped[float | None] = mapped_column(SmallInteger)
    width_pt: Mapped[float | None] = mapped_column(Numeric(8, 2))
    height_pt: Mapped[float | None] = mapped_column(Numeric(8, 2))
    mean_confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    gaps: Mapped[list | None] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))


class Segment(Base):
    """The citation unit. Every answer points at one of these."""

    __tablename__ = "segments"
    __table_args__ = (
        UniqueConstraint("blob_id", "page_number", "order_index", name="uq_segments_position"),
        CheckConstraint("page_number >= 1", name="ck_segments_page_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_pages.id", ondelete="CASCADE"), nullable=False
    )
    # Denormalised from page_id on purpose: citations must survive a page
    # rebuild, and every read of a citation needs this without a join.
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("content_nodes.id", ondelete="SET NULL")
    )
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_normalized: Mapped[str] = mapped_column(Text, nullable=False)
    # The durable anchor: `id` is not stable across a re-ingest and `order_index`
    # only is when segmentation repeats, but the book, the page and the words are
    # what a citation actually points at. Generated by the database so no code
    # path can forget it, and so it cannot lag the text it describes.
    # A trigger fills this, the same way it fills text_normalized.
    content_hash: Mapped[str | None] = mapped_column(Text)
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    token_count: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="paragraph")
    # Printed page number, distinct from page_number. Null when unreadable.
    page_label: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    bbox: Mapped[list[float] | None] = mapped_column(ARRAY(Float))
    # The rectangle a client cuts a crop from, for content we will not state
    # ourselves. PDF points, origin top-left, page coordinates. Never pixels.
    crop_bbox: Mapped[list[float] | None] = mapped_column(ARRAY(Float))
    # The extractor's own paragraph grouping. Null means it had none, which is
    # not the same as "all in one block" and must not become an empty string.
    block_id: Mapped[str | None] = mapped_column(String(64))
    reading_order: Mapped[int | None] = mapped_column(Integer)
    heading_level: Mapped[int | None] = mapped_column(SmallInteger)
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=sa_text("'{}'::text[]")
    )
    table_data: Mapped[dict | None] = mapped_column(JSONB)
    source_meta: Mapped[dict | None] = mapped_column(JSONB)
    # The contract's own segment id, e.g. "<blob>:p0007:s003".
    external_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Generated by Postgres in migration 0003; modelled so it is not seen as drift.
    tsv: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', text_normalized)", persisted=True)
    )


class Chunk(Base):
    """A retrieval unit, built from one or more segments.

    page_number stays here too. A chunk that spans a page break keeps the page
    it starts on, and its segments keep the exact pages of the quoted text.
    """

    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("blob_id", "page_number", "order_index", name="uq_chunks_position"),
        CheckConstraint("page_number >= 1", name="ck_chunks_page_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("segments.id", ondelete="CASCADE"), nullable=False
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_normalized: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    tsv: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', text_normalized)", persisted=True)
    )


class ContentJob(Base):
    """Pipeline work queue. Idempotent per (blob, stage)."""

    __tablename__ = "content_jobs"
    __table_args__ = (
        UniqueConstraint("blob_id", "stage", name="uq_content_jobs_blob_stage"),
        CheckConstraint(
            "stage IN ('download','extract_text','ocr','detect_structure','segment',"
            "'embed','index','ingest')",
            name="ck_content_jobs_stage",
        ),
        CheckConstraint(
            "status IN ('queued','running','done','failed','skipped')",
            name="ck_content_jobs_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="3")
    error: Mapped[str | None] = mapped_column(Text)
    progress_pct: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    result: Mapped[dict | None] = mapped_column(JSONB)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BlobBytes(Base):
    """The uploaded file's bytes, keyed by sha256.

    This is the production store. A free host wipes its disk on every deploy and
    every wake from idle, so bytes on disk are a cache, not a record: only the
    database survives. `storage.materialize` writes them back to a local cache
    file because the ingest package takes paths.
    """

    __tablename__ = "blob_bytes"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BookletChapter(Base):
    """One chapter of one book, written once and served to every reader.

    The identity is `(blob_id, chapter_n, quality_tier, prompt_version)` and there
    is nothing about a person in it. That is the whole product: a booklet made
    once per book, and a second student of that book costs no model calls.

    What it holds is the chapter, not a PDF. A PDF carries a name on the cover and
    a footer on every page, so a stored PDF would be one student's booklet served
    to another; the render happens at assembly, from this row.

    `admission` is the verdict the chapter was kept on - reasons included - so a
    stored chapter can still say why it was kept long after the run that wrote it.
    A chapter that fails admission is never written here at all.
    """

    __tablename__ = "booklet_chapters"
    __table_args__ = (
        CheckConstraint("chapter_n >= 1", name="ck_booklet_chapters_chapter"),
        CheckConstraint(
            "quality_tier IN ('standard','brief','deep','exam')",
            name="ck_booklet_chapters_tier",
        ),
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_booklet_chapters_status"
        ),
        CheckConstraint(
            "code IS NULL OR code IN ('no_text','blocked','quota','model','render')",
            name="ck_booklet_chapters_code",
        ),
        CheckConstraint("llm_calls >= 0", name="ck_booklet_chapters_calls"),
        CheckConstraint("neurons >= 0", name="ck_booklet_chapters_neurons"),
        UniqueConstraint(
            "blob_id", "chapter_n", "quality_tier", "prompt_version",
            name="uq_booklet_chapters_key",
        ),
        Index("ix_booklet_chapters_blob", "blob_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    chapter_n: Mapped[int] = mapped_column(Integer, nullable=False)
    # Part of the key: a closed set of four, because free text is a cache that
    # never hits.
    quality_tier: Mapped[str] = mapped_column(String(16), nullable=False)
    # A digest of the prompt bodies: editing a prompt makes the old chapters
    # unreachable instead of serving them as current.
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    stage: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    chapter: Mapped[dict | None] = mapped_column(JSONB)
    admission: Mapped[dict | None] = mapped_column(JSONB)
    render: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    code: Mapped[str | None] = mapped_column(String(20))
    llm_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    neurons: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class BookletJob(Base):
    """One generated مذكرة for one document.

    A booklet is minutes of work for a big book and it holds the whole document
    while it renders, so it runs in a worker and the API only ever reads this
    row. Keyed by document rather than by blob because the cover carries the
    student's name: the same book for two students is two booklets.

    Idempotency is `(document_id, chapter_n)`: asking for the same chapter twice
    returns this row, a failed one is retried in place, and `regenerate` puts a
    finished one back in the queue. `chapter_n` NULL is the whole-book job.

    Two partial unique indexes rather than one composite, because Postgres treats
    NULLs as distinct and a plain `UNIQUE (document_id, chapter_n)` would happily
    create two whole-book rows for the same document.
    """

    __tablename__ = "booklet_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_booklet_jobs_status"
        ),
        CheckConstraint(
            "progress_pct >= 0 AND progress_pct <= 100", name="ck_booklet_jobs_progress"
        ),
        CheckConstraint(
            "chapter_n IS NULL OR chapter_n >= 1", name="ck_booklet_jobs_chapter"
        ),
        CheckConstraint(
            "code IS NULL OR code IN ('no_text','blocked','quota','model')",
            name="ck_booklet_jobs_code",
        ),
        CheckConstraint(
            "chapters_planned IS NULL OR chapters_planned >= 1",
            name="ck_booklet_jobs_planned",
        ),
        CheckConstraint(
            "page_budget IS NULL OR page_budget > 0", name="ck_booklet_jobs_page_budget"
        ),
        Index(
            "uq_booklet_jobs_document_chapter",
            "document_id",
            "chapter_n",
            unique=True,
            postgresql_where=text("chapter_n IS NOT NULL"),
        ),
        Index(
            "uq_booklet_jobs_document_whole",
            "document_id",
            unique=True,
            postgresql_where=text("chapter_n IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    # NULL means the whole book; 3 means chapter three on its own.
    chapter_n: Mapped[int | None] = mapped_column(Integer, nullable=True)
    student_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("student_profiles.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    # Human-readable step, finer than status: queued, reading, building,
    # rendering, storing, done. The client shows this while progress_pct moves.
    stage: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    progress_pct: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="2")
    error: Mapped[str | None] = mapped_column(Text)
    # Why it failed, in a closed set the app can act on: no readable text there,
    # the provider refused, today's quota is spent, or the model answered
    # something unusable. Free text lives in `error`; a code cannot be parsed out
    # of it without breaking the first time somebody rewords a message.
    code: Mapped[str | None] = mapped_column(String(20))
    # How many chapters the booklet will have, and how many pages each may use.
    # The budget is stored once, at the booklet level, because that is where it is
    # decided: booklet pages divided by planned chapters.
    chapters_planned: Mapped[int | None] = mapped_column(Integer)
    page_budget: Mapped[int | None] = mapped_column(Integer)
    result: Mapped[dict | None] = mapped_column(JSONB)
    # Caller-supplied options kept verbatim: the English chapter titles when the
    # caller knows them, so a retry renders the same booklet.
    params: Mapped[dict | None] = mapped_column(JSONB)
    pdf_sha256: Mapped[str | None] = mapped_column(String(64))
    pdf_storage_key: Mapped[str | None] = mapped_column(Text)
    pdf_byte_size: Mapped[int | None] = mapped_column(BigInteger)
    pages: Mapped[int | None] = mapped_column(Integer)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class BookletFillJob(Base):
    """One fill of one book's store: the ops action, as a row instead of a request.

    A chapter is minutes of model work and a book is hours of it, so the fill
    cannot live inside the request that starts it. The route inserts this row and
    returns it, a thread claims the row, and an operator polls the same row. The
    alternative - a synchronous handler that outlives the client connection - only
    works by accident of the framework and dies at the first proxy timeout.

    `written` and `refused` are the run's own record, kept on the row because
    "what did it do" has to outlive the process that did it, and because a refused
    chapter's cost is part of the book's real cost.

    `heartbeat_at` is the stall signal. A row that is `running` with a heartbeat
    older than a few minutes is a dead process, not a slow chapter, and saying so
    is cheaper than a watchdog guessing.
    """

    __tablename__ = "booklet_fill_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_booklet_fill_jobs_status"
        ),
        CheckConstraint(
            "max_chapters IS NULL OR max_chapters >= 1", name="ck_booklet_fill_jobs_max"
        ),
        Index("ix_booklet_fill_jobs_document", "document_id"),
        # One live fill per book: a second request joins the run already going
        # instead of paying for the same chapters twice.
        Index(
            "uq_booklet_fill_jobs_live",
            "document_id",
            unique=True,
            postgresql_where=sa_text("status IN ('queued','running')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_blobs.id", ondelete="CASCADE"), nullable=False
    )
    tier: Mapped[str] = mapped_column(String(20), nullable=False, server_default="standard")
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    max_chapters: Mapped[int | None] = mapped_column(Integer)
    written: Mapped[list | None] = mapped_column(JSONB, server_default=sa_text("'[]'::jsonb"))
    refused: Mapped[list | None] = mapped_column(JSONB, server_default=sa_text("'[]'::jsonb"))
    # Why the loop stopped early, in the loop's own words. NULL means it ran out
    # of chapters instead of out of luck.
    stopped: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
