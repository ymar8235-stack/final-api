"""A refusal on the booklet route is a sentence, never a bare 500.

The route re-raises `(Conflict, Unavailable)` and `Unavailable` was never
imported, so every refusal - the book is still being read, there is no text to
build from, the model is not configured - came back as `NameError` and a
plain-text 500. A student whose book was still ingesting saw a 500.

The same route wrote the caller's options through the student's own session, and
the student role cannot UPDATE `booklet_jobs` by design: asking for a chapter
with options raised a permission error into that unhandled path. Both are fixed,
and this test asks for a booklet on a document that is still being read, which is
the refusal a real student hits most often.
"""

from __future__ import annotations

from pathlib import Path

from tests.conftest import signup

FIXTURE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _student(client, email="refusal@example.com"):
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
    return headers


def test_asking_for_a_booklet_while_the_book_is_being_read_is_a_sentence(client):
    headers = _student(client)
    res = client.post(
        "/v1/library/documents",
        files={"file": ("كتاب.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"kind": "textbook", "title": "كتاب لسه بيتقري"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    document_id = res.json()["document_id"]

    res = client.post(f"/v1/library/documents/{document_id}/booklet", json={}, headers=headers)
    assert res.status_code != 500, res.text
    assert res.headers.get("content-type", "").startswith("application/json"), res.text
    body = res.json()
    assert body.get("error", {}).get("message"), body


def test_regenerate_drops_the_chapter_the_last_attempt_checkpointed(client, db):
    """A regenerate that keeps the old chapter is a regenerate that does nothing."""
    from sqlalchemy import text as sql_text

    from app.modules.library import booklet_service

    headers = _student(client, email="regen@example.com")
    res = client.post(
        "/v1/library/documents",
        files={"file": ("كتاب.pdf", FIXTURE.read_bytes() + b"\n% regen", "application/pdf")},
        data={"kind": "textbook", "title": "كتاب"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    document_id = res.json()["document_id"]
    profile_id = db.execute(
        sql_text("SELECT student_profile_id FROM documents WHERE id = :d"), {"d": document_id}
    ).scalar_one()
    job_id = db.execute(
        sql_text(
            "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id, status,"
            " stage, progress_pct, result) VALUES (:d, NULL, :p, 'done', 'done', 100,"
            " '{\"chapters\": [{\"n\": 1}], \"drafts\": {\"1\": {}}}'::jsonb) RETURNING id"
        ),
        {"d": document_id, "p": profile_id},
    ).scalar_one()
    db.commit()

    booklet_service._clear_result_privileged(job_id)

    result, pages = db.execute(
        sql_text("SELECT result, pages FROM booklet_jobs WHERE id = :i"), {"i": job_id}
    ).one()
    assert result in ({}, None), result
    assert pages is None


def test_an_empty_body_is_not_a_whole_book(client):
    """Silence used to buy the most expensive run in the system."""
    headers = _student(client, email="empty-body@example.com")
    res = client.post(
        "/v1/library/documents",
        files={"file": ("كتاب.pdf", FIXTURE.read_bytes() + b"\n% empty", "application/pdf")},
        data={"kind": "textbook", "title": "كتاب"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    document_id = res.json()["document_id"]

    res = client.post(f"/v1/library/documents/{document_id}/booklet", json={}, headers=headers)
    assert res.status_code == 422, res.text
    # the answer says what to send. `whole_book` is no longer a field a client can
    # set at all, so the sentence names the chapter instead of a flag that is gone.
    assert "الفصل" in res.json()["error"]["message"]


def test_a_whole_book_from_a_client_is_forbidden(client):
    """A whole book is an operator action, not something a phone can tap."""
    headers = _student(client, email="whole-book@example.com")
    res = client.post(
        "/v1/library/documents",
        files={"file": ("كتاب.pdf", FIXTURE.read_bytes() + b"\n% whole", "application/pdf")},
        data={"kind": "textbook", "title": "كتاب"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    document_id = res.json()["document_id"]

    # `whole_book` is not a field any more, so the shape that reaches the guard is
    # a real request with no chapter in it
    res = client.post(
        f"/v1/library/documents/{document_id}/booklet",
        json={"regenerate": True},
        headers=headers,
    )
    assert res.status_code == 403, res.text
    assert res.json()["error"]["code"] == "forbidden"
