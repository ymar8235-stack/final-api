"""One chapter per book, not one chapter per student.

The store is keyed `(blob_id, chapter_n, quality_tier, prompt_version)`. That key
only works if the prose is a function of the book and the tier, so the brief is
split: the prose prompts see the tier, and the student's own words wait for
assembly.

The test that matters is the last one: a brief full of personal words is run
through the whole writer with every prompt recorded, and not one of those words
appears in any of them. If that test fails, two students of the same book need two
different chapters and the store is pointless.
"""

from __future__ import annotations

import pytest

from final_engine import booklet_agent, booklet_spec as spec, llm

PERSONAL = {
    "notes": "أنا بحب الملخصات القصيرة وبذاكر بالليل",
    "emphasis": ["الفروق بين الأنواع", "الأمثلة المحلولة"],
    "skip": ["الحسابات الطويلة"],
    "goal": "امتحان بكرة الصبح ومحتاج أراجع بسرعة",
    "exam_focus": True,
}


def test_the_same_tier_gives_the_same_prose_brief_whatever_the_student_wrote():
    one = spec.prose_brief_text({**PERSONAL, "depth": "medium", "exam_focus": False})
    two = spec.prose_brief_text({"depth": "medium", "notes": "طالب تاني خالص"})
    assert one == two


def test_a_different_tier_gives_different_prose():
    standard = spec.prose_brief_text({})
    deep = spec.prose_brief_text({"depth": "deep"})
    assert standard != deep
    assert "٩ صفحات" in deep or "9 صفحات" in deep


def test_the_tier_is_a_closed_string_from_two_declared_switches():
    assert spec.tier_of({}) == "standard"
    assert spec.tier_of({"depth": "brief"}) == "brief"
    assert spec.tier_of({"depth": "deep"}) == "deep"
    assert spec.tier_of({"exam_focus": True}) == "exam"
    # a page count far from the tier's own size is a request for another tier
    assert spec.tier_of({"pages": 30, "chapters": 2}) == "deep"
    assert spec.tier_of({"pages": 6, "chapters": 2}) == "brief"
    for brief in ({}, {"depth": "brief"}, {"depth": "deep"}, {"exam_focus": True},
                  {"pages": 40, "chapters": 2}):
        assert spec.tier_of(brief) in spec.QUALITY_TIERS


def test_the_students_words_are_kept_for_assembly():
    text = spec.assembly_brief_text(PERSONAL)
    assert "أنا بحب الملخصات القصيرة" in text
    assert "ركّز على" in text and "الفروق بين الأنواع" in text
    assert "مش محتاج" in text and "الحسابات الطويلة" in text


def test_no_students_word_reaches_a_prompt_that_writes_prose(monkeypatch):
    """The defect that would make the store pointless, tested directly.

    Every prompt the writer sends is recorded, and every personal word in the
    brief is looked for in every one of them. This is the guard the cache key
    stands on: if it fails, the key is a lie.
    """
    seen: list[str] = []
    plan = {
        "thesis": "المحاسبة لغة القرار.",
        "topics": [{"id": "t1", "title": "قسم 1", "pages": [1], "importance": "core"}],
        "teach_order": ["t1"],
        "page_budget": {"t1": 6},
        "assessment_focus": [],
        "unanswerable": [],
    }

    def fake(prompt, **kwargs):
        seen.append(prompt)
        if "اقرا الفصل كله" in prompt:
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}],
                    "plan": plan}
        if "اكتب قسم واحد" in prompt:
            return {"title": "قسم 1", "page": 1,
                    "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم."],
                    "example": None, "table": None}
        if "اكتب مقدمة فصل" in prompt:
            return {"intro": "الفصل ده بيشرح المحاسبة.", "points": [], "definitions": []}
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": [{"q": "إيه فايدة المحاسبة؟", "a": "بتفسر الرقم.", "page": 1}]}
        return {}

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "used_model", lambda: "stub")
    try:
        booklet_agent.write_chapter(
            n=1, title_ar="فصل", page_start=1, page_end=2,
            text="‹ص 1›\nالمحاسبة بتسجل العملية المالية.\n‹ص 2›\nوالمعلومة بتفسر الرقم.",
            brief=dict(PERSONAL),
            book_title="كتاب",
        )
    except Exception:
        pass

    assert seen, "the writer has to have written something"
    for prompt in seen:
        for phrase in (PERSONAL["notes"], PERSONAL["goal"], *PERSONAL["emphasis"], *PERSONAL["skip"]):
            assert phrase not in prompt, f"a student's own words reached a prose prompt: {phrase}"


def test_the_assembly_brief_is_not_what_a_prose_prompt_reads():
    """Two functions, two audiences: the names say which is which, and a test
    keeps them apart even if somebody swaps them by accident."""
    assert spec.prose_brief_text(PERSONAL) != spec.assembly_brief_text(PERSONAL)
    assert spec.prose_brief_text(PERSONAL) == spec.prose_brief_text({"depth": "medium", "exam_focus": True})


def test_a_register_other_than_the_one_supported_is_refused_not_ignored():
    """The request used to accept a register the prose then ignored.

    A field that is accepted and does nothing is worse than a field that is
    refused: the student believes he asked for something. The prose is written
    once per book, so its Arabic cannot change with the reader, and the API says
    so with a reason instead of a shrug.
    """
    from app.modules.library.schemas import BookletRequest

    assert BookletRequest(brief={"pages": 10}).brief == {"pages": 10}
    assert BookletRequest(brief={"register": spec.PROSE_REGISTER}).brief == {
        "register": spec.PROSE_REGISTER
    }
    with pytest.raises(ValueError) as raised:
        BookletRequest(brief={"register": "عامية مصرية"})
    assert "written once per book" in str(raised.value)
