from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator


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


class ChapterProgressOut(BaseModel):
    """One chapter of a booklet, projected from its job row."""

    n: int
    status: str
    # Why it failed, when it failed: no_text, blocked, quota or model.
    code: str | None = None
    pages: int | None = None
    updated_at: datetime | None = None
    # The client acts on this: a chapter that ran out of provider quota is the one
    # case that is always safe to retry unattended, because the bucket refills on
    # its own. Every other code means a retry either cannot help or should be our
    # decision, not the phone's.
    retryable: bool = False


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
    # The row under the file name. The size is the blob's, and the type is derived
    # here rather than guessed in the app: the server has the mime type, so the
    # badge is a fact instead of a filename extension the app had to parse.
    size_bytes: int | None = None
    file_type: str | None = None
    # The library row has to tell «الفصل جاهز» from «اعمل الفصل» without asking
    # once per book: chapters_ready counts readable chapters, has_booklet says a
    # whole-book PDF exists. A whole-book row with no chapters reads 0 / true,
    # the transient state while a book job runs.
    chapters_ready: int = 0
    has_booklet: bool = False
    # How many chapters the booklet will have and what each may spend on pages.
    # Both are null until the planner has decided, and null means "not decided
    # yet", never "unlimited".
    chapters_planned: int | None = None
    page_budget: int | None = None
    # Every chapter the document has, including the ones written as checkpoints by
    # a whole-book job that has not finished: that is what tells a partial booklet
    # from a complete one, and what a resume reads.
    chapters: list[ChapterProgressOut] = []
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

    @field_validator("header", mode="before")
    @classmethod
    def _header_cells_are_text(cls, value):
        """A header row can be ragged: an empty cell is stored as null.

        Five pages of a real 148-page book returned a bare 500 because of this -
        the extractor writes null for an empty header cell and `list[str]` refuses
        it, so the whole page's segments route failed. An empty cell is text that
        happens to be empty, not a reason to refuse the page.
        """
        if value is None or not isinstance(value, (list, tuple)):
            return value
        return ["" if cell is None else str(cell) for cell in value]

    @field_validator("cells", mode="before")
    @classmethod
    def _body_cells_are_text(cls, value):
        if value is None or not isinstance(value, (list, tuple)):
            return value

        def one(cell):
            return "" if cell is None else str(cell)

        return [
            [one(cell) for cell in row] if isinstance(row, (list, tuple)) else one(row)
            for row in value
        ]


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
    # The durable anchor for a citation: `id` is not stable across a re-ingest,
    # this is. A client that stores it can be re-pointed at the new row, and
    # "did this passage change?" is a comparison of two hashes.
    content_hash: str | None = None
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
            content_hash=row.content_hash,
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


# The one register the prose is written in. See `_register_is_fixed` below.
SUPPORTED_REGISTER = "فصحى مبسطة"


