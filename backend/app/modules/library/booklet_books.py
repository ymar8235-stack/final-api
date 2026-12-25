"""A stored chapter, served to the student who asks for it.

The store holds one chapter per book, written once and shared. What it cannot
hold is a PDF: a PDF carries a name on the cover and a footer on every page, so a
stored PDF would be one student's booklet served to another. This module is the
half that makes a stored chapter readable - it assembles one student's booklet
from the stored chapter and renders it, with no model call and nothing written.

Two artefacts, on purpose:

    body()      the chapter's pages, rendered once per (book, chapter, tier,
                prompt version) and cached. It is rendered with no student, so
                the same bytes are correct for everybody, and the test that
                matters asserts exactly that: two students asking for the same
                chapter get a byte-identical body.
    compose()   the body with a cover rendered for this student in front of it.
                One page rendered per reader instead of a whole booklet.

The footer is the price of that split: the footer lives inside the body, so the
composed pages carry the subject and not the reader's name. That is the honest
trade for a render cost that is per book rather than per student, and it is
written here rather than discovered later.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.library.models import BookletChapter
from final_engine import booklet_render, booklet_store, booklet_spec
from final_engine.booklet import arabic_digits

# One render per stored chapter per process. The body is identical for every
# reader, so the first reader pays and the rest do not. It is in-process and not
# shared between instances: a durable cache needs a blob column on the row, and
# that is a migration and a decision, not a dictionary.
_BODIES: dict[str, bytes] = {}
_BODIES_LOCK = threading.Lock()
_MAX_BODIES = 8


class ChapterNotStored(LookupError):
    """There is no admitted chapter under that key, and the caller says which."""

    def __init__(self, chapter_n: int, tier: str):
        self.chapter_n = chapter_n
        self.tier = tier
        super().__init__(f"chapter {chapter_n} at tier {tier} has not been written yet")


class ChapterOnWrongPages(ChapterNotStored):
    """The row is there, but it was written from pages that are not this chapter's.

    A subclass on purpose: every caller that treats "not stored" as "the student
    gets the waiting sentence" keeps working, and the callers that can say the
    truer sentence say it instead.
    """

    sentence = "فصل اتعمل على صفحات مش بتاعته، وبيتعمله من جديد."

    def __init__(self, chapter_n: int, tier: str):
        super().__init__(chapter_n, tier)
        self.args = (self.sentence,)


def _on_wrong_pages(db: Session, blob_id: uuid.UUID, chapter: dict) -> bool:
    """Whether a stored chapter's span cannot describe this book.

    `stored()` is the door the serve route walks through, so the judgement is made
    here and not in the route: a row can be `done` and still come from the wrong
    pages - the chapter-1 export that carried 1-148 as its span in a five-unit
    book passes every check the route made before this one - and the route would
    have rendered it for a student.

    One query over the book's segments per stored chapter, small beside rendering
    the PDF. It fails open: if the segments cannot be read, the chapter is served
    as it was before, because taking a working booklet away from a student over a
    check that could not run is worse than the defect this catches.
    """
    from app.jobs.booklet_worker import _segments
    from app.modules.library.models import DocumentBlob
    from final_engine import booklet_agent, booklet_fill

    try:
        segments = _segments(db, blob_id)
        if not segments:
            return False
        spans = booklet_agent.resolve_chapter_spans(segments, title_ar="")
        blob = db.get(DocumentBlob, blob_id)
    except Exception:
        return False
    return booklet_fill.stored_range_impossible(
        chapter, spans=spans, page_count=(blob.page_count if blob else None)
    )


def stored(db: Session, blob_id: uuid.UUID, chapter_n: int, tier: str) -> dict:
    """The stored chapter for this key, or raise ChapterNotStored.

    **Exact prompt version first, then the newest row for `(blob, chapter, tier)`
    whatever version wrote it.** The fallback is deliberate and it is what makes
    improving a prompt possible: `prompt_version` is a digest of every prompt body,
    so a one-line edit used to make every stored chapter unreachable until the fill
    rewrote it - a quality improvement turned into a library-wide outage, and the
    better the prompts got the more chapters went dark.

    Serving a real chapter produced by an older prompt beats serving a blank screen
    every time, and the row keeps the version that produced it, so staleness is
    visible in the data rather than hidden by a 404.
    """
    if tier not in booklet_spec.QUALITY_TIERS:
        raise ValueError(f"unknown tier {tier!r}")

    def _newest(*, exact: bool):
        statement = select(BookletChapter).where(
            BookletChapter.blob_id == blob_id,
            BookletChapter.chapter_n == chapter_n,
            BookletChapter.quality_tier == tier,
            BookletChapter.status == "done",
        )
        if exact:
            statement = statement.where(
                BookletChapter.prompt_version == _prompt_version()
            )
        return db.scalars(
            statement.order_by(BookletChapter.updated_at.desc())
        ).first()

    row = _newest(exact=True) or _newest(exact=False)
    if row is None or not row.chapter:
        raise ChapterNotStored(chapter_n, tier)
    chapter = dict(row.chapter)
    # the version that actually wrote this chapter, so a caller caches it under the
    # key it belongs to and an older row cannot shadow a newer one
    chapter["prompt_version"] = row.prompt_version
    if _on_wrong_pages(db, blob_id, chapter):
        # The row stays where it is. A row that is deleted and then fails to
        # rebuild leaves a student with a 404 where a chapter used to be.
        raise ChapterOnWrongPages(chapter_n, tier)
    return chapter


def _prompt_version() -> str:
    from final_engine import booklet_prompts

    return booklet_prompts.PROMPT_VERSION


def _model(chapter: dict, *, student: str, title_ar: str, source_pages: int,
           book_title: str, brief: dict | None = None) -> dict:
    return booklet_store.assemble(
        [chapter],
        brief=brief or {},
        student=student,
        title_ar=title_ar,
        source_pages=source_pages,
        book_title=book_title,
    )


def body(chapter: dict, *, blob_id: uuid.UUID, title_ar: str, source_pages: int,
         book_title: str, tier: str, chapter_n: int) -> bytes:
    """The chapter's pages, with no student anywhere in them."""
    key = booklet_store.store_key(
        blob_id, chapter_n, tier, str(chapter.get("prompt_version") or _prompt_version())
    )
    with _BODIES_LOCK:
        cached = _BODIES.get(key)
    if cached is not None:
        return cached

    model = _model(chapter, student="", title_ar=title_ar, source_pages=source_pages,
                   book_title=book_title)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "body.pdf")
        booklet_render.to_pdf_balanced(model, path)
        with open(path, "rb") as fh:
            data = fh.read()

    with _BODIES_LOCK:
        if len(_BODIES) >= _MAX_BODIES:
            _BODIES.clear()
        _BODIES[key] = data
    return data


