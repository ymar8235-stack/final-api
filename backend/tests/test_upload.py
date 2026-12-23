"""Upload -> ingest -> stored pages and segments.

This is the slice that replaces the 501: a real file goes in, a real PDF comes
out the other side as pages and segments, and every segment can be traced to a
page number.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from app.jobs import ingest_worker
from tests.conftest import signup

FIXTURE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _student_with_profile(client, email="uploader@example.com"):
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
    return headers, res.json()["user"]["id"]


def _upload(client, headers, path=FIXTURE, filename="sample_ar.pdf"):
    return client.post(
        "/v1/library/documents",
        files={"file": (filename, path.read_bytes(), "application/pdf")},
        data={"kind": "textbook", "title": "فيزياء - ملاحظات"},
        headers=headers,
    )


def _drain_worker(limit=5) -> int:
    done = 0
    for _ in range(limit):
        if not ingest_worker.run_once():
            break
        done += 1
    return done


def test_upload_queues_a_job_and_returns_202(client):
    headers, _ = _student_with_profile(client)
    res = _upload(client, headers)
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["job_id"] is not None
    assert body["status"] == "processing"
    assert body["deduplicated"] is False
    assert body["document_id"]


def test_worker_stores_pages_and_segments_with_page_numbers(client, db):
    headers, _ = _student_with_profile(client)
    upload = _upload(client, headers).json()
    document_id = upload["document_id"]

    assert _drain_worker() >= 1

    # The job finished.
    job = client.get(f"/v1/library/jobs/{upload['job_id']}", headers=headers).json()
    assert job["status"] == "done", job
    assert job["progress_pct"] == 100

    # The document is ready and knows its page count.
    document = client.get(f"/v1/library/documents/{document_id}", headers=headers).json()
    assert document["status"] == "ready"
    assert document["page_count"] == 2

    # Pages exist, 1-based, with the contract's fields.
    pages = db.execute(
        text(
            "SELECT page_number, method, mean_confidence, page_label FROM document_pages "
            "WHERE blob_id = :b ORDER BY page_number"
        ),
        {"b": document["blob_id"]},
    ).all()
    assert [p[0] for p in pages] == [1, 2]
    assert all(p[1] in ("text", "ocr", "native") for p in pages)

    # Every segment carries a page number. This is the invariant.
    segs = db.execute(
        text(
            "SELECT page_number, kind, confidence, external_id, page_label FROM segments "
            "WHERE blob_id = :b ORDER BY page_number, order_index"
        ),
        {"b": document["blob_id"]},
    ).all()
    assert len(segs) >= 5
    assert all(s[0] >= 1 for s in segs)
    assert all(s[3] and ":" in s[3] for s in segs)  # contract segment ids stored
    # page_label is allowed to be null; the fixture has no printed numbers.
    assert all(s[4] is None for s in segs)


def test_reading_a_page_returns_that_page(client, db):
    """The check that matters: page 2 returns page 2, not page 1 and not the book."""
    headers, _ = _student_with_profile(client)
    upload = _upload(client, headers).json()
    document_id = upload["document_id"]
    _drain_worker()

    page1 = client.get(f"/v1/library/documents/{document_id}/pages/1", headers=headers).json()
    page2 = client.get(f"/v1/library/documents/{document_id}/pages/2", headers=headers).json()
    assert page1["page_number"] == 1
    assert page2["page_number"] == 2
    assert page1["raw_text"] != page2["raw_text"]

    # And the stored text for page 2 is exactly the segments on page 2.
    expected = db.execute(
        text(
            "SELECT string_agg(text, E'\\n' ORDER BY order_index) FROM segments "
            "WHERE blob_id = :b AND page_number = 2"
        ),
        {
            "b": upload["document_id"]
            and client.get(f"/v1/library/documents/{document_id}", headers=headers).json()["blob_id"]
        },
    ).scalar()
    assert page2["raw_text"] == expected


def test_identical_bytes_are_deduplicated_across_students(client, db):
    """The free-tier payoff: same file, one blob, one extraction."""
    headers_a, _ = _student_with_profile(client, "a-upload@example.com")
    headers_b, _ = _student_with_profile(client, "b-upload@example.com")

    _upload(client, headers_a)
    _drain_worker()

    second = _upload(client, headers_b)
    assert second.status_code == 202, second.text
    body = second.json()
    assert body["deduplicated"] is True
    # Already extracted, so no new work is queued.
    assert body["job_id"] is None
    assert body["status"] == "ready"
    assert body["page_count"] == 2

    blobs = db.execute(text("SELECT count(*) FROM document_blobs")).scalar()
    assert blobs == 1
    documents = db.execute(text("SELECT count(*) FROM documents")).scalar()
    assert documents == 2


def test_same_student_cannot_add_the_same_file_twice(client):
    headers, _ = _student_with_profile(client)
    assert _upload(client, headers).status_code == 202
    again = _upload(client, headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "conflict"


def test_empty_upload_is_rejected(client):
    headers, _ = _student_with_profile(client)
    res = client.post(
        "/v1/library/documents",
        files={"file": ("empty.pdf", b"", "application/pdf")},
        headers=headers,
    )
    assert res.status_code == 422


def test_unknown_kind_is_rejected(client):
    headers, _ = _student_with_profile(client)
    res = client.post(
        "/v1/library/documents",
        files={"file": ("x.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"kind": "novel"},
        headers=headers,
    )
    assert res.status_code == 422


def test_upload_requires_a_profile(client):
    res = signup(client, email="noprofile@example.com")
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    assert _upload(client, headers).status_code == 404


def test_quality_block_reaches_the_client(client):
    headers, _ = _student_with_profile(client)
    upload = _upload(client, headers).json()
    _drain_worker()
    document = client.get(f"/v1/library/documents/{upload['document_id']}", headers=headers).json()
    q = document["quality"]
    assert q is not None
    assert q["level"] in ("ok", "degraded")
    assert isinstance(q["warnings"], list)
    # The fixture has no printed page numbers, so this must be reported.
    assert q["pages_without_page_label"] == 2
    assert any("رقم مطبوع" in w for w in q["warnings"])


def test_another_student_cannot_read_the_document_or_its_pages(client):
    headers_a, _ = _student_with_profile(client, "owner@example.com")
    headers_b, _ = _student_with_profile(client, "intruder@example.com")
    document_id = _upload(client, headers_a).json()["document_id"]
    _drain_worker()

    assert client.get(f"/v1/library/documents/{document_id}", headers=headers_b).status_code == 404
    assert client.get(f"/v1/library/documents/{document_id}/pages/1", headers=headers_b).status_code == 404


def test_job_from_another_student_is_not_visible(client):
    headers_a, _ = _student_with_profile(client, "jobowner@example.com")
    headers_b, _ = _student_with_profile(client, "jobother@example.com")
    job_id = _upload(client, headers_a).json()["job_id"]
    assert client.get(f"/v1/library/jobs/{job_id}", headers=headers_b).status_code == 404


def test_contract_drift_fails_at_the_boundary(client, db, monkeypatch):
    """A bad contract must not reach the database."""
    headers, _ = _student_with_profile(client)
    upload = _upload(client, headers).json()

    import ingest

    def broken(*args, **kwargs):
        return {"document": {}, "pages": [], "segments": [], "quality": {}}

    monkeypatch.setattr(ingest, "ingest_file", broken)
    ingest_worker.run_once()

    job = db.execute(
        text("SELECT status, error FROM content_jobs WHERE id = :id"), {"id": upload["job_id"]}
    ).one()
    assert job[0] == "failed"
    assert "schema" in job[1]

    blob = db.execute(text("SELECT extraction_state FROM document_blobs")).scalar()
    assert blob == "failed"
    # Nothing half-written.
    assert db.execute(text("SELECT count(*) FROM segments")).scalar() == 0
    assert db.execute(text("SELECT count(*) FROM document_pages")).scalar() == 0


def test_unreadable_input_fails_the_job_without_crashing(client, db):
    headers, _ = _student_with_profile(client)
    res = client.post(
        "/v1/library/documents",
        files={"file": ("notapdf.pdf", b"this is not a pdf at all", "application/pdf")},
        headers=headers,
    )
    assert res.status_code == 202
    ingest_worker.run_once()
    job = db.execute(text("SELECT status, error FROM content_jobs")).one()
    assert job[0] == "failed"
    assert job[1]


@pytest.mark.slow
def test_scanned_page_falls_back_to_tesseract(client, db, tmp_path):
    """A page with no text layer must go through OCR, on the Tesseract path.

    PaddleOCR is an optional extra and is not installed here, so engine="auto"
    resolves to Tesseract. This test makes that real rather than assumed: it
    builds an image-only PDF from the fixture and ingests it, which cannot
    succeed without the Arabic traineddata being present.
    """
    import pymupdf

    tessdata = Path(ingest_worker.settings.tessdata_dir)
    if not (tessdata / "ara.traineddata").exists():
        pytest.skip(
            f"Arabic OCR data missing at {tessdata}/ara.traineddata; "
            "run scripts/fetch_tessdata.sh to exercise the fallback"
        )

    scanned = tmp_path / "scanned.pdf"
    src = pymupdf.open(FIXTURE)
    out = pymupdf.open()
    pix = src[0].get_pixmap(dpi=150)
    page = out.new_page(width=src[0].rect.width, height=src[0].rect.height)
    page.insert_image(page.rect, pixmap=pix)
    out.save(scanned)
    out.close()
    src.close()

    # No text layer at all.
    assert pymupdf.open(scanned)[0].get_text().strip() == ""

    headers, _ = _student_with_profile(client, "scan@example.com")
    res = client.post(
        "/v1/library/documents",
        files={"file": ("scanned.pdf", scanned.read_bytes(), "application/pdf")},
        data={"kind": "lecture_notes"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    upload = res.json()
    ingest_worker.run_once()

    job = db.execute(
        text("SELECT status, error FROM content_jobs WHERE id = :id"), {"id": upload["job_id"]}
    ).one()
    assert job[0] == "done", job[1]

    method = db.execute(text("SELECT method FROM document_pages WHERE page_number = 1")).scalar()
    assert method == "ocr"

    # OCR produced something, and it went through the Arabic path.
    segs = db.execute(text("SELECT count(*) FROM segments WHERE page_number = 1")).scalar()
    assert segs >= 1
    engine = db.execute(text("SELECT extraction->>'engine' FROM document_blobs")).scalar()
    assert engine and "tesseract" in engine.lower()

    # And the honesty counters exist, because a scan is where they matter.
    q = db.execute(text("SELECT quality->>'numbers_dropped' FROM document_blobs")).scalar()
    assert q is not None
