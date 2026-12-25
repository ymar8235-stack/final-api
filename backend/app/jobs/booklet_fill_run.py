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

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.jobs.booklet_worker import _session, _segments
from app.jobs.instance_lock import one_job_at_a_time
from app.modules.library.models import BookletChapter, BookletFillJob, Document, DocumentBlob
from final_engine import booklet_agent, booklet_fill, booklet_prompts, booklet_render, booklet_spec
from final_engine import llm


def fill_book(document_id: uuid.UUID, *, tier: str = booklet_fill.FILL_TIER,
              max_chapters: int | None = None, on_beat=None) -> dict:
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
        rows = session.scalars(
            select(BookletChapter).where(
                BookletChapter.blob_id == blob.id,
                BookletChapter.quality_tier == tier,
                BookletChapter.prompt_version == booklet_prompts.PROMPT_VERSION,
                BookletChapter.status == "done",
            )
        ).all()
        # The payloads and not only the numbers. This query is a second door into
        # the store - `booklet_books.stored()` is the one the serve route uses -
        # and a row can be done and still be written from pages that are not this
        # chapter's. Reading chapter_n alone is how a chapter built on the whole
        # book counted as done for unit 3 and was never rebuilt.
        stored_rows = {int(row.chapter_n): dict(row.chapter or {}) for row in rows}
        stored = sorted(stored_rows)
        title = document.title or "مذكرة"
        pages = blob.page_count or 0
        blob_id = blob.id

    spans = booklet_agent.resolve_chapter_spans(segments, title_ar=title)
    # A row whose pages cannot be this book's is not a chapter the store has. The
    # row stays in the table - deleting it would turn a wrong page into a 404 if
    # the rebuild never happens - it just stops counting as done, so the fill
    # writes it again and the new row replaces it under the same key.
    stale = _chapters_on_wrong_pages(stored_rows, spans=spans, page_count=pages)
    if stale:
        print(
            f"[fill] {len(stale)} stored chapter(s) sit on pages that are not theirs "
            f"and will be written again: {stale}",
            flush=True,
        )
        stored = [n for n in stored if n not in stale]
    brief = booklet_spec.normalize({})

    def build(n: int) -> dict:
        print(f"[fill] building chapter {n} of {title}", flush=True)
        # The call log is a ContextVar and nothing ever started it, so every
        # chapter in the store reported calls=0 and neurons=0 against a minute and
        # a half of real work: a measurement lying about the number the whole
        # queue is planned on. It is started here, in the thread that makes the
        # calls, because that is where the context lives.
        llm.start_calls()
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
        """Write the admitted chapters, and say what the database actually took.

        An upsert rather than `do nothing`: the key is the whole identity of a
        chapter, so a second fill of the same key is a repair, not a duplicate -
        and a row left unreadable by an older writer is exactly what a re-fill is
        for. The row count comes back from the database and is printed beside the
        number we meant to write, because "stored 1 chapter" while the insert
        matched nothing is the bug this file has already paid for once.
        """
        key_cols = ("blob_id", "chapter_n", "quality_tier", "prompt_version")
        written = 0
        with _session() as session:
            for row in rows:
                statement = pg_insert(BookletChapter).values(**row)
                statement = statement.on_conflict_do_update(
                    index_elements=list(key_cols),
                    set_={
                        **{k: statement.excluded[k] for k in row if k not in key_cols},
                        "updated_at": func.now(),
                    },
                ).returning(BookletChapter.id)
                if session.execute(statement).first() is not None:
                    written += 1
            session.commit()
        print(f"[fill] stored {written} of {len(rows)} chapter(s)", flush=True)

    def beat(n: int) -> None:
        print(f"[fill] chapter {n} finished, moving on", flush=True)
        if on_beat is not None:
            on_beat(n)

    result = booklet_fill.run_fill(
        spans=spans, stored=stored, build=build, save=save, tier=tier,
        max_chapters=max_chapters, on_beat=beat,
    )
    return {
        **result,
        "blob_id": str(blob_id),
        "chapters_in_book": len(spans),
        # named in the record: a fill that rewrites a chapter for this reason is
        # not a fill that found work missing, it is a fill repairing the store
        "rebuilt_wrong_pages": stale,
    }


def _chapters_on_wrong_pages(
    stored: dict[int, dict], *, spans: list[dict], page_count: int
) -> list[int]:
    """Stored chapters whose page range cannot describe the book they are in.

    `stored` is chapter number to the row's chapter payload. The judgement is
    `booklet_fill.stored_range_impossible`, the same one the serve route makes in
    `booklet_books.stored()`, so the fill and the serve can never disagree about
    which chapters are the store's.
    """
    return sorted(
        n
        for n, chapter in stored.items()
        if booklet_fill.stored_range_impossible(
            chapter, spans=spans, page_count=page_count
        )
    )


