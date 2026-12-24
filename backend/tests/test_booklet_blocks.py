"""The block schema: what a booklet may contain, and where each block comes from.

The point of these tests is the source of a block, not only its shape. A schema
that lets a definition be filled only by a model is a schema that costs a call per
topic, and a booklet is ~100 calls; the same block lifted from the book's own text
is free.
"""

from __future__ import annotations

import pytest

from final_engine import booklet_blocks as B


def _doc(**over) -> dict:
    topic = B.topic(1, "تعريف علم الاقتصاد", [
        B.block("defs", items=[{"term": "علم الاقتصاد", "text": "هو العلم الذي يدرس السلوك الإنساني."}]),
        B.block("table", caption="وجه المقارنة", header=["وجه المقارنة", "الجزئي", "الكلي"],
                rows=[["نطاق الدراسة", "الوحدات الفردية", "الاقتصاد القومي"]], axis=True),
    ])
    chapter = B.chapter(1, "تعريف علم الاقتصاد", [topic],
                        questions=[B.question(1, "mcq", "جوهر المشكلة الاقتصادية؟",
                                              options=["الندرة", "الوفرة"], answer="الندرة")],
                        answer_key="(1: أ)")
    base = B.document(title_ar="مبادئ الاقتصاد", eyebrow="الخلاصة المركزة",
                      subtitle="٢٧٠ سؤالاً", parts=[B.part("الجزء الأول", [chapter])])
    base.update(over)
    return base


def test_a_filled_document_has_no_problems():
    assert B.validate(_doc()) == []


def test_every_block_declares_whether_a_parser_or_a_model_fills_it():
    assert B.BLOCK_SOURCE["defs"] == "extract"
    assert B.BLOCK_SOURCE["table"] == "extract"
    assert B.BLOCK_SOURCE["list"] == "extract"
    assert B.BLOCK_SOURCE["figure"] == "extract"
    assert B.BLOCK_SOURCE["para"] == "model"
    assert B.BLOCK_SOURCE["note"] == "model"


def test_an_unknown_block_type_is_refused_by_name():
    with pytest.raises(B.SchemaError):
        B.block("essay")


def test_a_table_row_with_the_wrong_number_of_cells_is_a_problem():
    doc = _doc()
    doc["parts"][0]["chapters"][0]["topics"][0]["blocks"][1]["rows"] = [["خلية واحدة"]]
    problems = B.validate(doc)
    assert any("cells for 3 columns" in p for p in problems), problems


def test_a_multiple_choice_without_options_is_a_problem():
    doc = _doc()
    doc["parts"][0]["chapters"][0]["questions"][0]["options"] = []
    assert any("no options" in p for p in B.validate(doc))


def test_a_chapter_with_no_topics_is_a_problem():
    doc = _doc()
    doc["parts"][0]["chapters"][0]["topics"] = []
    assert any("no topics" in p for p in B.validate(doc))


def test_page_markers_leave_the_printed_line_but_stay_in_the_data():
    assert B.strip_page_markers("المحاسبة المالية (ص 1)") == "المحاسبة المالية"
    assert B.strip_page_markers("تطلع تقارير خارج المؤسسة (ص ١، ٤)") == "تطلع تقارير خارج المؤسسة"
    assert B.strip_page_markers("نص (ص 3-5)") == "نص"


def test_todays_chapter_converts_into_blocks_that_validate():
    chapter = {
        "n": 1,
        "title_ar": "فصل",
        "page_start": 1,
        "page_end": 12,
        "sections": [{"title": "قسم", "page": 1, "explanation": ["شرح (ص 1)."]}],
        "points": [{"text": "نقطة", "page": 1}],
        "definitions": [{"term": "مصطلح", "text": "تعريف", "page": 1}],
        "questions": [{"q": "سؤال؟", "a": "جواب", "page": 1}],
    }
    blocks = B.from_chapter(chapter)
    assert blocks["topics"]
    doc = B.document(title_ar="كتاب", eyebrow="x", subtitle="y",
                     parts=[B.part("جزء", [blocks])])
    assert B.validate(doc) == []
