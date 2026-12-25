"""A job that stops moving fails itself instead of looking like work.

A whole-book job sat at 42% for three hours and every status read said `running`:
the most expensive kind of wrong answer, because it looks like work and it blocks
the worker. The reaper runs at the top of the worker loop, so it cannot notice a
job that has wedged the worker - the watchdog is a second thread for exactly that.
"""

from __future__ import annotations

from sqlalchemy import text

from app.jobs import booklet_worker


def _job(db, document_id, profile_id, *, chapter_n, status="running", age_minutes=0):
    # one whole-book job per document is a unique constraint, so the two rows in
    # this test are chapters of the same book
    return db.execute(
        text(
            "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id, status,"
            " stage, progress_pct, updated_at) VALUES (:d, :c, :p, :s, 'writing', 42,"
            " now() - CAST(:age || ' minutes' AS interval)) RETURNING id"
        ),
        {"d": document_id, "c": chapter_n, "p": profile_id, "s": status, "age": age_minutes},
    ).scalar_one()


def _setup(client, db, email):
    from pathlib import Path

    from tests.conftest import signup

    fixture = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"
    res = signup(client, email=email)
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    res = client.put(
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
    assert res.status_code in (200, 201), res.text
    res = client.post(
        "/v1/library/documents",
        files={"file": ("كتاب.pdf", fixture.read_bytes() + b"\n% stall", "application/pdf")},
        data={"kind": "textbook", "title": "كتاب"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    document_id = res.json()["document_id"]
    profile_id = db.execute(
        text("SELECT student_profile_id FROM documents WHERE id = :d"), {"d": document_id}
    ).scalar_one()
    return document_id, profile_id


def test_a_job_with_no_progress_for_fifteen_minutes_fails_with_a_reason(client, db):
    document_id, profile_id = _setup(client, db, "stalled@example.com")
    stale = _job(db, document_id, profile_id, chapter_n=1, age_minutes=30)
    fresh = _job(db, document_id, profile_id, chapter_n=2, age_minutes=2)
    db.commit()

    # the rule is asked for explicitly: the watchdog ships switched off while the
    # progress write is being fixed, and this test is about the rule, not the switch
    assert booklet_worker.fail_stalled(seconds=900) == 1

    status, error = db.execute(
        text("SELECT status, error FROM booklet_jobs WHERE id = :i"), {"i": stale}
    ).one()
    assert status == "failed"
    assert "وقفت" in error
    still_running = db.execute(
        text("SELECT status FROM booklet_jobs WHERE id = :i"), {"i": fresh}
    ).scalar_one()
    assert still_running == "running"


def test_only_one_job_runs_at_a_time_across_worker_processes(client, db, monkeypatch):
    """Two instances each claimed a job and rendered at once on a 512MB box.

    Memory is the scarce resource here, not tokens, and the failure it produces
    is a render that sits at 85% for minutes. A row that has stopped moving does
    not hold the queue: the watchdog fails it within STALL_SECONDS, so a wedged
    job cannot block the next student.
    """
    from app.core.db import _session_factory

    document_id, profile_id = _setup(client, db, "one-at-a-time@example.com")
    queued = _job(db, document_id, profile_id, chapter_n=1, status="queued")
    _job(db, document_id, profile_id, chapter_n=2, status="queued")
    running = _job(db, document_id, profile_id, chapter_n=3, age_minutes=1)
    db.commit()

    monkeypatch.setattr(booklet_worker, "_session", _session_factory())
    assert booklet_worker.claim() is None, "a fresh running job must hold the queue"

    # the same row, now stale: it stops holding the queue
    db.execute(
        text("UPDATE booklet_jobs SET updated_at = now() - interval '30 minutes' WHERE id = :i"),
        {"i": running},
    )
    db.commit()
    claimed = booklet_worker.claim()
    assert claimed is not None and claimed.id == queued


def test_the_heartbeat_never_blocks_the_call_path(monkeypatch):
    """A heartbeat that can block the thing it is watching is worse than none.

    The first `_touch` opened a session on the model-call path, and a job stopped
    dead after two successful calls with no error: a write waiting on a pooler
    that had closed its connection is minutes of silence, and it was inside the
    beat. So the beat throttles itself and hands the write to a daemon thread.
    """
    import time as _time

    import app.jobs.booklet_worker as worker

    writes = {"n": 0}
    monkeypatch.setattr(worker, "_touch_now", lambda job_id: writes.__setitem__("n", writes["n"] + 1))
    monkeypatch.setattr(worker, "TOUCH_SECONDS", 0.05)
    worker._LAST_TOUCH.clear()

    job_id = __import__("uuid").uuid4()
    started = _time.time()
    for _ in range(5):
        worker._touch(job_id)
    assert _time.time() - started < 0.05, "the beat must not wait on the write"

    _time.sleep(0.3)  # the daemon threads land
    assert writes["n"] == 1, writes  # throttled: five beats, one write
