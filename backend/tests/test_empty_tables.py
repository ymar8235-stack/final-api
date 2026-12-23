"""A table the detector invented must not be stored.

Found on a real scanned Arabic book (Sibawayh, Bulaq edition, 510 pages, no text
layer): the table detector fired on noise and returned eleven rows of empty cells
with `parsed: true`, text `" |  | "` repeated. Stored, that is a citation that
quotes nothing, and it is long enough for retrieval to match it.
"""

from __future__ import annotations

import copy
from pathlib import Path

from app.core.db import _session_factory
from app.jobs import ingest_worker
from app.modules.library.models import DocumentBlob
from tests.test_tables_and_crops import _table_contract
from tests.test_upload import _drain_worker, _student_with_profile, _upload

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "tables_ar.pdf"


def test_a_table_with_no_words_is_dropped(client, db):
    headers, _ = _student_with_profile(client, email="emptytable@example.com")
    upload = _upload(client, headers, path=FIXTURE, filename="tables_ar.pdf").json()
    assert _drain_worker() >= 1

    contract = copy.deepcopy(_table_contract())
    # Exactly the shape the real book produced.
    contract["segments"].append(
        {
            "id": "tbl:p0001:s099",
            "document_id": "tbl",
            "page": 1,
            "page_label": None,
            "kind": "table",
            "text": " |  | \n |  | \n |  | <>",
            "confidence": 0.01,
            "bbox": [10.0, 10.0, 100.0, 100.0],
            "reading_order": 99,
            "chapter": None,
            "section": None,
            "section_title": None,
            "flags": ["low_confidence"],
            "source": {"method": "ocr"},
            "unreadable": False,
            "crop_bbox": [10.0, 10.0, 100.0, 100.0],
            "table": {
                "table_id": "p0001t9",
                "row": None,
                "header": None,
                "rows": 3,
                "cols": 3,
                "cells": [["", "", ""], ["", "", ""], ["", "", "<>"]],
                "parsed": True,
            },
            "section_level": None,
        }
    )
    ingest_worker.validate_contract(contract)

    blob_id = client.get(f"/v1/library/documents/{upload['document_id']}", headers=headers).json()["blob_id"]
    session = _session_factory()()
    try:
        blob = session.query(DocumentBlob).filter_by(id=blob_id).one()
        ingest_worker.persist_contract(session, blob, contract)
        session.commit()
    finally:
        session.close()

    document = client.get(f"/v1/library/documents/{upload['document_id']}", headers=headers).json()
    warnings = document["quality"]["warnings"]
    assert any("حرفًا واحدًا" in w for w in warnings), warnings

    from sqlalchemy import text

    stored = db.execute(
        text("SELECT count(*) FROM segments WHERE blob_id = :b AND text LIKE '%|  |%'"),
        {"b": blob_id},
    ).scalar_one()
    assert stored == 0, "the invented table was stored anyway"


def test_a_real_table_with_words_is_kept(client, db):
    """The guard must not eat tables that do have content."""
    from sqlalchemy import text

    headers, _ = _student_with_profile(client, email="realtable@example.com")
    upload = _upload(client, headers, path=FIXTURE, filename="tables_ar.pdf").json()
    assert _drain_worker() >= 1

    blob_id = client.get(f"/v1/library/documents/{upload['document_id']}", headers=headers).json()["blob_id"]
    kept = db.execute(
        text("SELECT count(*) FROM segments WHERE blob_id = :b AND kind = 'table_row'"),
        {"b": blob_id},
    ).scalar_one()
    assert kept >= 3, "the fixture's real table rows should survive"
