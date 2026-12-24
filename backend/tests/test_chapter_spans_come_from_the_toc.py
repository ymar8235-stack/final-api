"""A real textbook's chapters come from its contents page, not from a regex.

The 148-page statistics book prints «الوحدة الأولى: الارتباط والانحدار» on a
contents page with dot leaders. `chapter_spans` only recognises headings shaped
«1: title», so it found nothing, the whole book became one chapter spanning
1-148, and the verifier then rejected real prose because its numbers fell
outside a chapter range that was wrong to begin with.

`chapters_from_toc` was written for this and shipped green, and nothing called
it: `build_booklet` still called the old regex, so a request for chapter 3 of a
five-unit book failed with «الكتاب ده فيه فصول 1، مفيش فصل 3». The second test
here goes through `build_booklet`, which is the way the worker goes in, because
a test that calls the extractor directly proves the extractor and says nothing
about the product.
"""

from __future__ import annotations

from final_engine import booklet_agent
from final_engine import booklet_extract


BODY = (
    "المتغير العشوائي هو دالة من فضاء العينة الى الاعداد الحقيقية ويستخدم في "
    "حساب التوقع والتباين للمتغيرات العشوائية المتقطعة والمتصلة في هذا الفصل "
    "من الكتاب المدرسي."
)


def _seg(page: int, text: str, kind: str = "heading", order: int = 0) -> dict:
    return {
        "page": page,
        "kind": kind,
        "text": text,
        "reading_order": order,
        "bbox": [50.0, 700.0, 500.0, 715.0],
    }


def _book() -> list[dict]:
    """The shape of the real book: five units on a contents page, five in the body."""
    units = [
        (1, "الوحدة الأولى: الارتباط والانحدار", "٦", 6),
        (2, "الوحدة الثانية: مقاييس متقدمة في الاحصاء", "٣٠", 30),
        (3, "الوحدة الثالثة: التوزيعات الاحتمالية", "٥٢", 52),
        (4, "الوحدة الرابعة: الاحصاء الاستدلالي", "٨٨", 88),
        (5, "الوحدة الخامسة: التطبيقات", "١٢٠", 120),
    ]
    segments: list[dict] = []
    for _, title, printed, _body_page in units:
        segments.append(_seg(4, title))
        segments.append(_seg(4, f"{printed} ˅˅˅˅˅˅˅˅˅˅", kind="paragraph"))
    for _, title, _printed, body_page in units:
        segments.append(_seg(body_page, title))
    segments.append(_seg(53, BODY, kind="paragraph"))
    segments.append(_seg(87, BODY, kind="paragraph"))
    return segments


def test_the_contents_page_names_the_five_units_of_the_real_book():
    spans = booklet_extract.chapters_from_toc(_book(), page_count=148)
    assert [(s["n"], s["page_start"], s["page_end"]) for s in spans] == [
        (1, 6, 29),
        (2, 30, 51),
        (3, 52, 87),
        (4, 88, 119),
        (5, 120, 148),
    ]


def test_build_booklet_gives_chapter_three_the_pages_52_to_87(monkeypatch):
    """The product entry point, with the writer stubbed so no model is called."""
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    seen: dict = {}

    def fake_write_chapter(**kw):
        seen.update(kw)
        return (
            {
                "n": kw["n"],
                "title_ar": kw["title_ar"],
                "page": kw["page_start"],
                "page_end": kw["page_end"],
                "sections": [],
            },
            {"ok": True, "failures": [], "blocking": [], "warnings": 0, "chapter": kw["n"]},
        )

    monkeypatch.setattr(booklet_agent, "write_chapter", fake_write_chapter)
    model = booklet_agent.build_booklet(
        _book(),
        title_ar="الإحصاء",
        student="طالب",
        source_pages=148,
        chapters=[3],
    )
    assert seen["page_start"] == 52, seen
    assert seen["page_end"] == 87, seen
    assert "الوحدة الثالثة" in seen["title_ar"]
    assert model["scope"] == "chapter"
    assert [c["n"] for c in model["chapters"]] == [3]
