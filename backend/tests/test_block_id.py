"""block_id survives storage, and a null stays a null.

The engine groups evidence by paragraph on this field. A null that becomes an
empty string is worse than no field at all: every segment then shares one block,
so the whole document becomes a single paragraph and the evidence units the
engine assembles are useless. The OCR path is where nulls come from, so that is
what this checks.
"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import text

from app.jobs import ingest_worker
from app.modules.study import engine_pool
from tests.test_upload import _drain_worker, _student_with_profile, _upload

SAMPLE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _blob_id(client, headers, document_id) -> str:
    return client.get(f"/v1/library/documents/{document_id}", headers=headers).json()["blob_id"]


def _segments(client, headers, document_id, page_number=1):
    res = client.get(
        f"/v1/library/documents/{document_id}/pages/{page_number}/segments",
        headers=headers,
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_block_id_is_stored_and_reaches_the_engine(client, db):
    """A digital PDF gets real block ids, stored and passed through."""
    headers, _ = _student_with_profile(client, email="blocks@example.com")
    upload = _upload(client, headers, path=SAMPLE, filename="sample_ar.pdf").json()
    assert _drain_worker() >= 1

    blob_id = _blob_id(client, headers, upload["document_id"])
    stored = (
        db.execute(
            text("SELECT block_id FROM segments WHERE blob_id = :b AND block_id IS NOT NULL"),
            {"b": blob_id},
        )
        .scalars()
        .all()
    )
    assert stored, "the digital fixture should carry block ids"

    served = [s for s in _segments(client, headers, upload["document_id"]) if s["block_id"]]
    assert served, "block_id did not reach the API"

    # And the engine input file carries it, which is what assembly groups on.
    path = engine_pool.ensure_segments_file(db, __import__("uuid").UUID(blob_id))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(r.get("block_id") for r in rows), "block_id did not reach the engine input"
    assert all("block_id" in r for r in rows)


def test_null_block_id_round_trips_as_null(client, db, tmp_path):
    """A page the extractor had no block structure for stays null, never ""."""
    # The nulls this checks only come from the OCR path, and that path needs the
    # Arabic traineddata, which is downloaded rather than committed. Without it
    # the scanned fixture yields no segments and this fails for the wrong reason.
    tessdata = Path(ingest_worker.settings.tessdata_dir)
    if not (tessdata / "ara.traineddata").exists():
        pytest.skip(
            f"Arabic OCR data missing at {tessdata}/ara.traineddata; "
            "run scripts/fetch_tessdata.sh to exercise the OCR null-block path"
        )

    headers, _ = _student_with_profile(client, email="nullblocks@example.com")

    # An image-only page: the OCR path is the one that reports no block ids.
    scanned = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 120), "Chapter One", fontsize=14)
    pix = page.get_pixmap(dpi=150)
    img = tmp_path / "page.png"
    pix.save(img)
    out = pymupdf.open()
    p2 = out.new_page(width=595, height=842)
    p2.insert_image(p2.rect, filename=str(img))
    out.save(scanned)
    out.close()
    doc.close()
    assert pymupdf.open(scanned)[0].get_text().strip() == ""

    upload = _upload(client, headers, path=scanned, filename="scan.pdf").json()
    assert _drain_worker() >= 1

    blob_id = _blob_id(client, headers, upload["document_id"])
    stored = (
        db.execute(
            text("SELECT block_id FROM segments WHERE blob_id = :b"),
            {"b": blob_id},
        )
        .scalars()
        .all()
    )
    assert stored, "the scanned fixture produced no segments"
    assert all(v is None for v in stored), f"a null block_id became {stored!r}"

    served = _segments(client, headers, upload["document_id"])
    assert served
    assert all(s["block_id"] is None for s in served)

    path = engine_pool.ensure_segments_file(db, __import__("uuid").UUID(blob_id))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows
    assert all(r["block_id"] is None for r in rows), "null became non-null on the way to the engine"
