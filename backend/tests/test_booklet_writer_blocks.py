"""The writer, extraction first: what a chapter costs.

The number these tests hold is the call count. A chapter at ten calls means a
booklet that needs a key from every student; a chapter at two or three is a
booklet one shared free tier can carry.
"""

from __future__ import annotations

from final_engine import booklet_agent as agent
from final_engine import booklet_extract as extract
from final_engine import booklet_blocks as B

BOOK = """
تعريف علم الاقتصاد (روبنز): هو العلم الذي يدرس السلوك الإنساني كعلاقة بين غايات متعددة ووسائل نادرة.
الندرة النسبية: قلة الموارد مقارنة بالحاجات المتزايدة، وليست قلة الكمية في ذاتها.
تكلفة الفرصة البديلة: قيمة أفضل بديل تم التضحية به نتيجة اختيار بديل آخر عند تخصيص الموارد.
١. موارد حرة: توجد بكميات تفوق الحاجة إليها ولا سعر لها.
٢. موارد اقتصادية: توجد بكميات محدودة ولها ثمن.
٣. عناصر الإنتاج: العمل والأرض ورأس المال والتنظيم.
"""

THIN = "عنوان بلا نص يشرحه"

# A page that can answer a lot, for the tests about the budget rather than the source.
RICH = BOOK + "\n" + "\n".join(
    f"{i}. مورد رقم {i}: يوجد بكميات محدودة وله ثمن." for i in range(1, 41)
)


def _stub(monkeypatch, *, paragraphs=("عنوان بلا نص.",), questions=None):
    seen: list[str] = []

    def complete_json(prompt, **kwargs):
        if "مذكرة الطالب: " in prompt or "اكتب شرح للموضوع" in prompt:
            seen.append("paragraph")
            return {"paragraphs": list(paragraphs)}
        seen.append("questions")
        if questions is not None:
            return {"questions": questions}
        return {"questions": [{"q": f"سؤال {i}؟", "a": "جواب", "page": 1} for i in range(1, 61)]}

    monkeypatch.setattr(agent.llm, "complete_json", complete_json)
    return seen


def test_a_chapter_the_book_already_teaches_costs_one_call_for_the_questions(monkeypatch):
    seen = _stub(monkeypatch)
    result = agent.write_chapter_blocks(
        n=1,
        title_ar="الفصل الأول",
        pages_text={1: BOOK},
        page_start=1,
        page_end=1,
        brief={"questions_per_chapter": 3},
    )
    assert result["paragraph_calls"] == 0
    assert result["call_count"] == 1  # the question bank, and nothing else
    assert seen == ["questions"]
    assert result["extracted_topics"] == result["topics"]


def test_a_topic_the_book_leaves_bare_costs_exactly_one_call(monkeypatch):
    seen = _stub(monkeypatch)
    result = agent.write_chapter_blocks(
        n=1,
        title_ar="الفصل الأول",
        pages_text={1: THIN},
        page_start=1,
        page_end=1,
        brief={"questions_per_chapter": 0},
    )
    assert result["paragraph_calls"] == 1
    assert result["call_count"] == 1
    assert seen == ["paragraph"]


def test_the_calls_are_named_so_the_report_can_say_why(monkeypatch):
    _stub(monkeypatch)
    result = agent.write_chapter_blocks(
        n=1,
        title_ar="الفصل الأول",
        pages_text={1: BOOK},
        page_start=1,
        page_end=1,
        brief={"questions_per_chapter": 5},
    )
    assert result["calls"] == [{"call": "questions", "topic": "الفصل الأول"}]


def test_the_chapter_it_returns_is_a_valid_block_document(monkeypatch):
    _stub(monkeypatch)
    result = agent.write_chapter_blocks(
        n=1,
        title_ar="الفصل الأول",
        pages_text={1: BOOK},
        page_start=1,
        page_end=1,
        brief={"questions_per_chapter": 2},
    )
    doc = B.document(title_ar="كتاب", eyebrow="x", subtitle="y",
                     parts=[B.part("جزء", [result["chapter"]])])
    assert B.validate(doc) == []


