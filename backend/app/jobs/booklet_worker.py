"""The booklet worker.

A booklet for a 1000-page book takes the whole document in memory and a few
seconds of rendering, so it cannot run inside the request the button fires. The
route queues a row in `booklet_jobs` and returns it; this worker claims the row,
builds the booklet from the segments already in the database, prints the PDF and
stores it, and the client polls the same row until it is done.

It runs on the privileged session for the same reason the ingest worker does:
there is no student on the request, and it must read segments and write a blob
that belong to whoever asked. `scripts/check_service_key_usage.py` keeps this
list short.

Run:  python -m app.jobs.booklet_worker --once
      python -m app.jobs.booklet_worker --loop
"""

from __future__ import annotations

import argparse
import os
import tempfile
import time
import traceback
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import _session_factory
from app.modules.academic.models import StudentProfile
from app.modules.identity.models import User
from app.modules.library import storage
from app.modules.library.models import BookletJob, Document, DocumentBlob, Segment

settings = get_settings()

# One CPU, one booklet at a time: rendering a 1000-page book twice at once is how
# a free instance runs out of memory.
POLL_SECONDS = 5

BOOKLET_FAILED = (
    "حصلت مشكلة وأنا بجهّز المذكرة، فما اتعملتش. جرّب تاني، ولو كررت نفس المشكلة "
    "قول لنا."
)
NO_ENGINE = (
    "السيرفر مش قادر يطلع PDF دلوقتي. المشكلة عندنا مش عندك، وجرّب تاني بعد شوية."
)
MODEL_UNAVAILABLE = (
    "موديل التوليد مش متاح دلوقتي، فالمذكرة ما اتعملتش. المشكلة عندنا مش عندك، "
    "وجرّب تاني بعد شوية."
)
NO_MODEL = (
    "توليد المذكرة محتاج موديل ذكاء اصطناعي، ولسه مش متظبط على السيرفر. "
    "المشكلة عندنا مش عندك."
)


STALE = (
    "المذكرة اتوقفت في النص (السيرفر اتقفل وهو شغال). تقدر تطلبها تاني."
)


# A worker that dies mid-job leaves the row in `running` with no thread behind
# it, and `(document_id, chapter_n)` is unique, so without this the student can
# never retry: every later request finds that row and is told it is running.
# Same failure as the ingest lane's, so the same shape fixes it.
def _stale_sql() -> str:
    return (
        "UPDATE booklet_jobs "
        "   SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END, "
        "       stage = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END, "
        "       progress_pct = 0, "
        "       error = CASE WHEN attempts >= max_attempts THEN :msg ELSE NULL END, "
        "       claimed_at = NULL, "
        "       updated_at = now() "
        " WHERE status = 'running' "
        "   AND COALESCE(claimed_at, updated_at) < now() - make_interval(secs => :secs) "
        "RETURNING id"
    )


def reap_stale(session: Session | None = None, *, grace_seconds: int | None = None) -> int:
    """Put rows a dead worker left behind back in the queue. Returns how many."""
    deadline = int(getattr(settings, "booklet_deadline_seconds", 240) or 240)
    grace = grace_seconds if grace_seconds is not None else deadline + 60
    own = session is None
    session = session or _session()
    try:
        rows = session.execute(text(_stale_sql()), {"secs": int(grace), "msg": STALE}).all()
        session.commit()
        return len(rows)
    finally:
        if own:
            session.close()


def _session() -> Session:
    return _session_factory()()


def claim() -> BookletJob | None:
    """Take one queued job. SKIP LOCKED so two workers never take the same row."""
    session = _session()
    try:
        row = session.execute(
            text(
                "UPDATE booklet_jobs SET status = 'running', stage = 'reading', "
                "progress_pct = 5, attempts = attempts + 1, claimed_at = now(), "
                "updated_at = now() "
                "WHERE id = (SELECT id FROM booklet_jobs WHERE status = 'queued' "
                "  ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1) "
                "RETURNING id"
            )
        ).first()
        session.commit()
        if row is None:
            return None
        return session.scalar(select(BookletJob).where(BookletJob.id == row[0]))
    finally:
        session.close()


