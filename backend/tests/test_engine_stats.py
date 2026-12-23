"""The engine's silent exclusions reach the student.

The engine drops mirrored text while assembling evidence. That is deliberate: a
backwards quote is worse than no quote. But a student whose book is 3.8 percent
mirrored is getting fewer answers than their book contains, and nothing in the
answer object says so. These counters are the explanation, and they must arrive
in the quality block in plain Arabic.
"""

from __future__ import annotations

from pathlib import Path

from app.modules.library import quality
from tests.test_upload import _drain_worker, _student_with_profile, _upload

SAMPLE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def test_ingest_records_engine_stats(client, db):
    """Ingest stores the engine's counters, not just its own."""
    headers, _ = _student_with_profile(client, email="stats@example.com")
    upload = _upload(client, headers, path=SAMPLE, filename="sample_ar.pdf").json()
    assert _drain_worker() >= 1

    body = client.get(f"/v1/library/documents/{upload['document_id']}", headers=headers).json()
    assert body["status"] == "ready"

    # The counters live in the stored quality block, which is what the client
    # reads. Checked through the API so a broken adapter cannot hide.
    from sqlalchemy import text

    blob_id = body["blob_id"]
    stored = db.execute(text("SELECT quality FROM document_blobs WHERE id = :b"), {"b": blob_id}).scalar_one()
    stats = stored.get("engine_stats")
    assert stats, "ingest did not record the engine's counters"
    for key in (
        "segments_in",
        "units",
        "excluded_mirrored_segments",
        "excluded_mirrored_units",
        "dropped_empty_segments",
    ):
        assert isinstance(stats[key], int), f"{key} is not an integer"
    assert stats["segments_in"] > 0
    assert stats["units"] > 0
    assert stats["assembly"] in ("block_id", "geometry", "off")

    # And the note is present exactly when there is something to report.
    warnings = body["quality"]["warnings"]
    said_dropped = any("مقروء بالمقلوب" in w for w in warnings)
    said_unquotable = any("مش هقتبس منه" in w for w in warnings)
    assert said_dropped == (stats["excluded_mirrored_segments"] > 0)
    assert said_unquotable == (stats["excluded_mirrored_units"] > 0)


def test_both_exclusion_populations_are_explained_separately():
    """A dropped segment and an unquotable unit cost the student different things."""
    warnings = quality.warnings_for(
        {"engine_stats": {"excluded_mirrored_segments": 123, "excluded_mirrored_units": 58}}
    )
    assert len(warnings) == 2
    assert "123" in warnings[0] and "مقروء بالمقلوب" in warnings[0]
    assert "58" in warnings[1] and "مش هقتبس منه" in warnings[1]

    assert quality.warnings_for({"engine_stats": {}}) == []
    # Fewer answers is not the same as untrustworthy text, so the level stays.
    assert quality.level_for({"engine_stats": {"excluded_mirrored_segments": 5}}) == "ok"
