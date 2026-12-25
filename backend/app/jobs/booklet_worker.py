"""The booklet worker.

A booklet for a 1000-page book takes the whole document in memory and a few
seconds of rendering, so it cannot run inside the request the button fires. The
route queues a row in `booklet_jobs` and returns it; this worker claims the row,
builds the booklet from the segments already in the database, prints the PDF and
stores it, and the client polls the same row until it is done.

Two rules this file exists to keep
---------------------------------
**No database session is held across a model call.** A model call takes a
minute, and a connection held for a minute is a connection the pooler has
already closed: the commit after it then waits for TCP to give up, which is
minutes of silence with nothing printed. So the build is three phases - read
what the build needs and close, do the model work with no session at all, open a
fresh session to write the result - and every write opens its own short one.

**Every write has a statement timeout.** The phases above are the fix; the
timeout is the belt. `set_config('statement_timeout', ..., true)` is
transaction-local, so it covers the commit as well as the statement, and it is
the idiom `app.core.db.student_session` already uses for the same reason.

It runs on the privileged session for the same reason the ingest worker does:
there is no student on the request, and it must read segments and write a blob
that belong to whoever asked. `scripts/check_service_key_usage.py` keeps this
list short.

Run:  python -m app.jobs.booklet_worker --once
      python -m app.jobs.booklet_worker --loop
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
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

# A statement, or a commit, that needs longer than this is a dead connection and
# not a slow write. Fifteen seconds is generous for a few thousand rows and
# nowhere near the minutes a killed socket takes to notice.
STATEMENT_TIMEOUT_MS = 15_000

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
BOUNDS_FAILED = (
    "المذكرة اتكتبت، بس الصفحات طلعت مش مظبوطة (محتوى خارج الهامش)، فمش "
    "هنسلّمها كده. جرّب تاني، ولو كررت نفس المشكلة قول لنا."
)


STALE = (
    "المذكرة اتوقفت في النص (السيرفر اتقفل وهو شغال). تقدر تطلبها تاني."
)

# Said to a student whose job stopped moving without an error of its own.
STALLED = (
    "المذكرة وقفت في النص من غير ما تخلص. اتلغت، وتقدر تطلبها تاني."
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


def deadline_seconds() -> int:
    """The one place the job's wall clock is decided.

    Measured on a 12-page chapter: 385 seconds of model time across seven calls,
    all of them finishing cleanly, and 420 seconds could not hold it. One chapter
    is about ten minutes of model time, so 1,200 is that arithmetic with room for
    a repair, and the reaper's grace is derived from it here so the two cannot
    cross when the deadline moves.
    """
    return int(getattr(settings, "booklet_deadline_seconds", 1200) or 1200)


def reap_grace_seconds(deadline: int | None = None) -> int:
    """How long a `running` row may sit before it is presumed dead."""
    return (deadline if deadline is not None else deadline_seconds()) + 60


def reap_stale(session: Session | None = None, *, grace_seconds: int | None = None) -> int:
    """Put rows a dead worker left behind back in the queue. Returns how many."""
    grace = grace_seconds if grace_seconds is not None else reap_grace_seconds()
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
    """A session whose statements and commit die in seconds, not minutes.

    `set_config(..., true)` is transaction-local, so the timeout it sets covers
    the commit of that transaction too: a connection the pooler closed while a
    model was thinking fails loudly here instead of hanging until the OS gives up.
    """
    session = _session_factory()()
    try:
        session.execute(
            text("SELECT set_config('statement_timeout', :ms, true)"),
            {"ms": str(STATEMENT_TIMEOUT_MS)},
        )
    except Exception:  # a pooler that refuses the setting must not stop the job
        traceback.print_exc()
    return session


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
                "  AND (result->>'not_before' IS NULL "
                "       OR (result->>'not_before')::timestamptz <= now()) "
                # One job at a time, across every worker process. Two instances
                # each claimed one and rendered at once on a 512MB instance, and
                # the render sat at 85% for minutes: memory is the scarce
                # resource here, not tokens. A row that has stopped moving does
                # not hold the queue - the watchdog fails it within the same
                # STALL_SECONDS - so a wedged job cannot block the next student.
                "  AND NOT EXISTS (SELECT 1 FROM booklet_jobs r "
                "    WHERE r.status = 'running' "
                "      AND r.updated_at > now() - CAST(:stall || ' seconds' AS interval)) "
                "  ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1) "
                "RETURNING id"
            ),
            {"stall": int(CLAIM_GUARD_SECONDS)},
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


# ---------------------------------------------------------------------------
# Writes. Each one opens its own session, because the caller holds none: the
# build runs for minutes with no connection checked out, and a progress tick
# from inside it must not resurrect the session that was closed to make that
# possible.
# ---------------------------------------------------------------------------


class JobCancelled(Exception):
    """The operator stopped this job. Unwind; do not requeue."""


def _progress(job_id: uuid.UUID, *, stage: str, pct: int) -> None:
    # Speak on the way in, not only on the way out. A worker that prints nothing
    # when a write succeeds and a traceback when it fails leaves the log with no
    # way to tell "the write never happened" from "the write was never tried",
    # which is what made a two-minute bug look like a six-hour wedge.
    print(f"booklet job {job_id} progress -> {stage} {pct}%", flush=True)
    try:
        with _session() as session:
            row = session.execute(
                text("SELECT status, error FROM booklet_jobs WHERE id = :id"),
                {"id": job_id},
            ).first()
            if row is not None and str(row[0]) == "failed" and "اتلغت" in str(row[1] or ""):
                raise JobCancelled(str(job_id))
            result = session.execute(
                text(
                    "UPDATE booklet_jobs SET stage = :stage, progress_pct = :pct, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"stage": stage, "pct": pct, "id": job_id},
            )
            session.commit()
            if not result.rowcount:
                # An UPDATE that matches nothing commits happily and prints
                # nothing. `booklet_jobs` carries row-level security, so a role
                # with no policy sees zero rows rather than an error, and the app
                # shows a student a progress bar driven by nothing. Say it out
                # loud instead of looking like a job that simply stopped moving.
                print(
                    f"booklet job {job_id} progress wrote 0 rows "
                    f"({stage} {pct}%) - the row was not updated",
                    flush=True,
                )
    except JobCancelled:
        raise
    except Exception:
        # A progress tick is a courtesy to a spinner. It must never fail a job
        # that is otherwise working - but it must not leave a poisoned session
        # behind either: one failed statement aborts the transaction, and every
        # later statement in it fails with "current transaction is aborted"
        # whatever the real cause was.
        traceback.print_exc()
        try:
            session.rollback()
        except Exception:
            pass


def _calls_today() -> list[dict]:
    """The per-call record, if the model client was in this thread's context."""
    try:
        from final_engine import llm

        return llm.calls()
    except Exception:
        return []


