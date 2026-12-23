"""The planner's contract, without a model.

The planner is the step that decides what a chapter teaches, so the things worth
testing are the ones that would silently degrade a chapter: a plan that drops a
page reference, one that orders topics outside the chapter, one whose page budget
does not add up, and the fallback that has to work when the model does not.
"""

from __future__ import annotations

import pytest

from final_engine import booklet_plan as plan

BRIEF = {"pages": 0, "chapters": 12, "questions_per_chapter": 15}

GOOD = {
    "thesis": "المحاسبة بتسجل اللي حصل وبتفسره، مش مجرد دفتر.",
    "topics": [
        {"id": "t1", "title": "المحاسبة لغة الأعمال", "pages": [6], "importance": "core",
         "why_it_matters": "بتفكك الفكرة الأولى في الفصل", "misconception": "إنها حفظ"},
        {"id": "t2", "title": "المحاسبة المالية والإدارية", "pages": [7], "importance": "core"},
        {"id": "t3", "title": "أهداف المحاسبة", "pages": [8], "importance": "supporting"},
    ],
    "page_budget": {"t1": 2, "t2": 2, "t3": 2},
    "assessment_focus": ["t1", "t2"],
    "unanswerable": [{"topic": "المعايير الدولية", "why": "الفصل مبيتكلمش عنها"}],
}


def test_good_plan_passes():
    got = plan.normalize(GOOD, n=1, title_ar="دور المحاسبة", page_start=6, page_end=9)
    assert plan.problems(got, page_start=6, page_end=9, brief=BRIEF) == []
    assert [t["id"] for t in got["topics"]] == ["t1", "t2", "t3"]


def test_page_outside_the_chapter_is_a_problem():
    bad = {**GOOD, "topics": [dict(GOOD["topics"][0], pages=[40]), *GOOD["topics"][1:]]}
    got = plan.normalize(bad, n=1, title_ar="x", page_start=6, page_end=9)
    found = plan.problems(got, page_start=6, page_end=9, brief=BRIEF)
    assert any("outside" in f for f in found)


def test_budget_that_does_not_add_up_is_a_problem():
    bad = {**GOOD, "page_budget": {"t1": 1, "t2": 1, "t3": 1}}
    got = plan.normalize(bad, n=1, title_ar="x", page_start=6, page_end=9)
    assert any("page_budget sums to 3" in f for f in plan.problems(got, page_start=6, page_end=9, brief=BRIEF))


def test_no_core_topic_is_a_problem():
    bad = {**GOOD, "topics": [dict(t, importance="supporting") for t in GOOD["topics"]]}
    got = plan.normalize(bad, n=1, title_ar="x", page_start=6, page_end=9)
    assert "no core topic" in plan.problems(got, page_start=6, page_end=9, brief=BRIEF)


def test_teach_order_is_honoured_and_normalised():
    out_of_order = {**GOOD, "teach_order": ["t3", "t1", "t2"]}
    got = plan.normalize(out_of_order, n=1, title_ar="x", page_start=6, page_end=9)
    assert [t["id"] for t in got["topics"]] == ["t3", "t1", "t2"]
    assert [t["teach_order"] for t in got["topics"]] == [0, 1, 2]


def test_invented_importance_falls_back_to_supporting():
    bad = {**GOOD, "topics": [dict(GOOD["topics"][0], importance="critical"), *GOOD["topics"][1:]]}
    got = plan.normalize(bad, n=1, title_ar="x", page_start=6, page_end=9)
    assert got["topics"][0]["importance"] == "supporting"


def test_fallback_plan_is_usable_without_a_model():
    understanding = {
        "main_ideas": [
            {"idea": "المحاسبة لغة الأعمال", "why": "بتوصل الفكرة", "page": 6},
            {"idea": "فرق المالية والإدارية", "why": "بيتسأل عليه", "page": 7},
            {"idea": "أهداف المحاسبة", "why": "الأساس", "page": 8},
        ]
    }
    got = plan.fallback_plan(n=1, title_ar="دور المحاسبة", page_start=6, page_end=9,
                             understanding=understanding, brief=BRIEF)
    assert got["source"] == "fallback"
    assert len(got["topics"]) == 3
    assert sum(got["page_budget"].values()) == 6
    assert plan.problems(got, page_start=6, page_end=9, brief=BRIEF) == []


def test_fix_budget_reaches_the_target():
    got = plan.normalize(GOOD, n=1, title_ar="x", page_start=6, page_end=9)
    got["page_budget"] = {"t1": 4, "t2": 4, "t3": 4}
    plan.fix_budget(got, 6)
    assert sum(got["page_budget"].values()) == 6


def test_writer_view_carries_order_budget_and_the_refusal():
    got = plan.normalize(GOOD, n=1, title_ar="x", page_start=6, page_end=9)
    text = plan.writer_view(got)
    assert text.index("المحاسبة لغة الأعمال") < text.index("المحاسبة المالية والإدارية")
    assert "نحو 2 صفحة" in text
    assert "المعايير الدولية" in text
    assert "بدل ما تخترع" in text


# ---------------------------------------------------------------------------
# Readability: the rule that decides whether a repair fires


def test_long_sentences_are_a_failure():
    from final_engine import booklet_verify as verify

    chapter = {"n": 1, "page_start": 1, "page_end": 2,
               "sections": [{"title": "قسم", "page": 1,
                             "explanation": [" ".join(["كلمة"] * 40) + "."]}]}
    report = verify.verify_chapter(chapter, pages_text={1: "كلمة " * 60}, source_pages=2)
    assert any(f["code"] == "readability" for f in report["failures"])


def test_short_sentences_pass():
    from final_engine import booklet_verify as verify

    line = " ".join(["كلمة"] * 8) + "."
    chapter = {"n": 1, "page_start": 1, "page_end": 2,
               "sections": [{"title": "قسم", "page": 1, "explanation": [" ".join([line] * 6)]}]}
    report = verify.verify_chapter(chapter, pages_text={1: "كلمة " * 60}, source_pages=2)
    assert not any(f["code"] == "readability" for f in report["failures"])
    assert report["checked"]["readability"]


def test_readability_is_the_same_number_twice():
    from final_engine import booklet_verify as verify

    text = "المحاسبة بتسجل اللي حصل. وهي بتفسره بعد كده. والفرق بين الاتنين واضح."
    assert verify.readability_metrics(text) == verify.readability_metrics(text)
    assert verify.readability_metrics(text)["sentences"] == 3
