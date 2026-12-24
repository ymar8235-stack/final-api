"""A `running` ingest row whose worker died has to become retryable.

Without the reaper the row is a dead end: the claim skips it, so nothing ever
picks it up, and the student sees a book that never finishes. The reaper is the
only thing that turns a dead worker into a retry, so the tests are about which
rows it touches and, just as much, which it leaves alone.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from app.jobs import ingest_worker
from tests.conftest import signup

FIXTURE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _uploaded_job(client, db, email="reaper@example.com", title="كتاب للاستخراج"):
    res = signup(client, email=email)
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
    res = client.post(
        "/v1/library/documents",
        files={"file": (f"{title}.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"kind": "textbook", "title": title},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    return db.execute(
        text(
            "SELECT j.id, j.blob_id FROM content_jobs j WHERE j.stage = 'ingest'"
            " ORDER BY j.created_at DESC LIMIT 1"
        )
    ).one()


def _make_running(db, job_id, *, seconds_ago: int, attempts: int = 1, max_attempts: int = 2):
    db.execute(
        text(
            "UPDATE content_jobs SET status = 'running', attempts = :a, max_attempts = :m,"
            " claimed_at = now() - make_interval(secs => :s) WHERE id = :i"
        ),
        {"a": attempts, "m": max_attempts, "s": seconds_ago, "i": job_id},
    )
    db.commit()


def _state(db, job_id):
    return db.execute(
        text("SELECT status, attempts, error FROM content_jobs WHERE id = :i"), {"i": job_id}
    ).one()


def test_a_stale_running_job_goes_back_in_the_queue(client, db):
    job_id, _ = _uploaded_job(client, db)
    _make_running(db, job_id, seconds_ago=ingest_worker.reap_grace_seconds() + 30)

    assert ingest_worker.reap_stale(db, grace_seconds=ingest_worker.reap_grace_seconds()) == 1

    status, attempts, error = _state(db, job_id)
    assert status == "queued"
    assert attempts == 1, "the reaper must not refund an attempt"
    assert error is None


def test_a_fresh_running_job_is_left_alone(client, db):
    """The dangerous direction: a live job must never be stolen from its worker."""
    job_id, _ = _uploaded_job(client, db, email="reaper-fresh@example.com")
    _make_running(db, job_id, seconds_ago=5)

    assert ingest_worker.reap_stale(db, grace_seconds=ingest_worker.reap_grace_seconds()) == 0
    assert _state(db, job_id)[0] == "running"


def test_a_stale_job_out_of_attempts_fails_and_the_book_says_so(client, db):
    job_id, blob_id = _uploaded_job(client, db, email="reaper-failed@example.com")
    _make_running(db, job_id, seconds_ago=ingest_worker.reap_grace_seconds() + 30,
                  attempts=2, max_attempts=2)

    assert ingest_worker.reap_stale(db, grace_seconds=ingest_worker.reap_grace_seconds()) == 1

    status, _, error = _state(db, job_id)
    assert status == "failed"
    assert error, "a failed job has to carry a reason the student can read"

    blob_state = db.execute(
        text("SELECT extraction_state FROM document_blobs WHERE id = :b"), {"b": blob_id}
    ).scalar_one()
    document_status = db.execute(
        text("SELECT status FROM documents WHERE blob_id = :b"), {"b": blob_id}
    ).scalar_one()
    assert blob_state == "failed"
    assert document_status == "failed", (
        "the library would show a book that is still processing forever"
    )


def test_the_worker_reaps_before_it_claims(client, db):
    """A restart needs no manual step: the next poll frees the orphan itself."""
    job_id, _ = _uploaded_job(client, db, email="reaper-poll@example.com")
    _make_running(db, job_id, seconds_ago=ingest_worker.reap_grace_seconds() + 30)

    assert ingest_worker.run_once() is True
    assert _state(db, job_id)[0] in {"running", "done"}