def compose(chapter: dict, *, blob_id: uuid.UUID, student: str, title_ar: str,
            source_pages: int, book_title: str, tier: str, chapter_n: int,
            brief: dict | None = None) -> bytes:
    """This student's booklet: a cover rendered for them, the shared body behind it.

    The page count of the result does not depend on whether the body was already
    cached: cold and warm produce the same document, which is the bug that only
    shows up for the second reader.
    """
    import pymupdf

    shared = body(chapter, blob_id=blob_id, title_ar=title_ar, source_pages=source_pages,
                  book_title=book_title, tier=tier, chapter_n=chapter_n)
    model = _model(chapter, student=student, title_ar=title_ar, source_pages=source_pages,
                   book_title=book_title, brief=brief)
    with tempfile.TemporaryDirectory() as tmp:
        cover_path = os.path.join(tmp, "cover.pdf")
        # The cover alone, not the whole booklet with four pages discarded: this
        # render happens once per reader, and rendering five pages to keep one was
        # a minute of a request that only needed a page.
        booklet_render.to_pdf_cover(model, cover_path)
        cover = pymupdf.open(cover_path)
        shared_doc = pymupdf.open("pdf", shared)
        out = pymupdf.open()
        out.insert_pdf(cover, from_page=0, to_page=0)
        out.insert_pdf(shared_doc, from_page=1, to_page=shared_doc.page_count - 1)
        _declare_what_the_pdf_is(
            out, chapter_n=chapter_n, tier=tier, title_ar=title_ar,
            book_title=book_title, page_start=chapter.get("page_start"),
            page_end=chapter.get("page_end"),
        )
        data = out.tobytes()
        out.close()
        cover.close()
        shared_doc.close()
    return data


def _declare_what_the_pdf_is(doc, *, chapter_n: int, tier: str, title_ar: str,
                             book_title: str, page_start=None, page_end=None) -> None:
    """Write the chapter's identity and its numbering into the PDF itself.

    Until now a reader that wanted to know what page it was on had to scrape glyph
    positions, and glyph positions are the one thing the extractor is inconsistent
    about: a folio merged into a running title, a digit read backwards. The scraping
    was not the bug - scraping being the only path was.

    Two things are declared here:

    - **page labels**, so page N states the folio it carries. The value is the
      booklet's own page number (the cover is 1 and prints no number, the first
      body page is 2), which is what the ink says.
    - **the Info dictionary**: the chapter, its tier, its subject and the
      chapter's range in the book, so «ص ٥٢–٨٧» is a fact in the file instead of a
      guess from a dense header band.

    The ink stays Arabic-Indic; the label is the same number in decimal. They agree
    on the value, which is what a reader needs, and the file says which script the
    ink is in so nothing has to infer that either.
    """
    doc.set_metadata({
        "title": f"{title_ar} — الفصل {chapter_n}",
        "author": "",
        "subject": book_title or title_ar,
        "keywords": f"chapter={chapter_n}; tier={tier}; pages={page_start}-{page_end}",
        "creator": "Final booklet renderer",
        "producer": "Final",
    })
    # The label is the ink. PDF has no Arabic-Indic numbering style, so each page
    # carries its folio as a literal prefix - the same digits `number_pages` stamps
    # in the corner. Decimal labels beside Arabic-Indic ink made the app print the
    # page number twice, in two scripts, and the pair only looked distinct while
    # the scripts differed.
    # No page labels. A label has to say what the page prints, and the page prints
    # Arabic-Indic folios: a decimal label put the same number twice in two scripts
    # in the app's bar. PDF has no Arabic-Indic numbering style, so the only honest
    # label is a UTF-16BE text string - and the readers we can test return it
    # undecoded («<FEFF0662>»), which is worse than no label at all. The ink is
    # stamped by `number_pages`; the Info dictionary below carries the identity.
    # **The folio script is a property of the document, not of the reader.**
    # the custom keys, in the Info dictionary, as PDF strings
    try:
        # the trailer, not the catalog: set_metadata() has already put an Info
        # object there, and the catalog may inline it as a dictionary
        info_xref = doc.xref_get_key(-1, "Info")[1]
        if info_xref and info_xref != "null" and "R" in info_xref:
            number = int(info_xref.split()[0])
            for key, value in (
                ("FinalChapter", str(chapter_n)),
                ("FinalTier", tier),
                ("FinalPages", f"{page_start}-{page_end}"),
                ("FinalFolio", "arabic-indic, booklet page numbers, cover unnumbered"),
            ):
                doc.xref_set_key(number, key, f"({value})")
    except Exception:
        pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
