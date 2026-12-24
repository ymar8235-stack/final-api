"""The ingest worker.

Ingestion is 13-25 seconds per A4 page on one CPU with PaddleOCR, so it cannot
run inside the request. The route queues a row in content_jobs and returns a job
id; this worker claims the row, runs the pipeline, and writes the result.

It runs on the privileged session: there is no student on the request, and it
must write the shared content tables that students may only read. This is one of
the two places allowed to hold privileged access, and `scripts/
check_service_key_usage.py` keeps it that way.

Run:  python -m app.jobs.ingest_worker --once
      python -m app.jobs.ingest_worker --loop
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import jsonschema
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import _session_factory
from app.jobs import instance_lock
from app.modules.library import quality, storage
from app.modules.library.models import (
    ContentJob,
    ContentNode,
    Document,
    DocumentBlob,
    DocumentPage,
    Segment,
)

settings = get_settings()

SCHEMA_PATH = (
    Path(__file__).resolve().parent.parent.parent / "ingest" / "schema" / "segment_contract.schema.json"
)


class ContractViolation(RuntimeError):
    """The pipeline returned something that does not match its own schema."""


def load_schema() -> dict:
    with SCHEMA_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


def _json_coerce(value):
    """Make the contract JSON-compatible before validating it.

    The OCR path returns gap bboxes as Python tuples, and JSON Schema (correctly)
    rejects a tuple where it asks for an array. That is a defect in the ingest
    package, reported upstream; normalising tuples to lists here is the smallest
    possible adapter and it cannot hide real drift, because it only changes the
    container type of a value that is already a sequence.

    Nothing else is coerced. A missing field, a wrong scalar type or a bad enum
    still fails validation and still stops the job.
    """
    if isinstance(value, tuple):
        return [_json_coerce(v) for v in value]
    if isinstance(value, list):
        return [_json_coerce(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_coerce(v) for k, v in value.items()}
    return value


def validate_contract(contract: object) -> dict:
    """Reject contract drift at the boundary.

    If the package changes shape under us, this fails here with a readable
    message instead of writing half-understood rows that later surface as wrong
    citations in a student's answer.
    """
    schema = load_schema()
    contract = _json_coerce(contract)
    try:
        jsonschema.validate(instance=contract, schema=schema)
    except jsonschema.ValidationError as exc:
        where = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ContractViolation(
            f"ingest output does not match segment_contract.schema.json at {where}: {exc.message}"
        ) from exc
    return contract  # type: ignore[return-value]


STALE = (
    "قراءة الكتاب اتوقفت في النص (السيرفر اتقفل وهو شغال)، وجاري إعادة المحاولة."
)


def ingest_deadline_seconds() -> int:
    """How long one ingest may run before its `running` row is presumed dead.

    A 1000-page book on one CPU is minutes, not seconds: extraction, OCR
    fallback and segmentation all run inside this job. The grace is derived from
    this number rather than typed twice, so the two cannot cross when it moves.
    """
    return int(getattr(settings, "ingest_deadline_seconds", 900) or 900)


def reap_grace_seconds(deadline: int | None = None) -> int:
    """How long a `running` row may sit before it is presumed dead."""
    return (deadline if deadline is not None else ingest_deadline_seconds()) + 60


def _stale_sql() -> str:
    """Rows a dead worker left behind, back in the queue or finally failed.

    Without this a `running` row is a dead end: the claim skips it, the student
    sees a book that never finishes, and nothing retries it, because the worker
    that held it is gone. `attempts >= max_attempts` is where it stops being a
    retry and becomes a failure with a reason the student can act on.
    """
    return (
        "UPDATE content_jobs "
        "   SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END, "
        "       progress_pct = CASE WHEN attempts >= max_attempts THEN 100 ELSE 0 END, "
        "       error = CASE WHEN attempts >= max_attempts THEN :msg ELSE NULL END, "
        "       claimed_at = NULL, "
        "       finished_at = CASE WHEN attempts >= max_attempts THEN now() ELSE NULL END "
        " WHERE status = 'running' "
        "   AND COALESCE(claimed_at, started_at, created_at) < now() - make_interval(secs => :secs) "
        "RETURNING id, blob_id, status"
    )


def reap_stale(session: Session | None = None, *, grace_seconds: int | None = None) -> int:
    """Put rows a dead worker left behind back in the queue. Returns how many."""
    grace = grace_seconds if grace_seconds is not None else reap_grace_seconds()
    own = session is None
    session = session or _session_factory()()
    try:
        rows = session.execute(text(_stale_sql()), {"secs": int(grace), "msg": STALE}).all()
        for _, blob_id, status in rows:
            if status == "failed":
                # the document must say so too, or the library shows a book that
                # is still "processing" forever
                session.execute(
                    text(
                        "UPDATE document_blobs SET extraction_state = 'failed', "
                        "extraction_error = :m WHERE id = :b"
                    ),
                    {"m": STALE[:2000], "b": blob_id},
                )
                session.execute(
                    text("UPDATE documents SET status = 'failed' WHERE blob_id = :b"),
                    {"b": blob_id},
                )
        session.commit()
        return len(rows)
    finally:
        if own:
            session.close()


def _claim(session: Session) -> uuid.UUID | None:
    """Take one queued job, atomically. SKIP LOCKED lets several workers run."""
    job_id = session.execute(
        text(
            "SELECT id FROM content_jobs "
            "WHERE status = 'queued' AND stage = 'ingest' "
            "ORDER BY created_at "
            "FOR UPDATE SKIP LOCKED LIMIT 1"
        )
    ).scalar()
    if job_id is None:
        return None
    session.execute(
        text(
            "UPDATE content_jobs SET status='running', claimed_at=now(), "
            "started_at=COALESCE(started_at, now()), progress_pct=5, attempts=attempts+1 "
            "WHERE id = :id"
        ),
        {"id": job_id},
    )
    session.commit()
    return job_id


def _fail(session: Session, job: ContentJob, blob: DocumentBlob, message: str) -> None:
    job.status = "failed"
    job.error = message[:2000]
    job.finished_at = datetime.now(timezone.utc)
    job.progress_pct = 100
    blob.extraction_state = "failed"
    blob.extraction_error = message[:2000]
    session.execute(text("UPDATE documents SET status='failed' WHERE blob_id = :b"), {"b": blob.id})
    session.commit()


def _clear_previous(session: Session, blob_id: uuid.UUID) -> None:
    """Re-ingest is a replace, not an append."""
    session.execute(text("DELETE FROM segments WHERE blob_id = :b"), {"b": blob_id})
    session.execute(text("DELETE FROM document_pages WHERE blob_id = :b"), {"b": blob_id})
    session.execute(text("DELETE FROM content_nodes WHERE blob_id = :b"), {"b": blob_id})
    session.flush()


def _table_has_no_words(segment: dict) -> bool:
    """A table whose every cell is empty or punctuation.

    Measured on a real scanned Arabic book: the table detector fires on noise and
    returns eleven rows of empty cells with `parsed: true`, and the segment text
    is `" |  | "` repeated. Stored, that is a citation that quotes nothing, and
    retrieval can match it because it is long. A grid with no letter and no digit
    in it is not a table, whatever the detector said.
    """
    if segment.get("kind") not in ("table", "table_row"):
        return False
    cells = (segment.get("table") or {}).get("cells")
    if not cells:
        return False
    flat = cells if all(isinstance(c, str) for c in cells) else [c for r in cells for c in r]
    return not any(any(ch.isalnum() for ch in (cell or "")) for cell in flat if isinstance(cell, str))


def record_engine_stats(session: Session, blob: DocumentBlob) -> None:
    """Store what the engine excluded when it assembled this document.

    The engine drops mirrored text silently by design, and a student who asks a
    question then gets fewer answers with no explanation. These counters are the
    explanation. They are recorded here, at ingest, so the note is there from the
    moment the book is ready rather than only after the first question.

    Never fatal: a document that ingested correctly must not fail because the
    engine could not be loaded for counting.
    """
    from app.modules.study import engine_pool

    try:
        title = session.scalar(select(Document.title).where(Document.blob_id == blob.id)) or ""
        # The engine reads a JSONL of segments, which is written on demand.
        engine_pool.ensure_segments_file(session, blob.id)
        engine = engine_pool.get_engine(blob.id, title)
        stats = engine.doc_stats(str(blob.id))
    except Exception:  # noqa: BLE001 - counting is never a reason to fail ingest
        return
    q = dict(blob.quality or {})
    q["engine_stats"] = {
        "segments_in": int(stats.get("segments_in") or 0),
        "units": int(stats.get("units") or 0),
        "assembly": stats.get("assembly"),
        "excluded_mirrored_segments": int(stats.get("excluded_mirrored_segments") or 0),
        "excluded_mirrored_units": int(stats.get("excluded_mirrored_units") or 0),
        "dropped_empty_segments": int(stats.get("dropped_empty_segments") or 0),
    }
    blob.quality = q


def persist_contract(session: Session, blob: DocumentBlob, contract: dict) -> dict:
    """Write pages, structure and segments. Page numbers are never invented."""
    # A grid the detector hallucinated is dropped before storage rather than
    # stored as an unciteable fragment.
    kept = [seg for seg in contract["segments"] if not _table_has_no_words(seg)]
    empty_tables = len(contract["segments"]) - len(kept)
    if empty_tables:
        contract = {**contract, "segments": kept}

    _clear_previous(session, blob.id)

    segments_by_page: dict[int, list[dict]] = {}
    for seg in contract["segments"]:
        segments_by_page.setdefault(int(seg["page"]), []).append(seg)

    # Structure tree. The contract gives chapter and section as strings on each
    # segment; folding them into nodes keeps the tree queryable without asking
    # the pipeline for a tree it does not produce.
    chapter_nodes: dict[str, ContentNode] = {}
    section_nodes: dict[tuple[str | None, str], ContentNode] = {}
    for order, node_title in enumerate(
        dict.fromkeys(s["chapter"] for s in contract["segments"] if s.get("chapter"))
    ):
        node = ContentNode(
            blob_id=blob.id,
            kind="chapter",
            order_index=order,
            title=node_title[:400],
            source="ingest",
        )
        session.add(node)
        chapter_nodes[node_title] = node
    session.flush()
    for order, key in enumerate(
        dict.fromkeys((s.get("chapter"), s["section"]) for s in contract["segments"] if s.get("section"))
    ):
        chapter_title, section_title = key
        parent = chapter_nodes.get(chapter_title) if chapter_title else None
        node = ContentNode(
            blob_id=blob.id,
            parent_id=parent.id if parent else None,
            kind="topic",
            order_index=order,
            title=section_title[:400],
            source="ingest",
        )
        session.add(node)
        section_nodes[key] = node
    session.flush()

    pages_saved = 0
    for page in contract["pages"]:
        number = int(page["page"])
        if number < 1:
            raise ContractViolation(f"page index {number} is not 1-based")
        page_segments = segments_by_page.get(number, [])
        raw_text = "\n".join(s["text"] for s in page_segments)
        session.add(
            DocumentPage(
                blob_id=blob.id,
                page_number=number,
                page_label=page.get("page_label"),
                method=page.get("method"),
                raw_text=raw_text or None,
                char_count=len(raw_text) or None,
                is_scanned=page.get("method") == "ocr",
                # Only a page that was actually OCR'd carries an OCR engine.
                ocr_engine=(
                    (contract["document"].get("extraction") or {}).get("engine")
                    if page.get("method") == "ocr"
                    else None
                ),
                ocr_confidence=page.get("mean_confidence"),
                width_pt=page.get("width_pt"),
                height_pt=page.get("height_pt"),
                mean_confidence=page.get("mean_confidence"),
                gaps=page.get("gaps") or [],
            )
        )
        pages_saved += 1
    session.flush()

    # page_id is NOT NULL, so resolve it before inserting segments rather than
    # patching afterwards. A segment pointing at a page we never stored is a
    # contract inconsistency, not something to paper over.
    page_ids = dict(
        session.execute(
            select(DocumentPage.page_number, DocumentPage.id).where(DocumentPage.blob_id == blob.id)
        ).all()
    )

    segments_saved = 0
    for number, page_segments in segments_by_page.items():
        ordered = sorted(page_segments, key=lambda s: s.get("reading_order") or 0)
        for index, seg in enumerate(ordered, start=1):
            chapter_title = seg.get("chapter")
            section_title = seg.get("section")
            node_id = None
            if section_title:
                node = section_nodes.get((chapter_title, section_title))
                node_id = node.id if node else None
            elif chapter_title:
                node = chapter_nodes.get(chapter_title)
                node_id = node.id if node else None

            page_id = page_ids.get(number)
            if page_id is None:
                raise ContractViolation(
                    f"segment {seg.get('id')} refers to page {number}, which is not in pages[]"
                )
            session.add(
                Segment(
                    blob_id=blob.id,
                    page_id=page_id,
                    page_number=number,
                    page_label=seg.get("page_label"),
                    node_id=node_id,
                    order_index=index,
                    text=seg["text"],
                    text_normalized="",  # the trigger fills this
                    token_count=None,
                    kind=seg["kind"],
                    confidence=seg.get("confidence"),
                    bbox=seg.get("bbox"),
                    crop_bbox=seg.get("crop_bbox"),
                    block_id=seg.get("block_id"),
                    reading_order=seg.get("reading_order"),
                    heading_level=seg.get("heading_level"),
                    flags=seg.get("flags") or [],
                    table_data=seg.get("table"),
                    source_meta=seg.get("source"),
                    external_id=seg.get("id"),
                )
            )
            segments_saved += 1
    session.flush()

    q = dict(contract["quality"])
    # Document-level warnings ride along in the same jsonb so the client reads
    # one object. They are not quality counters, so they keep their own key.
    q["document_warnings"] = contract["document"].get("warnings") or []
    # A table too wide to split into rows comes back as one coarse block. The
    # contract flags the segment but counts nothing, and the student needs to be
    # told in Arabic, so the count is derived here and stored beside the rest.
    q["empty_tables_dropped"] = empty_tables
    q["tables_over_segmented"] = sum(
        1 for seg in contract["segments"] if "table_over_segmented" in (seg.get("flags") or [])
    )
    blob.page_count = int(contract["document"]["page_count"])
    blob.extraction_state = "extracted"
    blob.extraction_error = None
    blob.extracted_at = datetime.now(timezone.utc)
    blob.quality = q
    blob.quality_level = quality.level_for(q)
    blob.numbers_dropped = q.get("numbers_dropped")
    blob.uncertain_numbers = q.get("uncertain_numbers")
    blob.mean_confidence = q.get("mean_confidence")
    blob.pages_without_page_label = q.get("pages_without_page_label")
    blob.contract_version = contract["document"].get("schema_version")
    blob.source_format = contract["document"].get("format")
    blob.pagination = contract["document"].get("pagination")
    blob.extraction = contract["document"].get("extraction")

    session.execute(
        text("UPDATE documents SET status='ready', updated_at=now() WHERE blob_id = :b"),
        {"b": blob.id},
    )
    session.commit()

    # The engine's own exclusions, now that the segments are stored. Counted after
    # the commit so a failure here cannot roll back a good ingest.
    record_engine_stats(session, blob)
    session.commit()

    return {"pages": pages_saved, "segments": segments_saved, "quality_level": blob.quality_level}


def run_job(job_id: uuid.UUID) -> None:
    """Run one job while holding the instance lock.

    The lock is what stops an ingest and a booklet render running at the same
    time on a 512 MB instance. See app/jobs/instance_lock.py.
    """
    with instance_lock.one_job_at_a_time():
        _run_job(job_id)


def _run_job(job_id: uuid.UUID) -> None:
    from ingest import IngestError, ingest_file

    session: Session = _session_factory()()
    try:
        job = session.get(ContentJob, job_id)
        if job is None:
            return
        blob = session.get(DocumentBlob, job.blob_id)
        if blob is None:
            _fail(session, job, job and blob or None, "blob is missing")  # type: ignore[arg-type]
            return

        try:
            path = storage.materialize(blob.storage_key)
        except storage.StorageUnavailable as exc:
            _fail(session, job, blob, f"stored file is unavailable: {exc}")
            return

        try:
            contract = ingest_file(
                str(path),
                document_id=str(blob.id),
                dpi=settings.ingest_dpi,
                engine=settings.ingest_engine,
                tessdata_dir=settings.tessdata_dir,
                ocr_lang=settings.ingest_ocr_lang,
            )
        except (IngestError, ValueError) as exc:
            _fail(session, job, blob, f"ingest failed: {exc}")
            return
        except Exception as exc:  # noqa: BLE001 - a crash must not wedge the queue
            _fail(session, job, blob, f"ingest crashed: {type(exc).__name__}: {exc}")
            return

        job.progress_pct = 90
        session.commit()

        try:
            validated = validate_contract(contract)
        except ContractViolation as exc:
            _fail(session, job, blob, str(exc))
            return

        try:
            summary = persist_contract(session, blob, validated)
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            _fail(session, job, blob, f"could not store the result: {type(exc).__name__}: {exc}")
            return

        job = session.get(ContentJob, job_id)
        job.status = "done"
        job.progress_pct = 100
        job.finished_at = datetime.now(timezone.utc)
        job.result = summary
        job.error = None
        session.commit()
    finally:
        session.close()


def run_once() -> bool:
    # every poll, so a job orphaned by a restart is retryable within one tick
    reap_stale()
    session: Session = _session_factory()()
    try:
        job_id = _claim(session)
    finally:
        session.close()
    if job_id is None:
        return False
    run_job(job_id)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest worker")
    parser.add_argument("--once", action="store_true", help="process one job and exit")
    parser.add_argument("--loop", action="store_true", help="poll forever")
    parser.add_argument("--interval", type=float, default=2.0, help="poll seconds")
    args = parser.parse_args()

    if args.once or not args.loop:
        did = run_once()
        print("processed one job" if did else "no queued jobs")
        return

    print("ingest worker polling; ctrl-c to stop")
    while True:
        try:
            if not run_once():
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("stopped")
            return


if __name__ == "__main__":
    main()
