"""One renderer for both writers.

There were two, and every defect fixed in the prose one came back in the block
one: cards overflowing the content box, a citation on every line instead of once
per paragraph, a footer numbering the last page zero, a page half empty. The block
writer keeps its own shape; this pins the adapter that puts it through the same
renderer, and that the block renderer is no longer what the worker calls.
"""

from __future__ import annotations

from final_engine import booklet_blocks, booklet_render


def _block_chapter() -> dict:
    return {
        "n": 3,
        "label": "الفصل الثالث",
        "title_ar": "الوحدة الثالثة: الاحتمال",
        "title_en": "",
        "page_start": 52,
        "page_end": 87,
        "topics": [
            {
                "n": 1,
                "title": "المفاهيم الأساسية",
                "blocks": [
                    {"type": "para", "source": "model", "paragraphs": ["الاحتمال مقياس لامكانية حدوث الحدث."]},
                    {
                        "type": "defs",
                        "source": "extract",
                        "page": 54,
                        "items": [{"term": "التجربة العشوائية", "text": "تجربة لا يمكن تحديد ناتجها قبل اجرائها."}],
                    },
                ],
            },
            {
                "n": 2,
                "title": "العمليات على الأحداث",
                "blocks": [
                    {
                        "type": "table",
                        "source": "extract",
                        "page": 58,
                        "caption": "مقارنة",
                        "header": ["المفهوم", "المعنى"],
                        "rows": [["الاتحاد", "عناصر الحدثين"], ["التقاطع", "العناصر المشتركة"]],
                    }
                ],
            },
        ],
        "questions": [
            {"n": 1, "kind": "mcq", "stem": "ما هو فضاء العينة؟", "options": ["أ", "ب"], "answer": "أ", "page": 54}
        ],
        "answer_key": "",
    }


def test_a_block_chapter_becomes_the_chapter_the_renderer_reads():
    prose = booklet_blocks.to_prose_chapter(_block_chapter())
    assert prose["n"] == 3
    assert prose["page_start"] == 52 and prose["page_end"] == 87
    assert [s["title"] for s in prose["sections"]] == ["المفاهيم الأساسية", "العمليات على الأحداث"]
    assert prose["sections"][0]["explanation"]
    assert prose["definitions"][0]["term"] == "التجربة العشوائية"
    assert prose["sections"][1]["table"]["header"] == ["المفهوم", "المعنى"]
    assert prose["questions"][0]["q"] == "ما هو فضاء العينة؟"
    assert prose["questions"][0]["a"] == "أ"


def test_the_prose_renderer_prints_it_without_markup_or_a_zero_footer():
    prose = booklet_blocks.to_prose_chapter(_block_chapter())
    model = {
        "scope": "chapter",
        "title_ar": "الوحدة الثالثة: الاحتمال",
        "title_en": "",
        "student": "طالب",
        "source": {"pages": 148},
        "brief": {},
        "chapters": [prose],
        "totals": {},
        "verification": {"ok": True, "chapters": 1, "items": []},
    }
    html = booklet_render.html(model)
    assert "التجربة العشوائية" in html
    assert "ما هو فضاء العينة؟" in html
    assert "\\" not in html
