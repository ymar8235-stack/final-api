"""Extraction before the model: the blocks a book already carries cost nothing.

The number that matters in these tests is the second return value of
`topic_blocks` — how many model calls a topic still needs. A chapter of nine
topics at ten calls is a booklet that needs a key from every student; a chapter at
two is a booklet a shared free tier can carry.
"""

from __future__ import annotations

from final_engine import booklet_blocks as B
from final_engine import booklet_extract as E

BOOK_PAGE = """
تعريف علم الاقتصاد (روبنز): هو العلم الذي يدرس السلوك الإنساني كعلاقة بين غايات متعددة ووسائل نادرة.
الندرة النسبية: قلة الموارد مقارنة بالحاجات المتزايدة، وليست قلة الكمية في ذاتها.
تكلفة الفرصة البديلة: قيمة أفضل بديل تم التضحية به نتيجة اختيار بديل آخر عند تخصيص الموارد.
١. موارد حرة: توجد بكميات تفوق الحاجة إليها ولا سعر لها.
٢. موارد اقتصادية: توجد بكميات محدودة ولها ثمن.
٣. عناصر الإنتاج: العمل والأرض ورأس المال والتنظيم.
"""

FLAT_PROSE = """
يدرس الاقتصاد الكلي الاقتصاد القومي ككل ومجموعات الوحدات الاقتصادية، ويهتم بالناتج القومي
وبمستوى التوظف العام. ويختلف عن الاقتصاد الجزئي في نطاق الدراسة وفي الأدوات التي يستخدمها
في التحليل، كما يختلف في السياسات التي يوصي بها عند مواجهة البطالة أو التضخم.
"""


def test_definitions_are_lifted_from_the_book_with_no_model_call():
    blocks, calls = E.topic_blocks(title="تعريف", text=BOOK_PAGE)
    assert calls == 0
    kinds = [b["type"] for b in blocks]
    assert "defs" in kinds
    defs = next(b for b in blocks if b["type"] == "defs")
    assert defs["source"] == "extract"
    assert any("روبنز" in item["term"] for item in defs["items"])


def test_a_numbered_run_becomes_a_list_block_with_no_call():
    blocks, calls = E.topic_blocks(title="عناصر الإنتاج", text=BOOK_PAGE)
    assert calls == 0
    lists = [b for b in blocks if b["type"] == "list"]
    assert lists and len(lists[0]["items"]) >= 3


def test_a_table_in_the_book_is_copied_not_invented():
    segments = [
        {"page": 4, "text": "جدول المقارنة", "table": {
            "header": ["وجه المقارنة", "الجزئي", "الكلي"],
            "rows": [["نطاق الدراسة", "الوحدات الفردية", "الاقتصاد القومي"]],
        }},
    ]
    blocks, calls = E.topic_blocks(title="مقارنة", text="", segments=segments, pages={4})
    assert calls == 0
    table = blocks[0]
    assert table["type"] == "table" and table["source"] == "extract"
    assert table["header"][0] == "وجه المقارنة"


def test_a_broken_table_in_the_book_is_skipped_rather_than_drawn():
    segments = [
        {"page": 4, "text": "", "table": {"header": ["أ", "ب"], "rows": [["خلية واحدة"]]}},
    ]
    blocks, _ = E.topic_blocks(title="x", text=BOOK_PAGE, segments=segments, pages={4})
    assert not [b for b in blocks if b["type"] == "table"]


def test_prose_the_book_already_writes_costs_no_call():
    blocks, calls = E.topic_blocks(title="الاقتصاد الكلي", text=FLAT_PROSE)
    assert calls == 0
    paras = [b for b in blocks if b["type"] == "para"]
    assert paras and paras[0]["paragraphs"]


def test_only_an_unexplained_topic_reaches_the_model():
    def model(**kwargs):
        return {"paragraphs": ["فقرة كتبها النموذج."]}

    blocks, calls = E.topic_blocks(title="موضوع بلا نص", text="عنوان فقط", model=model)
    assert calls == 1
    assert any(b["type"] == "para" for b in blocks)


def test_a_chapter_of_book_text_needs_no_calls_at_all():
    pages = {1: BOOK_PAGE, 2: BOOK_PAGE, 3: FLAT_PROSE, 4: FLAT_PROSE}
    topics, calls = E.chapter_blocks(title="الفصل الأول", pages=pages, page_start=1, page_end=4)
    assert topics
    assert calls == 0
    assert all(t["blocks"] for t in topics)


def test_the_blocks_an_extraction_produces_validate():
    pages = {1: BOOK_PAGE, 2: FLAT_PROSE}
    topics, _ = E.chapter_blocks(title="فصل", pages=pages, page_start=1, page_end=2)
    chapter = B.chapter(1, "فصل", topics)
    doc = B.document(title_ar="كتاب", eyebrow="x", subtitle="y", parts=[B.part("جزء", [chapter])])
    assert B.validate(doc) == []


# ---------------------------------------------------------------------------
# an enumeration that arrives as one paragraph, and the numbers that are not one


def test_an_enumeration_inside_a_paragraph_becomes_a_list():
    """A source printed from a web page keeps the numbers and loses the breaks."""
    text = (
        "ويمكن إيجاز أهداف المحاسبة في: "
        "١. تسجيل العمليات المالية أولا. "
        "٢. تصنيف العمليات في حسابات. "
        "٣. تلخيص البيانات في قوائم. "
        "٤. تحليل النتائج وتفسيرها. "
        "٥. إعداد التقارير للجهات."
    )
    items = E.list_from_text(text)
    assert len(items) == 5
    assert items[0]["text"].startswith("تسجيل العمليات")


def test_years_and_references_are_not_an_enumeration():
    assert E.list_from_text("في سنة 1990 بدأ العمل. وفي 1991 توقف.") == []


def test_an_equation_segment_never_becomes_a_block():
    """The ingest lane classified 21 citation brackets as equations on a real
    upload. There is no equation block, so they cannot reach the page."""
    segments = [{"page": 1, "kind": "equation", "text": "[3][2][1]", "table": None}]
    blocks, calls = E.topic_blocks(title="x", text=BOOK_PAGE, segments=segments, pages={1})
    assert calls == 0
    assert not [b for b in blocks if "equation" in b["type"]]
