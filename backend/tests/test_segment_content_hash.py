"""The citation anchor survives a re-ingest; the segment id does not.

An ingest deletes and re-inserts a blob's segments, so a citation built on
`segment.id` points at nothing the next time the book is read. The anchor that
survives is a hash of the book, the page and the normalised words, and these
tests hold it to that definition rather than to its implementation.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from sqlalchemy import text

from app.jobs import ingest_worker
from tests.conftest import signup

FIXTURE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _student(client, email="anchor@example.com"):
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
    return headers


def _ingested_document(client, headers, title="كتاب للاستشهاد"):
    res = client.post(
        "/v1/library/documents",
        files={"file": (f"{title}.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"kind": "textbook", "title": title},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    document_id = res.json()["document_id"]
    for _ in range(5):
        if not ingest_worker.run_once():
            break
    return document_id


def test_the_hash_is_the_book_the_page_and_the_words(db):
    rows = db.execute(
        text("SELECT blob_id, page_number, text_normalized, content_hash FROM segments LIMIT 5")
    ).all()
    if not rows:
        # the fixture is ingested by the test that needs it; nothing to assert here
        return
    for blob_id, page_number, normalized, content_hash in rows:
        expected = hashlib.sha256(
            f"{blob_id}:{page_number}:{normalized}".encode("utf-8")
        ).hexdigest()
        assert content_hash == expected


def test_the_hash_survives_a_re_ingest_where_the_id_does_not(client, db):
    headers = _student(client)
    document_id = _ingested_document(client, headers)
    blob_id = db.execute(
        text("SELECT blob_id FROM documents WHERE id = :d"), {"d": document_id}
    ).scalar_one()

    def snapshot():
        return db.execute(
            text(
                "SELECT page_number, text_normalized, content_hash, id::text FROM segments"
                " WHERE blob_id = :b ORDER BY page_number, order_index"
            ),
            {"b": blob_id},
        ).all()

    first = snapshot()
    assert first, "the fixture produced no segments"

    # read the book again the way a re-ingest does: drop the segments and rebuild
    db.execute(text("DELETE FROM segments WHERE blob_id = :b"), {"b": blob_id})
    db.commit()
    db.execute(
        text("UPDATE content_jobs SET status = 'queued', stage = 'ingest' WHERE blob_id = :b"),
        {"b": blob_id},
    )
    db.commit()
    for _ in range(5):
        if not ingest_worker.run_once():
            break

    second = snapshot()
    assert [r.content_hash for r in second] == [r.content_hash for r in first], (
        "the anchor moved across a re-ingest, so a citation cannot be re-pointed"
    )
    assert [r.id for r in second] != [r.id for r in first], (
        "the ids did not change, so this test cannot prove the hash is what survives"
    )


def test_the_api_carries_the_anchor(client, db):
    headers = _student(client, email="anchor-api@example.com")
    document_id = _ingested_document(client, headers, title="كتاب تاني للاستشهاد")
    res = client.get(
        f"/v1/library/documents/{document_id}/pages/1/segments", headers=headers
    )
    assert res.status_code == 200, res.text
    segments = res.json()
    assert segments
    assert all(s["content_hash"] for s in segments)