def test_one_question_is_not_one_question_plural():
    assert B.arabic_count(1, ("سؤال", "سؤالان", "أسئلة", "سؤالاً")) == "سؤال واحد"
    assert B.arabic_count(2, ("سؤال", "سؤالان", "أسئلة", "سؤالاً")) == "سؤالان"
    assert B.arabic_count(15, ("سؤال", "سؤالان", "أسئلة", "سؤالاً")) == "15 سؤالاً"
    assert B.arabic_count(30, ("سؤال", "سؤالان", "أسئلة", "سؤالاً")) == "30 سؤالاً"


def test_a_paragraph_with_words_the_book_does_not_have_is_regenerated_then_dropped(monkeypatch):
    """A non-word is the one defect a student cannot see. Ask again; if the second
    answer is the same, print nothing rather than print it."""
    calls = {"n": 0}

    def complete_json(prompt, **kwargs):
        if "اكتب شرح للموضوع" in prompt:
            calls["n"] += 1
            return {"paragraphs": ["المحاسبة وينتخلي زغملط الفكرة كلها."]}
        return {"questions": []}

    monkeypatch.setattr(agent.llm, "complete_json", complete_json)
    result = agent.write_chapter_blocks(
        n=1,
        title_ar="الفصل الأول",
        pages_text={1: THIN},
        page_start=1,
        page_end=1,
        brief={"questions_per_chapter": 0},
    )
    assert calls["n"] == 2  # asked twice, never a third time
    assert result["paragraph_calls"] == 1  # one topic needed a paragraph
    assert all("وينتخلي" not in str(b) for t in result["chapter"]["topics"] for b in t["blocks"])
    assert any(c.get("rejected") for c in result["calls"])


def test_the_page_budget_decides_how_much_a_chapter_carries(monkeypatch):
    """A thin chapter in a 50-page booklet still owes the student its pages: the
    budget sets the questions, not the length of the source. Extraction is stubbed
    here with a page that can answer plenty, because the source is not what this
    test is about."""
    _stub(monkeypatch)
    rich = [{"title": "موضوع", "blocks": [{"type": "list", "items": [f"بند {i}" for i in range(40)]}]}]
    monkeypatch.setattr(extract, "chapter_blocks", lambda **kw: (rich, 0))
    small = agent.write_chapter_blocks(
        n=1, title_ar="الفصل الأول", pages_text={1: BOOK}, page_start=1, page_end=1,
        brief={}, page_budget=2,
    )
    large = agent.write_chapter_blocks(
        n=1, title_ar="الفصل الأول", pages_text={1: BOOK}, page_start=1, page_end=1,
        brief={}, page_budget=12,
    )
    assert len(large["chapter"]["questions"]) > len(small["chapter"]["questions"])


def test_the_book_caps_the_budget_and_the_chapter_says_so(monkeypatch):
    """A source that supports eight answerable facts cannot fill twenty-four
    questions. The chapter comes out short with the reason recorded, not padded."""
    from final_engine import booklet_extract as E

    plan = E.plan_for_budget(12, 6, source_facts=4)
    assert plan["questions"] == 8
    assert plan["short_of_budget"] is True
    assert "8" in plan["reason"] and "60" in plan["reason"]


def test_the_budget_names_what_the_book_could_not_fill():
    """A short booklet has to be able to say which part was missing, in words a
    person can repeat, so a thin book and a writer that did not try are told apart."""
    from final_engine import booklet_extract as E
    short = E.plan_for_budget(24, 3, source_facts=10, worked_examples=1)
    assert short["short_of_budget"] is True
    assert "3 topics for 24 pages" in short["reason"]
    assert "1 worked example," in short["reason"]
    full = E.plan_for_budget(24, 12, source_facts=100, worked_examples=6)
    assert full["short_of_budget"] is False and full["reason"] == ""
    assert full["topics_wanted"] == 12 and full["min_paragraphs_per_topic"] == 2
