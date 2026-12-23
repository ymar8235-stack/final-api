from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class QualityOut(BaseModel):
    """What the pipeline knows it could not read.

    Not telemetry: a student must be able to see that numbers were dropped
    before they trust an answer built on that page.
    """

    level: str  # ok | degraded | failed
    mean_confidence: float | None = None
    numbers_dropped: int | None = None
    uncertain_numbers: int | None = None
    pages_without_page_label: int | None = None
    warnings: list[str] = []
    # Which engine read this file, in words a student can act on.
    engine: str | None = None
    source_format: str | None = None


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    progress_pct: int
    error: str | None = None


class DocumentOut(BaseModel):
    id: uuid.UUID
    blob_id: uuid.UUID
    subject_id: uuid.UUID | None
    title: str
    author: str | None
    kind: str
    language: str
    status: str
    page_count: int | None = None
    quality: QualityOut | None = None
    job: JobOut | None = None
    created_at: datetime


class UploadResultOut(BaseModel):
    document_id: uuid.UUID
    job_id: uuid.UUID | None
    status: str
    deduplicated: bool
    page_count: int | None = None
    message: str | None = None


class PageOut(BaseModel):
    """One page. The unit a citation resolves to.

    page_number is the physical page and is always present. page_label is the
    number printed on the page and may be null; citations use page_number.
    """

    model_config = ConfigDict(from_attributes=True)

    page_number: int
    page_label: str | None = None
    raw_text: str | None
    is_scanned: bool
    method: str | None = None
    ocr_engine: str | None
    mean_confidence: float | None = None
    gaps: list | None = None
    # The page's own size in PDF points. A client needs it to map a crop
    # rectangle, which is always in points, onto a screen.
    width_pt: float | None = None
    height_pt: float | None = None


class TableOut(BaseModel):
    """A table, or one row of one.

    `header` is the column headers, repeated on every row segment so a row reads
    correctly on its own. `parsed: false` means a table was detected but its
    cells could not be recovered, and the text must not be trusted as a grid.
    """

    table_id: str | None = None
    row: int | None = None
    header: list[str] | None = None
    rows: int | None = None
    cols: int | None = None
    cells: list[list[str]] | list[str] | None = None
    parsed: bool | None = None


class SegmentOut(BaseModel):
    """A citation target, as the client renders it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    page_number: int
    page_label: str | None = None
    kind: str
    text: str
    confidence: float | None = None
    flags: list[str] = []
    chapter: str | None = None
    bbox: list[float] | None = None
    # PDF points, origin top-left, page coordinates. The client cuts a crop from
    # this when we will not state a number ourselves.
    crop_bbox: list[float] | None = None
    # Null when the extractor gave no block structure. A client groups evidence
    # on this, so null must not be normalised to an empty string.
    block_id: str | None = None
    table: TableOut | None = None

    @classmethod
    def from_row(cls, row) -> SegmentOut:
        return cls(
            id=row.id,
            page_number=row.page_number,
            page_label=row.page_label,
            kind=row.kind,
            text=row.text,
            confidence=float(row.confidence) if row.confidence is not None else None,
            flags=list(row.flags or []),
            bbox=list(row.bbox) if row.bbox else None,
            crop_bbox=list(row.crop_bbox) if row.crop_bbox else None,
            block_id=row.block_id,
            table=TableOut(**row.table_data) if row.table_data else None,
        )


class CitationOut(BaseModel):
    """The shape every generated answer returns for its sources."""

    document_id: uuid.UUID
    document_title: str
    page_number: int
    page_label: str | None = None
    segment_id: uuid.UUID
    quote: str | None = None
