"""A real textbook's chapters come from its contents page, not from a regex.

The 148-page statistics book prints «الوحدة الأولى: الارتباط والانحدار» on a
contents page with dot leaders. `chapter_spans` only recognises headings shaped
«1: title», so it found nothing, the whole book became one chapter spanning
1-148, and the verifier then rejected real prose because its numbers fell
outside a chapter range that was wrong to begin with.
"""

from __future__ import annotations

from final_engine import booklet_agent


def _contents_segment(page: int, text: str, kind: str = "heading") -> dict:
    return {"page": page, "kind": kind, "text": text}


def test_the_contents_page_wins_over_a_regex_that_finds_nothing():
    segments = [
        _contents_segment(4, "الوحدة الأولى: الارتباط والانحدار"),
        _contents_segment(4, "٦ ˅˅˅˅˅˅˅˅˅˅", kind="paragraph"),
        _contents_segment(4, "الوحدة الثانية: مقاييس متقدمة في الاحصاء"),
        _contents_segment(4, "٣٠ ˅˅˅˅˅˅˅˅˅˅", kind="paragraph"),
        # the body repeats the first heading, which is what measures the offset
        _contents_segment(6, "الوحدة الأولى: الارتباط والانحدار"),
        _contents_segment(6, "مقدمة", kind="paragraph"),
        _contents_segment(30, "الوحدة الثانية: مقاييس متقدمة في الاحصاء"),
    ]
    spans = [
        {
            "n": c["n"],
            "title_ar": c["title_ar"],
            "page": c["page_start"],
            "page_end": c["page_end"],
        }
        for c in __import__("final_engine.booklet_extract", fromlist=["x"]).chapters_from_toc(
            segments, page_count=148
        )
    ]
    assert len(spans) == 2, spans
    assert spans[0]["n"] == 1 and spans[0]["page"] == 6
    assert spans[1]["n"] == 2 and spans[1]["page"] == 30
    assert spans[0]["page_end"] == 29
    assert hasattr(booklet_agent, "build_booklet")