def _tail(detail: str | None, limit: int = 8000) -> str:
    """The end of a plain-text detail, marked when it was cut."""
    text = detail or ""
    if len(text) <= limit:
        return text
    return "…" + text[-(limit - 1):]


def _detail_json(payload: dict, limit: int = 8000) -> str:
    """The detail as JSON that can still be parsed at the other end.

    Cutting a serialized object at 8,000 characters leaves half a string, and that
    is what a finished job's row held: an operator could not read it back. So the
    content is cut - the oldest calls, the longest message - and the object stays
    whole.
    """

    def dump(value: dict) -> str:
        return json.dumps(value, ensure_ascii=False)

    text = dump(payload)
    if len(text) <= limit:
        return text
    for key in ("calls", "dropped"):
        items = payload.get(key)
        while isinstance(items, list) and items and len(text) > limit:
            items.pop(0)
            text = dump(payload)
    for key, value in list(payload.items()):
        if isinstance(value, str) and len(value) > 600 and len(text) > limit:
            payload[key] = value[:600] + "…"
            text = dump(payload)
    while isinstance(payload.get("calls"), list) and payload["calls"] and len(text) > limit:
        payload["calls"].pop(0)
        text = dump(payload)
    if len(text) > limit:
        return dump(
            {
                "truncated": True,
                "keys": sorted(payload),
                "calls": len(payload.get("calls") or []),
                "dropped": [
                    d.get("n") for d in (payload.get("dropped") or []) if isinstance(d, dict)
                ],
            }
        )
    return text


