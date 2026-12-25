"""A fill is a row, not a request.

The fill shipped synchronous inside its HTTP handler. It worked only because
uvicorn runs a `def` handler in a threadpool and the build survives the client
connection dropping: an accident of the framework, and a whole book never fits
inside a proxy window. These tests hold the three things the row buys us - the
route returns before the work starts, a second request joins the run already
going instead of paying twice, and a `running` row with an old heartbeat is
called dead instead of being waited on for ever.

The fourth is the one that cost a night: the fill must take the instance's
one-job-at-a-time lock, or a fill beside an ingest on 512MB is a 137 kill that
reads like a model failure in the logs.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.core.errors import NotFound
from app.jobs import booklet_fill_run as fill_run
from app.modules.library.models import BookletChapter, BookletFillJob
from app.modules.ops import router as ops_router


def _book(client, db) -> tuple[uuid.UUID, uuid.UUID]:
    """A document and its blob. The owner is only a foreign key: a fill has no reader."""
    from tests.conftest import signup

    res = signup(client, email="fill-owner@example.com")
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=headers,
    )
    profile_id = db.execute(
        text("SELECT id FROM student_profiles WHERE user_id = :u"),
        {"u": res.json()["user"]["id"]},
    ).scalar()
    assert profile_id is not None
    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('f', 64), 2048, 'application/pdf', 'fill.pdf') RETURNING id"
        )
    ).scalar()
    document_id = db.execute(
        text(
            "INSERT INTO documents (student_profile_id, blob_id, title) "
            "VALUES (:p, :b, 'كتاب') RETURNING id"
        ),
        {"p": profile_id, "b": blob_id},
    ).scalar()
    db.commit()
    return document_id, blob_id


def test_the_route_returns_the_row_before_the_work_starts(monkeypatch):
    seen: dict = {}

    def fake_start(document_id, *, tier="standard", max_chapters=None):
        seen["document_id"] = document_id
        seen["max_chapters"] = max_chapters
        return {"job_id": "job-1", "status": "queued", "written": [], "refused": []}

    monkeypatch.setattr(ops_router, "_authorised", lambda key: True)
    monkeypatch.setattr(fill_run, "start_fill", fake_start)

    document_id = uuid.uuid4()
    result = ops_router.fill_book(document_id, "key", 1)

    assert result["job_id"] == "job-1"
    assert seen == {"document_id": document_id, "max_chapters": 1}


def test_a_fill_without_the_key_is_a_404_not_a_403(monkeypatch):
    monkeypatch.setattr(ops_router, "_authorised", lambda key: False)
    with pytest.raises(NotFound):
        ops_router.fill_book(uuid.uuid4(), "", 1)
    with pytest.raises(NotFound):
        ops_router.fill_status(uuid.uuid4(), "")


def test_a_second_request_joins_the_live_fill_instead_of_paying_twice(client, db):
    document_id, blob_id = _book(client, db)
    db.add(
        BookletFillJob(
            document_id=document_id,
            blob_id=blob_id,
            tier="standard",
            status="running",
            max_chapters=1,
            heartbeat_at=datetime.now(timezone.utc),
        )
    )
    db.commit()

    result = fill_run.start_fill(document_id, max_chapters=1)

    assert result["joined_running_fill"] is True
    rows = db.execute(
        text("SELECT count(*) FROM booklet_fill_jobs WHERE document_id = :d"), {"d": document_id}
    ).scalar()
    assert rows == 1


def test_a_running_row_with_an_old_heartbeat_is_called_dead(client, db):
    document_id, blob_id = _book(client, db)
    job = BookletFillJob(
        document_id=document_id,
        blob_id=blob_id,
        tier="standard",
        status="running",
        heartbeat_at=datetime.now(timezone.utc) - timedelta(minutes=40),
    )
    db.add(job)
    db.commit()

    payload = fill_run.job_status(job.id)

    assert payload["stale"] is True
    assert payload["heartbeat_age_seconds"] >= 40 * 60


def test_the_fill_takes_the_one_job_at_a_time_lock(client, db, monkeypatch):
    document_id, blob_id = _book(client, db)
    job = BookletFillJob(document_id=document_id, blob_id=blob_id, status="queued")
    db.add(job)
    db.commit()

    held: list[bool] = []

    class Lock:
        def __enter__(self):
            held.append(True)

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(fill_run, "one_job_at_a_time", lambda: Lock())
    monkeypatch.setattr(fill_run, "fill_book", lambda *a, **k: {"written": [], "refused": [], "stopped": None})

    fill_run.run_fill_job(job.id)

    assert held == [True]
    db.expire_all()
    assert db.get(BookletFillJob, job.id).status == "done"


def test_a_written_chapter_is_one_the_store_can_serve(client, db):
    """The fill printed "stored 1 chapter" and the reader got the 404 sentence.

    A row written without a status takes the column default `queued`, and the
    store reads `done`: the chapter was in the table and unreachable, and the
    fill's own record called it written. This is the test that catches that
    class - write through the fill's path, read through the store's path.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from final_engine import booklet_prompts, booklet_store as store
    from app.modules.library import booklet_books
    from tests.test_booklet_store import BRIEF, _chapter

    document_id, blob_id = _book(client, db)
    row = store.entry(
        _chapter(),
        blob_id=blob_id,
        chapter_n=1,
        quality_tier="standard",
        prompt_version=booklet_prompts.PROMPT_VERSION,
        brief=BRIEF,
        render={"ok": True, "problems": []},
    )
    assert row["status"] == "done"
    row = {k: v for k, v in row.items() if k != "key"}
    db.execute(pg_insert(BookletChapter).values(**row))
    db.commit()

    served = booklet_books.stored(db, blob_id, 1, "standard")

    assert served["n"] == 1