def _segments(session: Session, blob_id: uuid.UUID) -> list[dict]:
    """The book as the booklet builder wants it: the contract's own field names."""
    rows = session.scalars(
        select(Segment)
        .where(Segment.blob_id == blob_id)
        .order_by(Segment.page_number, Segment.order_index)
    )
    out = []
    for s in rows:
        out.append(
            {
                "page": s.page_number,
                "kind": s.kind,
                "text": s.text,
                "bbox": list(s.bbox) if s.bbox else None,
                "reading_order": s.reading_order if s.reading_order is not None else s.order_index,
                "heading_level": s.heading_level,
                "block_id": s.block_id,
                "table": s.table_data,
            }
        )
    return out


def _student_name(session: Session, profile_id: uuid.UUID) -> str:
    row = session.execute(
        select(User.display_name)
        .join(StudentProfile, StudentProfile.user_id == User.id)
        .where(StudentProfile.id == profile_id)
    ).first()
    return (row[0] if row and row[0] else "").strip()


def _progress(session: Session, job_id: uuid.UUID, *, stage: str, pct: int) -> None:
    session.execute(
        text(
            "UPDATE booklet_jobs SET stage = :stage, progress_pct = :pct, updated_at = now() "
            "WHERE id = :id"
        ),
        {"stage": stage, "pct": pct, "id": job_id},
    )
    session.commit()


def _fail(session: Session, job: BookletJob, message: str, detail: str | None = None) -> None:
    job.error = message
    job.status = "failed"
    job.stage = "failed"
    job.result = {"error_detail": (detail or "")[-2000:]}
    session.commit()