class BookletRequest(BaseModel):
    """What a client may ask for when it creates a booklet.

    Both fields are optional: the button in the app sends nothing, and a client
    that knows the book's English chapter titles can pass them so the headings
    come out bilingual.
    """

    regenerate: bool = False
    # Ask for one chapter, or omit for the whole book. Chapter-on-demand is the
    # default product shape: a student opens the chapter he is studying and pays
    # for that, not for the book.
    chapter: int | None = None
    chapters_en: dict[str, str] | None = None
    # What the student wants: pages, depth, examples, question count, topics to
    # emphasise. Normalised by final_engine.booklet_spec before it is stored.
    brief: dict | None = None
    # `brief.register` used to be a choice, and the prose honoured it. It cannot
    # any more: a register the student picks changes the prose, and the prose is
    # written once per book and served to every student of it, so a per-student
    # register has nowhere to live. The field is still accepted - a client that
    # sends the default keeps working - and anything else is refused here, at the
    # boundary, with a reason. A field that is accepted and ignored is worse than
    # a field that is refused.
    # Which writer makes the chapter: `model_first` (a model writes it, the
    # verifier repairs and drops) or `extraction_first` (the book's own tables,
    # definitions and lists lifted by rules, a model asked only where the book
    # leaves a topic unexplained). Omitted means model_first, so a client that
    # sends nothing keeps the path it already shipped.
    writer: str | None = None
    # Where the chapter's questions come from. `from_book` keeps the model's
    # prose and replaces its questions with a set asked of the book's own text,
    # each carrying its page, each passing the same gate the generated ones get.
    # Omitted means the writer's own questions, as shipped.
    questions: str | None = None

    @field_validator("brief")
    @classmethod
    def _register_is_fixed(cls, brief: dict | None) -> dict | None:
        """One register, and say so instead of ignoring what was asked for.

        The booklet is written once per book: its prose cannot change with the
        reader, so a student's register preference cannot reach it. Refusing is
        honest; taking the field and writing something else is not.
        """
        if not brief:
            return brief
        register = brief.get("register")
        if register is None or str(register).strip() in ("", SUPPORTED_REGISTER):
            return brief
        raise ValueError(
            f"register is fixed at «{SUPPORTED_REGISTER}»: the booklet is written "
            "once per book, so its Arabic cannot change with the reader. Drop the "
            "field to get the default."
        )


class ChapterSectionOut(BaseModel):
    title: str = ""
    page: int | None = None
    explanation: list[str] = []
    example: dict | None = None
    table: dict | None = None


class ChapterPointOut(BaseModel):
    text: str = ""
    page: int | None = None


class ChapterDefinitionOut(BaseModel):
    term: str = ""
    text: str = ""
    page: int | None = None


class ChapterQuestionOut(BaseModel):
    q: str = ""
    a: str = ""
    page: int | None = None
    kind: str = "short"
    options: list[str] | None = None
    answer_index: int | None = None


class ChapterSourceOut(BaseModel):
    document_id: str
    pages: list[int | None] = []


class BookletChapterOut(BaseModel):
    """The reading surface: what the app renders, with tappable page numbers.

    Every `page` is a file page, an integer beside the document id, never text
    inside a sentence. Declared here so a change in the engine's shape breaks a
    test instead of a screen.
    """

    document_id: str
    chapter: int | None = None
    title_ar: str = ""
    title_en: str = ""
    page_start: int | None = None
    page_end: int | None = None
    thesis: str = ""
    intro: str = ""
    sections: list[ChapterSectionOut] = []
    points: list[ChapterPointOut] = []
    definitions: list[ChapterDefinitionOut] = []
    questions: list[ChapterQuestionOut] = []
    # The practice set, and only that: the number the student is quizzed on. It is
    # the length of `questions` above, not the book's lifted bank - that bank is
    # what `questions` may be built from, and `verification.questions` records
    # which path produced it. Absent means a payload that predates this field, and
    # the app hides the quiz; zero means a chapter with no questions to quiz on.
    question_count: int | None = None
    source: ChapterSourceOut
    model: str = ""


class BookletJobOut(BaseModel):
    """The booklet job as the client polls it.

    `download_url` is present only when there is a PDF to fetch: a URL that 404s
    is worse than no URL, because the client has to guess whether it is early.
    """

    id: uuid.UUID
    document_id: uuid.UUID
    chapter: int | None = None
    # True when the structured chapter is stored, so the app knows it can fetch
    # the readable version and not only the PDF.
    chapter_ready: bool = False
    status: str  # queued | running | done | failed
    stage: str  # queued | reading | building | rendering | storing | done
    progress_pct: int
    pages: int | None = None
    byte_size: int | None = None
    error: str | None = None
    # Operator-visible state, because every diagnosis of a stuck job otherwise
    # needs a database shell: how many attempts it has had, how many it gets, and
    # when a worker last claimed it.
    attempts: int = 0
    max_attempts: int = 0
    claimed_at: datetime | None = None
    download_url: str | None = None
    reused: bool = False
    created_at: datetime
    updated_at: datetime