# A fill is claimed before its thread starts and touched between chapters, so a
# `running` row whose heartbeat is older than this is a process that died, not a
# chapter that is slow. Five minutes is longer than any single chapter call.
STALE_AFTER_SECONDS = 900


def start_fill(document_id: uuid.UUID, *, tier: str = booklet_fill.FILL_TIER,
               max_chapters: int | None = None) -> dict:
    """Insert the fill row, start the thread, and return the row.

    The row is written first and the thread second: a fill nobody can see is worse
    than a fill that never started. A book that already has a live fill returns
    that one, because paying twice for the same chapters is not a retry.
    """
    with _session() as session:
        document = session.scalar(select(Document).where(Document.id == document_id))
        if document is None:
            return {"error": "document not found"}
        live = session.scalar(
            select(BookletFillJob).where(
                BookletFillJob.document_id == document_id,
                BookletFillJob.status.in_(("queued", "running")),
            )
        )
        if live is not None:
            return _job_dict(live, joined=True)
        job = BookletFillJob(
            document_id=document_id,
            blob_id=document.blob_id,
            tier=tier,
            status="queued",
            max_chapters=max_chapters,
        )
        session.add(job)
        session.commit()
        payload = _job_dict(job)
        job_id = job.id

    import threading

    threading.Thread(
        target=run_fill_job, args=(job_id,), name=f"booklet-fill-{job_id}", daemon=True
    ).start()
    return payload


def run_fill_job(job_id: uuid.UUID) -> None:
    """Claim the row, fill the book, and leave the run's record on it.

    The advisory lock is the point of this function being here and not in the
    route: a fill and an ingest on one 512MB instance is a 137 kill, and a killed
    fill looks exactly like a model failure to whoever reads the logs next.
    """
    from datetime import datetime, timezone

    def now():
        return datetime.now(timezone.utc)

    with _session() as session:
        job = session.get(BookletFillJob, job_id)
        if job is None or job.status != "queued":
            return
        job.status = "running"
        job.started_at = now()
        job.heartbeat_at = job.started_at
        document_id = job.document_id
        tier = job.tier
        max_chapters = job.max_chapters
        session.commit()

    def touch(**fields) -> None:
        with _session() as session:
            row = session.get(BookletFillJob, job_id)
            if row is None:
                return
            for key, value in fields.items():
                setattr(row, key, value)
            row.heartbeat_at = now()
            session.commit()

    try:
        with one_job_at_a_time():
            result = fill_book(
                document_id,
                tier=tier,
                max_chapters=max_chapters,
                on_beat=lambda n: touch(),
            )
    except Exception as exc:  # the loop already catches per chapter; this is the rest
        print(f"[fill] job {job_id} raised: {type(exc).__name__}: {exc}", flush=True)
        touch(status="failed", error=f"{type(exc).__name__}: {exc}"[:2000], finished_at=now())
        return

    if result.get("error"):
        # the fill never started: a book nobody read, or no segments to walk
        touch(status="failed", error=str(result["error"])[:2000], finished_at=now())
        return

    stopped = result.get("stopped")
    touch(
        status="done" if not stopped else "failed",
        written=result.get("written") or [],
        refused=result.get("refused") or [],
        stopped=stopped,
        finished_at=now(),
    )
    print(
        f"[fill] job {job_id} finished: {len(result.get('written') or [])} written, "
        f"{len(result.get('refused') or [])} refused, stopped={stopped}",
        flush=True,
    )


def job_status(job_id: uuid.UUID) -> dict:
    """The row as an operator reads it, with a dead run called dead."""
    from datetime import datetime, timezone

    with _session() as session:
        job = session.get(BookletFillJob, job_id)
        if job is None:
            return {"error": "no such fill"}
        payload = _job_dict(job)
    if payload["status"] == "running" and payload.get("heartbeat_at"):
        beat = datetime.fromisoformat(payload["heartbeat_at"])
        age = (datetime.now(timezone.utc) - beat).total_seconds()
        payload["heartbeat_age_seconds"] = round(age)
        payload["stale"] = age > STALE_AFTER_SECONDS
    return payload


def _job_dict(job: BookletFillJob, *, joined: bool = False) -> dict:
    return {
        "job_id": str(job.id),
        "document_id": str(job.document_id),
        "blob_id": str(job.blob_id),
        "tier": job.tier,
        "status": job.status,
        "max_chapters": job.max_chapters,
        "written": job.written or [],
        "refused": job.refused or [],
        "stopped": job.stopped,
        "error": job.error,
        "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "joined_running_fill": joined,
    }
