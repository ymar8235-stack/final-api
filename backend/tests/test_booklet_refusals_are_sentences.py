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