def run_one() -> bool:
    """Build one booklet. Returns False when the queue was empty."""
    # every poll, so a job orphaned by a restart is retryable within one tick
    reap_stale()
    job = claim()
    if job is None:
        return False

    session = _session()
    try:
        document = session.scalar(select(Document).where(Document.id == job.document_id))
        if document is None:
            _fail(session, job, BOOKLET_FAILED, "document disappeared")
            return True
        blob = session.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
        if blob is None or blob.extraction_state != "extracted":
            _fail(session, job, BOOKLET_FAILED, "blob is not extracted")
            return True

        segments = _segments(session, blob.id)
        if not segments:
            _fail(session, job, BOOKLET_FAILED, "no segments")
            return True
        _progress(session, job.id, stage="building", pct=15)

        # Imported late: the engine is heavy, and a worker that starts fast
        # answers an empty queue fast.
        from final_engine import booklet_agent, booklet_render, booklet_spec, llm

        if not llm.configured():
            _fail(session, job, NO_MODEL, "llm not configured")
            return True

        params = job.params or {}
        chapters_en = {
            int(k): v for k, v in (params.get("chapters_en") or {}).items() if str(k).isdigit()
        }
        brief = booklet_spec.normalize(params.get("brief") or {})
        # Chapters already written are kept in result.chapters, so a quota wall,
        # a crash or a redeploy resumes the booklet instead of paying for the
        # same chapters twice. Chapters that exist as their own rows count too:
        # a student who built chapter three yesterday must not pay for it again
        # when he asks for the whole book today.
        finished = _finished_chapters(session, job)
        seen = {c.get("n") for c in finished}
        already = finished + [
            c for c in ((job.result or {}).get("chapters") or []) if c.get("n") not in seen
        ]

        def keep(chapter: dict) -> None:
            job.result = {"chapters": already + [chapter]}
            session.commit()

        # A chapter that cannot finish in a few minutes cannot fail usefully
        # either: the student is watching a spinner and the row is stuck in
        # `running`. The deadline is wall clock for the whole chain.
        deadline = int(getattr(settings, "booklet_deadline_seconds", 240) or 240)
        print(f"booklet job {job.id} chapter={job.chapter_n} "
              f"deadline_before={llm.remaining()} deadline_seconds={deadline}", flush=True)
        llm.start_deadline(deadline)
        print(f"booklet job {job.id} deadline_after={llm.remaining()}", flush=True)
        started_build = time.time()
        try:
            model = booklet_agent.build_booklet(
                segments,
                brief=brief,
                title_ar=document.title or "مذكرة",
                student=_student_name(session, job.student_profile_id),
                source_pages=blob.page_count or 0,
                chapters_en=chapters_en,
                existing=already,
                chapters=[job.chapter_n] if job.chapter_n else None,
                on_chapter=keep,
                on_progress=lambda stage, pct: _progress(session, job.id, stage=stage, pct=pct),
            )
        except booklet_agent.NoSuchChapter as exc:
            # The book has chapters and not this one. The student gets the list.
            _fail(session, job, str(exc), traceback.format_exc())
            return True
        except llm.LLMError as exc:
            # Every model in the chain failed, or the deadline ran out. The
            # student gets a sentence; the operator gets the attempts and the
            # time they took, so "gemini-3.8-flash 503 UNAVAILABLE" is in the row
            # and not only in the logs.
            took = round(time.time() - started_build, 1)
            _fail(session, job, MODEL_UNAVAILABLE, f"{exc} | {took}s of {deadline}s")
            return True
        finally:
            llm.clear_deadline()
        _progress(session, job.id, stage="rendering", pct=85)

        # to_pdf_balanced picks the engine from configuration and re-renders once
        # if a page came back mostly empty. The old direct to_pdf() call was
        # Chrome-only, which on a 512 MB container is a render that cannot run.
        try:
            import os
            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                pdf_path = os.path.join(tmp, "booklet.pdf")
                printable = model
                if job.chapter_n is not None:
                    printable = {**model, "scope": "chapter"}
                rendered = booklet_render.to_pdf_balanced(printable, pdf_path)
                data = open(pdf_path, "rb").read()
        except RuntimeError as exc:
            if "no Chrome" in str(exc) or "weasyprint is not installed" in str(exc):
                _fail(session, job, NO_ENGINE, str(exc))
                return True
            raise

        _progress(session, job.id, stage="storing", pct=90)
        sha = storage.sha256_of(data)
        key = storage.save_bytes(data, sha, ".pdf")

        job.pdf_sha256 = sha
        job.pdf_storage_key = key
        job.pdf_byte_size = len(data)
        job.pages = _pdf_pages(data)
        job.status = "done"
        job.stage = "done"
        job.progress_pct = 100
        job.error = None
        job.result = {
            "pages": job.pages,
            "byte_size": len(data),
            "sha256": sha,
            "totals": model.get("totals"),
            "verification": model.get("verification"),
            "render_engine": rendered.get("engine"),
            "page_fills": rendered.get("fills"),
            "gap_mm": rendered.get("gap_mm"),
            "models": sorted({c.get("model") for c in (model.get("chapters") or []) if c.get("model")}),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        if job.chapter_n is None:
            # A finished whole book leaves a row per chapter behind, so a later
            # request for one chapter is a lookup and not a rebuild.
            _keep_chapter_rows(session, job, document, model, finished)
        session.commit()
        return True
    except Exception as exc:  # noqa: BLE001 - a worker must never die on one book
        session.rollback()
        traceback.print_exc()
        if job.attempts < job.max_attempts:
            job.status = "queued"
            job.stage = "queued"
            job.progress_pct = 0
            job.error = None
        else:
            _fail(session, job, BOOKLET_FAILED, f"{type(exc).__name__}: {exc}")
        session.commit()
        return True
    finally:
        session.close()


def _finished_chapters(session: Session, job: BookletJob) -> list[dict]:
    """Chapters this document already has, from their own finished rows."""
    rows = session.scalars(
        select(BookletJob).where(
            BookletJob.document_id == job.document_id,
            BookletJob.chapter_n.is_not(None),
            BookletJob.status == "done",
            BookletJob.id != job.id,
        )
    ).all()
    out = []
    for row in sorted(rows, key=lambda r: r.chapter_n or 0):
        chapter = (row.result or {}).get("chapter")
        if chapter:
            out.append(chapter)
    return out


def _keep_chapter_rows(
    session: Session, job: BookletJob, document: Document, model: dict, finished: list[dict]
) -> None:
    """Write a done row per chapter the whole-book job just produced.

    The row carries the chapter's own JSON and its own PDF, because that is what
    a later single-chapter request reads. A chapter that already had a row is
    left alone: it was used as input, not rebuilt.
    """
    from final_engine import booklet_render  # imported here: run_one imports it late

    have = {c.get("n") for c in finished}
    for chapter in model.get("chapters") or []:
        n = chapter.get("n")
        if n in have:
            continue
        single = {**model, "chapters": [chapter], "scope": "chapter"}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "chapter.pdf")
                booklet_render.to_pdf_balanced(single, path)
                data = open(path, "rb").read()
        except Exception:  # a chapter copy is a convenience, not the deliverable
            traceback.print_exc()
            continue
        sha = storage.sha256_of(data)
        key = storage.save_bytes(data, sha, ".pdf")
        row = session.scalar(
            select(BookletJob).where(
                BookletJob.document_id == job.document_id, BookletJob.chapter_n == n
            )
        )
        if row is None:
            row = BookletJob(
                document_id=job.document_id,
                chapter_n=n,
                student_profile_id=job.student_profile_id,
                params=job.params,
            )
            session.add(row)
        row.status = "done"
        row.stage = "done"
        row.progress_pct = 100
        row.error = None
        row.pdf_sha256 = sha
        row.pdf_storage_key = key
        row.pdf_byte_size = len(data)
        row.pages = _pdf_pages(data)
        row.result = {"chapter": chapter, "pages": row.pages, "from_whole_book": True}
    session.commit()


