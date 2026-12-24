"""The extraction-first writer, driven through `build_booklet`.

`write_chapter_blocks` shipped with seven tests and no caller. This test goes in
the way the worker goes in, with `writer="extraction_first"`, and the model
stubbed: what it proves is the wiring and the shape of the chapter that comes
out, not the quality of a model's Arabic.
"""

from __future__ import annotations

from final_engine import booklet_agent
from final_engine import booklet_blocks
from final_engine import booklet_render_blocks


BODY = (
    "الاحتمال هو مقياس لامكانية حدوث الحدث ويحسب بقسمة عدد النواتج الملائمة على "
    "عدد النواتج الكلية لفضاء العينة، ويستخدم في حل المسائل التي يتكرر فيها "
    "التجربة العشوائية اكثر من مرة."
)


def _seg(page: int, text: str, kind: str = "paragraph", order: int = 0, top: float = 700.0) -> dict:
    return {
        "page": page,
        "kind": kind,
        "text": text,
        "reading_order": order,
        "bbox": [50.0, top, 500.0, top + 15.0],
    }


def _book() -> list[dict]:
    units = [
        ("الوحدة الأولى: الارتباط والانحدار", "٦", 6),
        ("الوحدة الثانية: مقاييس متقدمة في الاحصاء", "٣٠", 30),
        ("الوحدة الثالثة: التوزيعات الاحتمالية", "٥٢", 52),
        ("الوحدة الرابعة: الاحصاء الاستدلالي", "٨٨", 88),
        ("الوحدة الخامسة: التطبيقات", "١٢٠", 120),
    ]
    segments: list[dict] = []
    for title, printed, _ in units:
        segments.append(_seg(4, title, kind="heading"))
        segments.append(_seg(4, f"{printed} ˅˅˅˅˅˅˅˅˅˅"))
    for title, _, body_page in units:
        segments.append(_seg(body_page, title, kind="heading"))
    # a chapter with a heading, a definition and prose, which is what the
    # extractor lifts blocks from
    segments.append(_seg(52, "تعريف الاحتمال", kind="heading"))
    segments.append(_seg(53, "الاحتمال: مقياس لامكانية حدوث الحدث.", top=690.0))
    segments.append(_seg(53, BODY, top=670.0))
    segments.append(_seg(54, BODY, top=690.0))
    return segments


def test_build_booklet_with_the_extraction_first_writer(monkeypatch):
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    asked: list[str] = []

    def fake_complete_json(prompt, *, system=None, max_tokens=None, **kw):
        asked.append(str(prompt)[:40])
        if "أسئلة" in str(prompt) or "questions" in str(prompt).lower():
            return {"questions": []}
        return {"paragraphs": [BODY]}

    monkeypatch.setattr(booklet_agent.llm, "complete_json", fake_complete_json)

    model = booklet_agent.build_booklet(
        _book(),
        title_ar="الإحصاء",
        student="طالب",
        source_pages=148,
        chapters=[3],
        writer="extraction_first",
    )

    assert model["writer"] == "extraction_first"
    assert model["scope"] == "chapter"
    chapters = model["chapters"]
    assert len(chapters) == 1
    chapter = chapters[0]
    assert chapter["n"] == 3
    assert chapter["page_start"] == 52 and chapter["page_end"] == 87
    # a block chapter, not a prose one: topics with typed blocks
    assert chapter["topics"], chapter
    assert all("blocks" in t for t in chapter["topics"])
    assert model["verification"]["chapters"] == 1
    assert model["verification"]["ok"] is True
    # the block writer asks for paragraphs and nothing else here: there is no
    # prose skeleton to fill
    assert len(asked) <= 12


def test_the_block_document_renders(monkeypatch):
    """The worker's renderer has to accept what the writer returns."""
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    monkeypatch.setattr(
        booklet_agent.llm,
        "complete_json",
        lambda *a, **k: {"paragraphs": [BODY], "questions": []},
    )
    model = booklet_agent.build_booklet(
        _book(), title_ar="الإحصاء", student="طالب", source_pages=148,
        chapters=[3], writer="extraction_first",
    )
    doc = booklet_blocks.document(
        title_ar="الإحصاء",
        eyebrow="مذكرة مراجعة",
        subtitle="طالب",
        parts=[booklet_blocks.part("الفصول", model["chapters"])],
        footer_title="الإحصاء",
    )
    html = booklet_render_blocks.html(doc)
    assert "الإحصاء" in html
    assert len(html) > 500


def test_a_chapter_job_prints_only_the_chapter_it_was_asked_for(monkeypatch):
    """`existing` carries every finished chapter; a chapter job must not print them.

    A book with chapter 1 already built rendered chapter 1 into the chapter-3
    booklet, and the block renderer then refused a prose chapter it cannot read:
    «parts[0].chapters[0] has no topics».
    """
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    monkeypatch.setattr(
        booklet_agent.llm, "complete_json", lambda *a, **k: {"paragraphs": [BODY], "questions": []}
    )
    prose_chapter_one = {
        "n": 1,
        "title_ar": "الوحدة الأولى",
        "page_start": 6,
        "page_end": 29,
        "sections": [{"title": "قسم", "page": 8, "explanation": ["شرح."]}],
    }
    model = booklet_agent.build_booklet(
        _book(), title_ar="الإحصاء", student="طالب", source_pages=148,
        chapters=[3], existing=[prose_chapter_one], writer="extraction_first",
    )
    assert [c["n"] for c in model["chapters"]] == [3]
    assert model["chapters"][0]["topics"]
