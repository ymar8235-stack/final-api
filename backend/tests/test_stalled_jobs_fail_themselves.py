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

    assert booklet_worker.fail_stalled() == 1

    status, error = db.execute(
        text("SELECT status, error FROM booklet_jobs WHERE id = :i"), {"i": stale}
    ).one()
    assert status == "failed"
    assert "وقفت" in error
    still_running = db.execute(
        text("SELECT status FROM booklet_jobs WHERE id = :i"), {"i": fresh}
    ).scalar_one()
    assert still_running == "running"