def _pdf_pages(data: bytes) -> int:
    import pymupdf

    return pymupdf.open(stream=data, filetype="pdf").page_count


def start_inline_worker(poll_seconds: int = POLL_SECONDS) -> "threading.Thread":
    """Drain the booklet queue inside the web process.

    A deployed web service with no background worker is the common shape on a
    free plan, and a queue nobody drains is a button that never finishes. This
    starts the same claim loop the standalone worker runs, as a daemon thread.
    Two processes can run it at once: claim() takes the row with FOR UPDATE SKIP
    LOCKED, so the second one simply finds nothing.
    """
    import threading

    # Fail at startup on a malformed model config, not on the first chapter: a
    # dropped FINAL_LLM_EXTRA returns an empty answer that looks like a bad prompt.
    try:
        from final_engine import llm as _llm

        _llm.validate_config()
    except Exception as exc:  # a missing key is not fatal here; the job says so
        print(f"model config: {exc}")

    # Boot-time sweep before the first claim: a replaced container is the most
    # common way a row is orphaned, and this catches it in the same second the
    # process starts instead of waiting out the deadline.
    try:
        freed = reap_stale()
        if freed:
            print(f"reaped {freed} booklet job(s) orphaned by a restart")
    except Exception:
        traceback.print_exc()

    def _loop() -> None:
        while True:
            try:
                if not run_one():
                    time.sleep(poll_seconds)
            except Exception:  # a bad job must not kill the loop
                traceback.print_exc()
                time.sleep(poll_seconds)

    thread = threading.Thread(target=_loop, name="booklet-worker", daemon=True)
    thread.start()
    return thread


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    if args.once or not args.loop:
        built = run_one()
        print("built one booklet" if built else "queue empty")
        return 0
    # the standalone worker sweeps once on boot too
    try:
        freed = reap_stale()
        if freed:
            print(f"reaped {freed} booklet job(s) orphaned by a restart")
    except Exception:
        traceback.print_exc()
    while True:
        if not run_one():
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