def record_plan(
    job_id: uuid.UUID,
    *,
    chapters_planned: int | None = None,
    page_budget: int | None = None,
) -> None:
    """Write the plan on the job row before the first chapter is charged.

    The shelf reads these two numbers while the booklet is still being written:
    «٩ فصول، ٤ صفحات للفصل» is the promise the student saw when he asked. They
    are written once, by the worker that owns the row, and the caller's session
    never touches them.

    This function was called and never defined: the whole-book path raised
    `NameError: record_plan` at the first chapter's planning step, and only a
    test that reads the row caught it, because a chapter job never reaches this
    branch.
    """
    with _session() as session:
        session.execute(
            text(
                "UPDATE booklet_jobs SET chapters_planned = :planned, "
                "page_budget = :budget, updated_at = now() WHERE id = :id"
            ),
            {"planned": chapters_planned, "budget": page_budget, "id": job_id},
        )
        session.commit()


# A heartbeat that can block the thing it is watching is worse than no heartbeat.
# The first version of `_touch` opened a session on the model-call path, and a
# job stopped dead after two successful calls with no error: a write waiting on a
# pooler that had closed its connection is minutes of silence, and it was inside
# the beat. So the beat never touches the call path: at most one write every
# TOUCH_SECONDS, on a daemon thread nobody waits for.
TOUCH_SECONDS = 20.0
_TOUCH_LOCK = threading.Lock()
_LAST_TOUCH: dict[str, float] = {}


def _touch(job_id: uuid.UUID) -> None:
    """Say the job is alive without saying anything else, and without blocking.

    The stage and the percentage do not move: a number that jumps while the work
    has not advanced is its own lie. The timestamp is the signal.
    """
    key = str(job_id)
    now = time.time()
    with _TOUCH_LOCK:
        if now - _LAST_TOUCH.get(key, 0.0) < TOUCH_SECONDS:
            return
        _LAST_TOUCH[key] = now
    threading.Thread(target=_touch_now, args=(job_id,), name="booklet-touch", daemon=True).start()


def _touch_now(job_id: uuid.UUID) -> None:
    try:
        with _session() as session:
            session.execute(
                text(
                    "UPDATE booklet_jobs SET updated_at = now() "
                    "WHERE id = :id AND status = 'running'"
                ),
                {"id": job_id},
            )
            session.commit()
    except Exception:  # a heartbeat that dies must not cost the build
        traceback.print_exc()
        try:
            session.rollback()
        except Exception:
            pass


def _fail(
    job_id: uuid.UUID,
    message: str,
    detail: str | None = None,
    *,
    code: str | None = None,
) -> None:
    """Mark the job failed, and say so on stdout first.

    The printed line is not decoration: two stalls tonight printed nothing, and
    the missing line was the whole cost of finding them.

    `code` is the reason in a closed set the app can act on - no readable text,
    blocked, quota spent, model unusable - so a retry can decide from the row
    whether it is worth trying again, instead of parsing a sentence.
    """
    print(f"booklet job {job_id} FAILED: {message} | {(detail or '')[-500:]}", flush=True)
    with _session() as session:
        session.execute(
            text(
                "UPDATE booklet_jobs SET status = 'failed', stage = 'failed', "
                "error = :msg, code = :code, updated_at = now(), "
                # merged, not replaced: chapters already written stay in the row
                # so a retry does not pay for them again
                "result = COALESCE(result, '{}'::jsonb) || CAST(:result AS jsonb) "
                "WHERE id = :id"
            ),
            {
                "msg": message,
                "code": code,
                "result": json.dumps(
                    {
                        "error_detail": _tail(detail),
                        # what each model did, so the failure is readable from the
                        # row instead of from a log somebody else has to open
                        "calls": _calls_today(),
                    }
                ),
                "id": job_id,
            },
        )
        session.commit()


def _park(job_id: uuid.UUID, exc: BaseException) -> None:
    """Wait for the pool instead of failing, and say why.

    A dry pool is not the student's fault and it is not the end of the work: the
    chapters already written are checkpointed. The job goes back to the queue with
    `not_before` set to the moment the soonest bucket returns, and
    `waiting_reason` so the app can tell the student the truth rather than leaving
    a spinner. After MAX_WAITS the job fails: a job that has waited five times
    against a pool that never has room is stuck, not waiting.
    """
    import json as _json

    from datetime import datetime, timezone

    reset = getattr(exc, "reset_at", None)
    not_before = (reset or datetime.now(timezone.utc)).isoformat()
    with _session() as session:
        row = session.execute(
            text("SELECT COALESCE((result->>'waits')::int, 0) FROM booklet_jobs WHERE id = :id"),
            {"id": job_id},
        ).first()
        waits = int(row[0] or 0) if row else 0
        if waits >= MAX_WAITS:
            session.close()
            _fail(job_id, str(exc), f"gave up after {waits} waits for the pool")
            return
        session.execute(
            text(
                "UPDATE booklet_jobs SET status = 'queued', stage = 'waiting', "
                "progress_pct = 0, error = :msg, claimed_at = NULL, updated_at = now(), "
                "result = COALESCE(result, '{}'::jsonb) || CAST(:result AS jsonb) "
                "WHERE id = :id"
            ),
            {
                "msg": str(exc),
                "result": _json.dumps(
                    {
                        "waits": waits + 1,
                        "not_before": not_before,
                        "waiting_reason": str(exc),
                    }
                ),
                "id": job_id,
            },
        )
        session.commit()
    print(f"booklet job {job_id} parked until {not_before} (wait {waits + 1})", flush=True)


