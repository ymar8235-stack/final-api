"""Two things ingest 0.1.2 added, and the reason each one exists.

A table row is stored with its column headers, so a ledger row reads correctly
on its own instead of arriving as a fragment of the row above it.

A dropped number carries the rectangle it was found in, because for numeric
content the student is shown the crop of the page rather than a number we are
not sure of. That rectangle has to survive storage and reach the client intact,
in PDF points, or the crop lands in the wrong place.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from sqlalchemy import text

from app.core.db import _session_factory
from app.jobs import ingest_worker
from app.modules.library.models import DocumentBlob
from ingest import ingest_file
from tests.test_upload import _drain_worker, _student_with_profile, _upload

TABLE_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "tables_ar.pdf"


def _segments(client, headers, document_id, page_number=1):
    res = client.get(
        f"/v1/library/documents/{document_id}/pages/{page_number}/segments",
        headers=headers,
    )
    assert res.status_code == 200, res.text
    return res.json()


def _table_contract() -> dict:
    return copy.deepcopy(ingest_file(str(TABLE_FIXTURE), document_id="tbl", tessdata_dir="tessdata"))


def test_table_row_round_trips_with_its_header_list(client, db):
    """A table row keeps its headers through storage and out to the client."""
    headers, _ = _student_with_profile(client, email="tables@example.com")
    upload = _upload(client, headers, path=TABLE_FIXTURE, filename="tables_ar.pdf").json()
    assert _drain_worker() >= 1

    rows = [s for s in _segments(client, headers, upload["document_id"]) if s["kind"] == "table_row"]
    assert rows, "the fixture has a drawn 3-column table; no table_row came back"

    for row in rows:
        table = row["table"]
        assert table is not None
        # The header list is the whole point: it is what makes a single row
        # readable without the row above it.
        assert isinstance(table["header"], list) and len(table["header"]) == 3
        assert all(isinstance(h, str) and h for h in table["header"])
        assert isinstance(table["cells"], list) and len(table["cells"]) == 3
        assert table["table_id"]
        assert table["row"] is not None
        # The headers are repeated in the row text, so a client that renders only
        # text still gets them.
        for header in table["header"]:
            assert header in row["text"]

    # Stored, not just rendered: the header list is in the database too, which is
    # what lets a citation carry it later without re-reading the PDF.
    stored = (
        db.execute(text("SELECT table_data FROM segments WHERE kind = 'table_row' ORDER BY order_index"))
        .scalars()
        .all()
    )
    assert stored, "no table_row rows in the database"
    for table_data in stored:
        assert len(table_data["header"]) == 3


def test_dropped_number_item_bbox_reaches_the_api(client, db):
    """A number we refused to place reaches the client with its rectangle.

    The contract here is real - it comes out of the vendored ingest engine on a
    real PDF - and the gap item is injected into it. That is deliberate, and it
    is the honest shape of this test: what is under test is that MY storage and
    MY API carry the rectangle through untouched, not that the engine drops a
    number on this particular file. The injected contract is validated against
    the shipped schema before it is stored, so it cannot be a shape the engine
    would never produce.
    """
    headers, _ = _student_with_profile(client, email="numbers@example.com")
    upload = _upload(client, headers, path=TABLE_FIXTURE, filename="tables_ar.pdf").json()
    assert _drain_worker() >= 1

    contract = _table_contract()

    # PDF points, origin top-left. The values are awkward on purpose: anything
    # that rounds, rescales, or converts to pixels will not reproduce them.
    bbox = [123.25, 456.5, 189.75, 470.125]
    contract["pages"][0]["gaps"].append(
        {
            "type": "numbers_dropped",
            "note": "رقم لم نستطع تحديد موضعه في السطر",
            "count": 1,
            "items": [{"text": "٤٠١", "bbox": bbox}],
        }
    )
    ingest_worker.validate_contract(contract)

    # The blob id, not the document id: the worker persists against the stored
    # bytes, so the document row points at them.
    blob_id = client.get(f"/v1/library/documents/{upload['document_id']}", headers=headers).json()["blob_id"]

    session = _session_factory()()
    try:
        blob = session.query(DocumentBlob).filter_by(id=blob_id).one()
        ingest_worker.persist_contract(session, blob, contract)
        session.commit()
    finally:
        session.close()

    page = client.get(f"/v1/library/documents/{upload['document_id']}/pages/1", headers=headers).json()
    gaps = [g for g in page["gaps"] if g["type"] == "numbers_dropped"]
    assert gaps, "the dropped-number gap did not survive storage"
    items = gaps[0]["items"]
    assert len(items) == 1
    assert items[0]["text"] == "٤٠١"
    assert items[0]["bbox"] == bbox

    # Crop rectangles are points on the page, and they reach the client.
    segments = _segments(client, headers, upload["document_id"])
    crops = [s["crop_bbox"] for s in segments if s["crop_bbox"] is not None]
    assert crops, "no crop_bbox reached the API"
    for crop in crops:
        assert len(crop) == 4
        assert all(isinstance(v, (int, float)) for v in crop)
        # A PDF page is measured in points, so nothing can sit past its extent.
        assert 0 <= crop[0] < crop[2] <= 2000
        assert 0 <= crop[1] < crop[3] <= 2000


def test_wide_table_is_surfaced_in_arabic(client, db):
    """A table too wide to split into rows is told to the student, in Arabic.

    The contract flags the segment and counts nothing, so the count is derived at
    persist time. The message has to be distinct from the generic "we could not
    read this table" line: here we did read it, we just could not give it rows.
    """
    headers, _ = _student_with_profile(client, email="wide@example.com")
    upload = _upload(client, headers, path=TABLE_FIXTURE, filename="tables_ar.pdf").json()
    assert _drain_worker() >= 1

    contract = _table_contract()
    for segment in contract["segments"]:
        if segment["kind"] == "table":
            segment["flags"] = ["table_over_segmented"]
            segment["table"] = {**segment["table"], "cols": 13, "parsed": False}
            break
    else:
        pytest.fail("the fixture produced no table segment")
    # Keep the contract's own counters consistent with the segments, the way the
    # engine would: the coarse table is no longer a parsed one.
    contract["quality"]["tables_parsed"] = 0
    contract["quality"]["tables_unparsed"] = 1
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
    assert any("عريض" in w for w in warnings), warnings
    assert document["quality"]["level"] == "degraded"


def test_reversed_table_cells_are_repaired(client, db):
    """Arabic table cells are stored in reading order, not letter-reversed.

    This is a regression guard on a defect that shipped in 0.1.2: cells came out
    of the PDF in visual order, the per-cell repair ran before normalization so
    its detector never fired, and a short cell like "أساسي" carries no signal on
    its own. 0.1.3 decides reversal once per table, after normalizing. If this
    test ever fails again, every Arabic table in the product is unreadable.
    """
    headers, _ = _student_with_profile(client, email="reversed@example.com")
    upload = _upload(client, headers, path=TABLE_FIXTURE, filename="tables_ar.pdf").json()
    assert _drain_worker() >= 1

    rows = {
        s["table"]["row"]: s
        for s in _segments(client, headers, upload["document_id"])
        if s["kind"] == "table_row"
    }
    assert rows, "no table rows came back"

    first = rows[1]
    assert first["table"]["header"] == ["المصطلح", "التكرار", "المستوى"]
    assert first["table"]["cells"] == ["اللغة", "11", "أساسي"]
    assert first["text"] == "المصطلح: اللغة | التكرار: 11 | المستوى: أساسي"
