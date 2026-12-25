"""Fill a book's store: write each chapter once, keep the ones that pass both gates.

This is the loop the store exists for. It is deliberately not a student request:
it takes a document and a service credential, walks the book's chapters in order,
builds the ones the store does not have, and writes the rows the gates admit. It
stops when the book is done.

Three decisions, all of them made before this file existed:

- `standard` only. The other tiers are written the first time somebody asks for
  one, and a student who asks for an unfilled tier gets a waiting reason, not an
  error.
- a refused chapter keeps its cost on the record. It was paid for whether or not
  it is kept, and the queue has to see that or the capacity numbers lie.
- one job at a time, with a beat between chapters: a fill writing five chapters
  in a row must touch its row or the stall watchdog kills a fill that is working
  perfectly.
"""

from __future__ import annotations

import tempfile
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.jobs.booklet_worker import _session, _segments
from app.modules.library.models import Document, DocumentBlob, BookletChapter
from final_engine import booklet_agent, booklet_fill, booklet_prompts, booklet_render, booklet_spec


def fill_book(document_id: uuid.UUID, *, tier: str = booklet_fill.FILL_TIER,
              max_chapters: int | None = None) -> dict:
    """Fill one book's store. Returns what was written, refused and why it stopped."""
    with _session() as session:
        document = session.scalar(select(Document).where(Document.id == document_id))
        if document is None:
            return {"error": "document not found"}
        blob = session.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
        if blob is None or blob.extraction_state != "extracted":
            return {"error": "the book has not been read yet"}
        segments = _segments(session, blob.id)
        if not segments:
            return {"error": "the book has no text"}
        stored = [
            int(n)
            for n in session.scalars(
                select(BookletChapter.chapter_n).where(
                    BookletChapter.blob_id == blob.id,
                    BookletChapter.quality_tier == tier,
                    BookletChapter.prompt_version == booklet_prompts.PROMPT_VERSION,
                    BookletChapter.status == "done",
                )
            )
        ]
        title = document.title or "مذكرة"
        pages = blob.page_count or 0
        blob_id = blob.id

    spans = booklet_agent.resolve_chapter_spans(segments, title_ar=title)
    brief = booklet_spec.normalize({})

    def build(n: int) -> dict:
        print(f"[fill] building chapter {n} of {title}", flush=True)
        model = booklet_agent.build_booklet(
            segments,
            brief=dict(brief),
            title_ar=title,
            student="",
            source_pages=pages,
            chapters=[n],
        )
        model = {**model, "source": {**(model.get("source") or {}), "blob_id": str(blob_id)}}
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/chapter.pdf"
            try:
                booklet_render.to_pdf_balanced(model, path)
                model["render"] = booklet_render.render_verdict([])
            except booklet_render.LayoutOutOfBounds as exc:
                # the render half of the admission decision, and it is not optional:
                # a chapter whose page was never checked is not storable
                model["render"] = exc.verdict
        return model

    def save(rows: list[dict]) -> None:
        with _session() as session:
            for row in rows:
                statement = pg_insert(BookletChapter).values(**row)
                statement = statement.on_conflict_do_nothing(
                    index_elements=["blob_id", "chapter_n", "quality_tier", "prompt_version"]
                )
                session.execute(statement)
            session.commit()
        print(f"[fill] stored {len(rows)} chapter(s)", flush=True)

    def beat(n: int) -> None:
        print(f"[fill] chapter {n} finished, moving on", flush=True)

    result = booklet_fill.run_fill(
        spans=spans, stored=stored, build=build, save=save, tier=tier,
        max_chapters=max_chapters, on_beat=beat,
    )
    return {**result, "blob_id": str(blob_id), "chapters_in_book": len(spans)}