MAX_WAITS = 5


def _requeue(job_id: uuid.UUID) -> None:
    with _session() as session:
        session.execute(
            text(
                "UPDATE booklet_jobs SET status = 'queued', stage = 'queued', "
                "progress_pct = 0, error = NULL, claimed_at = NULL, updated_at = now() "
                "WHERE id = :id AND status = 'running'"
            ),
            {"id": job_id},
        )
        session.commit()


def _fail_or_requeue(job_id: uuid.UUID, exc: BaseException) -> None:
    """One attempt died. Retry it in place until max_attempts, then fail it."""
    with _session() as session:
        row = session.execute(
            text("SELECT attempts, max_attempts FROM booklet_jobs WHERE id = :id"),
            {"id": job_id},
        ).first()
    if row is None:
        print(f"booklet job {job_id} is gone; nothing to retry", flush=True)
        return
    attempts, max_attempts = int(row[0] or 0), int(row[1] or 1)
    if attempts < max_attempts:
        print(f"booklet job {job_id} attempt {attempts}/{max_attempts} died, "
              f"back in the queue", flush=True)
        _requeue(job_id)
    else:
        _fail(job_id, BOOKLET_FAILED, f"{type(exc).__name__}: {exc}")


def _keep_chapters(job_id: uuid.UUID, chapters: list[dict]) -> None:
    """A finished chapter goes into the row now, not at the end.

    A quota wall, a redeploy or a crash then resumes the booklet instead of
    paying for the same chapters twice.
    """
    try:
        with _session() as session:
            session.execute(
                text(
                    "UPDATE booklet_jobs SET updated_at = now(), "
                    "result = COALESCE(result, '{}'::jsonb) || CAST(:result AS jsonb) "
                    "WHERE id = :id"
                ),
                {"result": json.dumps({"chapters": chapters}), "id": job_id},
            )
            session.commit()
    except Exception:
        # Losing a checkpoint costs money on a retry; failing the chapter costs
        # the chapter. The chapter wins.
        traceback.print_exc()


def _keep_draft(job_id: uuid.UUID, chapter_n: int, draft: dict) -> None:
    """A finished section goes into the row now, not at the end of the chapter.

    A chapter that dies at section five resumes at section five instead of paying
    for sections one to four again.
    """
    try:
        with _session() as session:
            session.execute(
                text(
                    "UPDATE booklet_jobs SET updated_at = now(), "
                    "result = COALESCE(result, '{}'::jsonb) || CAST(:result AS jsonb) "
                    "WHERE id = :id"
                ),
                {"result": json.dumps({"drafts": {str(chapter_n): draft}}), "id": job_id},
            )
            session.commit()
    except Exception:
        traceback.print_exc()


# ---------------------------------------------------------------------------
# Read phase: everything the build needs, read once, session closed before any
# model call.
# ---------------------------------------------------------------------------


@dataclass
class _Plan:
    """The build's inputs as plain values, so nothing outlives the session."""

    job_id: uuid.UUID
    document_id: uuid.UUID
    chapter_n: int | None
    title: str
    page_count: int
    student: str
    segments: list[dict] = field(default_factory=list)
    brief: dict = field(default_factory=dict)
    chapters_en: dict[int, str] = field(default_factory=dict)
    finished: list[dict] = field(default_factory=list)
    already: list[dict] = field(default_factory=list)
    drafts: dict = field(default_factory=dict)
    writer: str = "model_first"
    questions_from_book: bool = False
    rebuild: bool = False
    page_budget: int | None = None
    problem: tuple[str, str] | None = None


def _load(job_id: uuid.UUID) -> _Plan | None:
    from final_engine import booklet_spec

    with _session() as session:
        job = session.scalar(select(BookletJob).where(BookletJob.id == job_id))
        if job is None:
            return None
        plan = _Plan(
            job_id=job_id,
            document_id=job.document_id,
            chapter_n=job.chapter_n,
            title="",
            page_count=0,
            student="",
        )
        document = session.scalar(select(Document).where(Document.id == job.document_id))
        if document is None:
            plan.problem = (BOOKLET_FAILED, "document disappeared")
            return plan
        blob = session.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
        if blob is None or blob.extraction_state != "extracted":
            plan.problem = (BOOKLET_FAILED, "blob is not extracted")
            return plan
        segments = _segments(session, blob.id)
        if not segments:
            plan.problem = (BOOKLET_FAILED, "no segments")
            return plan

        params = job.params or {}
        plan.title = document.title or "مذكرة"
        plan.page_count = blob.page_count or 0
        plan.student = _student_name(session, job.student_profile_id)
        plan.segments = segments
        plan.chapters_en = {
            int(k): v for k, v in (params.get("chapters_en") or {}).items() if str(k).isdigit()
        }
        plan.brief = booklet_spec.normalize(params.get("brief") or {})
        plan.writer = str(params.get("writer") or "model_first")
        plan.questions_from_book = str(params.get("questions") or "") == "from_book"
        plan.rebuild = bool(params.get("rebuild"))
        plan.page_budget = job.page_budget
        # Chapters already written are kept in result.chapters, so a quota wall,
        # a crash or a redeploy resumes the booklet instead of paying for the
        # same chapters twice. Chapters that exist as their own rows count too:
        # a student who built chapter three yesterday must not pay for it again
        # when he asks for the whole book today.
        plan.drafts = (job.result or {}).get("drafts") or {}
        plan.finished = _finished_chapters(session, job)
        seen = {c.get("n") for c in plan.finished}
        plan.already = plan.finished + [
            c for c in ((job.result or {}).get("chapters") or []) if c.get("n") not in seen
        ]
        return plan


def run_one() -> bool:
    """Build one booklet. Returns False when the queue was empty."""
    # every poll, so a job orphaned by a restart is retryable within one tick
    reap_stale()
    job = claim()
    if job is None:
        return False

    job_id = job.id
    print(f"booklet job {job_id} claimed chapter={job.chapter_n} attempts={job.attempts}",
          flush=True)
    try:
        _build(job_id)
    except JobCancelled:
        print(f"booklet job {job_id} cancelled by the operator", flush=True)
    except Exception as exc:  # noqa: BLE001 - a worker must never die on one book
        # Print before anything else touches the database: if the reason this
        # blew up is a dead connection, the traceback is the only thing that
        # will reach the log.
        traceback.print_exc()
        print(f"booklet job {job_id} crashed: {type(exc).__name__}: {exc}", flush=True)
        try:
            _fail_or_requeue(job_id, exc)
        except Exception:
            traceback.print_exc()
    return True


def _build(job_id: uuid.UUID) -> None:
    plan = _load(job_id)
    if plan is None:
        return
    if plan.problem is not None:
        _fail(job_id, *plan.problem)
        return

    # Imported late: the engine is heavy, and a worker that starts fast answers
    # an empty queue fast.
    from final_engine import booklet_agent, booklet_render, llm  # noqa: F401

    if not llm.configured():
        _fail(job_id, NO_MODEL, "llm not configured")
        return

    deadline = deadline_seconds()
    print(f"booklet job {job_id} chapter={plan.chapter_n} provider={llm.provider_label()} "
          f"deadline_before={llm.remaining()} deadline_seconds={deadline} "
          f"neurons_today={llm.neurons_spent()} chain={llm.describe_chain()}", flush=True)

    if plan.chapter_n is None:
        # A whole book: how many chapters are planned, and what each may spend in
        # pages — once, before the first chapter is charged. The shelf reads these
        # while the booklet is still being written, and the budget is what the
        # writer fills toward. Both come from the engine's own plan.
        spans = booklet_agent.resolve_chapter_spans(plan.segments, title_ar=plan.title)
        chapters = max(1, len(spans))
        pages_total = int(plan.brief.get("pages") or 0)
        record_plan(
            job_id,
            chapters_planned=chapters,
            page_budget=max(1, pages_total // chapters) if pages_total else None,
        )

    _progress(job_id, stage="building", pct=15)
    llm.start_calls()
    llm.start_deadline(deadline)
    # every model call, and every attempt through the provider ladder, touches
    # this row: no stage can forget to beat, because the beat is in the transport
    llm.set_heartbeat(lambda: _touch(job_id))
    started_build = time.time()
    try:
        # No session is open from here to the end of the render. That is the
        # point: a minute of model work must not hold a connection.
        llm.budget_guard()
        model = booklet_agent.build_booklet(
            plan.segments,
            brief=plan.brief,
            title_ar=plan.title,
            student=plan.student,
            source_pages=plan.page_count,
            chapters_en=plan.chapters_en,
            existing=[] if plan.rebuild else plan.already,
            chapters=[plan.chapter_n] if plan.chapter_n else None,
            on_chapter=lambda chapter: _keep_chapters(job_id, plan.already + [chapter]),
            drafts=plan.drafts,
            on_draft=lambda n, draft: _keep_draft(job_id, n, draft),
            on_progress=lambda stage, pct: _progress(job_id, stage=stage, pct=pct),
            writer=plan.writer,
            page_budget=plan.page_budget,
            questions_from_book=plan.questions_from_book,
        )
    except booklet_agent.NoSuchChapter as exc:
        # The book has chapters and not this one. The student gets the list.
        _fail(job_id, str(exc), traceback.format_exc())
        return
    except booklet_agent.NothingToShip as exc:
        # Everything was written and everything was dropped by the verifier.
        # The student gets a sentence; the operator gets what was dropped and
        # what the model calls cost, which is the whole diagnosis.
        _fail(
            job_id,
            str(exc),
            _detail_json(
                {"dropped": getattr(exc, "dropped", []), "calls": _calls_today()},
            ),
        )
        return
    except llm.LLMBudgetExhausted as exc:
        # The pool is dry. The work already done is kept, and the resume path is
        # proven, so failing the student's request throws away something we can
        # finish: park it instead, with the moment the pool comes back, and cap
        # the waits so a job that will never run again stops waiting.
        _park(job_id, exc)
        return
    except llm.LLMError as exc:
        # Every model in the chain failed, or the deadline ran out. The student
        # gets a sentence; the operator gets the attempts and the time they
        # took, so "cloudflare:@cf/qwen/qwen3.8-27b 429" is in the row and not
        # only in the logs.
        took = round(time.time() - started_build, 1)
        _fail(job_id, MODEL_UNAVAILABLE, f"{exc} | {took}s of {deadline}s")
        return
    finally:
        llm.clear_heartbeat()
        llm.clear_deadline()

    # A rebuild was asked to write, so writing nothing is a failure and not a
    # cheap run. Twice tonight a regenerated booklet came back with the old
    # chapter, the old questions and zero model calls, and reported success: a
    # green job that did nothing is worse than a red one, because a red one sends
    # somebody to look.
    if plan.rebuild and int(((model.get("verification") or {}).get("chapters")) or 0) == 0:
        _fail(
            job_id,
            "المذكرة اتطلبت من الأول، بس مفيش فصل اتكتب في التشغيل ده. جرّب تاني.",
            "rebuild wrote no chapter: the model returned nothing new",
        )
        return

    _progress(job_id, stage="rendering", pct=85)

    # to_pdf_balanced picks the engine from configuration and re-renders once if
    # a page came back mostly empty. The old direct to_pdf() call was Chrome-only,
    # which on a 512 MB container is a render that cannot run.
    try:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = os.path.join(tmp, "booklet.pdf")
            printable = model
            if plan.chapter_n is not None:
                printable = {**model, "scope": "chapter"}
            if printable.get("writer") == "extraction_first":
                # One renderer. The block writer's chapters are adapted into the
                # shape the prose renderer reads, so the layout, the citation
                # rule, the footer and the fill balancing are the same code for
                # both writers: two renderers meant fixing every defect twice.
                from final_engine import booklet_blocks

                printable = {
                    **printable,
                    "chapters": [
                        booklet_blocks.to_prose_chapter(c)
                        for c in (printable.get("chapters") or [])
                    ],
                }
            rendered = booklet_render.to_pdf_balanced(
                printable,
                pdf_path,
                # the row moves while the render works, so "no progress in
                # fifteen minutes" keeps meaning what it says
                on_progress=lambda stage, pct: _progress(job_id, stage=stage, pct=pct),
            )
            data = open(pdf_path, "rb").read()
    except booklet_render.LayoutOutOfBounds as exc:
        # The chapter passed and the page did not. The store's gate reads the
        # chapter and cannot see a clipped card or a table past the margin, so
        # this is the half that can: a booklet that renders out of bounds is not
        # stored, not cached, and not served to the next student of this book.
        # The chapters are checkpointed, so a retry resumes rather than re-buys.
        _fail(
            job_id,
            BOUNDS_FAILED,
            _detail_json({"render": exc.verdict, "bounds": exc.violations[:20]}),
            code="bounds",
        )
        return
    except RuntimeError as exc:
        if "no Chrome" in str(exc) or "weasyprint is not installed" in str(exc):
            _fail(job_id, NO_ENGINE, str(exc))
            return
        raise

    _progress(job_id, stage="storing", pct=90)
    sha = storage.sha256_of(data)
    key = storage.save_bytes(data, sha, ".pdf")

    # A finished whole book leaves a row per chapter behind, so a later request
    # for one chapter is a lookup and not a rebuild. Rendered here, outside any
    # session, for the same reason the model work is.
    copies = _render_chapter_copies(model, plan.finished) if plan.chapter_n is None else []

    _finish(plan, model, data, sha, key, rendered, copies)


def _finish(plan: _Plan, model: dict, data: bytes, sha: str, key: str,
            rendered: dict, copies: list[dict]) -> None:
    pages = _pdf_pages(data)
    chapters = [c for c in (model.get("chapters") or []) if isinstance(c, dict)]
    result = {
        "pages": pages,
        "byte_size": len(data),
        # A done job is not a failed one. Without this the detail of a previous
        # attempt stays on the row - a done job whose ops detail still read
        # «questions[7] سؤال مكرر» with severity block, from the run before.
        "error_detail": None,
        "sha256": sha,
        "totals": model.get("totals"),
        "verification": model.get("verification"),
        "render_engine": rendered.get("engine"),
        # both halves of the admission decision, on the row: the chapter passed
        # its gate (a booklet with nothing in it never reaches here) and the
        # render passed its bounds check, or this row would not say done
        "bounds": rendered.get("bounds"),
        "page_fills": rendered.get("fills"),
        "gap_mm": rendered.get("gap_mm"),
        "models": sorted({c.get("model") for c in chapters if c.get("model")}),
        # The call log belongs on the row of a finished job too. A job that
        # succeeded is exactly when somebody asks what it cost.
        "calls": _calls_today(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if chapters:
        # `chapters` is what a retry resumes from and what the ops route shows as
        # draft_text; `chapter` is what the app reads for a one-chapter booklet.
        # Both, because the app and the operator look at different keys.
        result["chapters"] = chapters
    if plan.chapter_n is not None and chapters:
        result["chapter"] = chapters[0]
    with _session() as session:
        job = session.scalar(select(BookletJob).where(BookletJob.id == plan.job_id))
        if job is None:
            print(f"booklet job {plan.job_id} finished but its row is gone", flush=True)
            return
        job.pdf_sha256 = sha
        job.pdf_storage_key = key
        job.pdf_byte_size = len(data)
        job.pages = pages
        job.status = "done"
        job.stage = "done"
        job.progress_pct = 100
        job.error = None
        # Merged, not replaced. The chapter checkpoints written while the build
        # was running are the only copy of the text if this job is asked for its
        # chapter later, and replacing the column here is how a finished chapter
        # came back as «this job has no chapter content stored».
        job.result = {**(job.result or {}), **result}
        if copies:
            document = session.scalar(select(Document).where(Document.id == plan.document_id))
            if document is not None:
                _write_chapter_rows(session, job, document, copies)
        session.commit()
    print(f"booklet job {plan.job_id} done pages={pages} engine={rendered.get('engine')} "
          f"neurons_today={_neurons_today()}", flush=True)


def _neurons_today() -> int:
    try:
        from final_engine import llm

        return llm.neurons_spent()
    except Exception:
        return 0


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


def _render_chapter_copies(model: dict, finished: list[dict]) -> list[dict]:
    """One PDF per chapter the whole-book job just produced. No session open.

    Rendering a hundred chapters inside a database transaction is the same
    defect as the model call inside one, only slower.
    """
    from final_engine import booklet_render

    have = {c.get("n") for c in finished}
    out = []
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
        out.append(
            {
                "n": n,
                "chapter": chapter,
                "sha": sha,
                "key": storage.save_bytes(data, sha, ".pdf"),
                "pages": _pdf_pages(data),
                "bytes": len(data),
            }
        )
    return out


def _write_chapter_rows(session: Session, job: BookletJob, document: Document,
                        copies: list[dict]) -> None:
    """Write a done row per chapter the whole-book job just produced.

    The row carries the chapter's own JSON and its own PDF, because that is what
    a later single-chapter request reads. A chapter that already had a row is
    left alone: it was used as input, not rebuilt.
    """
    for copy in copies:
        n = copy["n"]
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
        row.pdf_sha256 = copy["sha"]
        row.pdf_storage_key = copy["key"]
        row.pdf_byte_size = copy["bytes"]
        row.pages = copy["pages"]
        row.result = {"chapter": copy["chapter"], "pages": copy["pages"],
                      "from_whole_book": True}


def _keep_chapter_rows(session: Session, job: BookletJob, document: Document,
                       model: dict, finished: list[dict] | None = None) -> None:
    """Render and write the per-chapter rows in one call, for callers that have
    a session already (the worker's own path renders outside one instead)."""
    _write_chapter_rows(session, job, document, _render_chapter_copies(model, finished or []))


def _pdf_pages(data: bytes) -> int:
    import pymupdf

    return pymupdf.open(stream=data, filetype="pdf").page_count


# A job whose progress row has not moved in this long is wedged, not working.
# Tonight a whole-book job sat at 42% for three hours and every status read said
# `running`: the most expensive kind of wrong answer, because it looks like work
# and it blocks the worker. The build deadline is 20 minutes, so 15 minutes of
# silence is already past it.
# Back on. It was switched off for one night because a job could sit with a
# motionless row while genuinely working - and the cause turned out to be an
# infinite loop in the planner, not a slow call: four kills, four genuinely
# wedged jobs. A log that stops in the middle of a sequence is the signature of a
# spin, and the watchdog was right every time.
STALL_SECONDS = int(os.environ.get("FINAL_BOOKLET_STALL_SECONDS", "900"))

# The claim guard needs a real window even while the watchdog is off: "another
# job is running and moved recently" is what keeps one job at a time.
CLAIM_GUARD_SECONDS = STALL_SECONDS if STALL_SECONDS > 0 else 900


def fail_stalled(*, seconds: int | None = None) -> int:
    """Fail jobs whose row has not advanced. Returns how many were failed."""
    limit = STALL_SECONDS if seconds is None else seconds
    if limit <= 0:
        # off: see STALL_SECONDS
        return 0
    with _session() as session:
        rows = session.execute(
            text(
                "UPDATE booklet_jobs SET status = 'failed', stage = 'failed', "
                "error = :msg, updated_at = now() "
                "WHERE status = 'running' "
                "AND updated_at < now() - CAST(:secs || ' seconds' AS interval) "
                "RETURNING id"
            ),
            {"msg": STALLED, "secs": int(limit)},
        ).all()
        session.commit()
    for row in rows:
        print(f"booklet job {row[0]} failed: no progress for {limit}s", flush=True)
    return len(rows)


def start_watchdog(interval_seconds: int = 60) -> "threading.Thread":
    """Fail stalled jobs from a thread that cannot itself be the stalled one.

    The reaper runs at the top of the worker loop, so a job that wedges the worker
    also wedges the thing that would have noticed it. This is a second thread for
    exactly that reason.
    """
    import threading

    if STALL_SECONDS <= 0:
        print("booklet watchdog is off (FINAL_BOOKLET_STALL_SECONDS=0)", flush=True)
        thread = threading.Thread(target=lambda: None, name="booklet-watchdog-off", daemon=True)
        thread.start()
        return thread

    def _loop() -> None:
        while True:
            try:
                fail_stalled()
            except Exception:  # a watchdog that dies is not a watchdog
                traceback.print_exc()
            time.sleep(interval_seconds)

    thread = threading.Thread(target=_loop, name="booklet-watchdog", daemon=True)
    thread.start()
    return thread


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
        print(f"booklet models: {_llm.provider_label()}", flush=True)
    except Exception as exc:  # a missing key is not fatal here; the job says so
        print(f"model config: {exc}", flush=True)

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
    start_watchdog()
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
