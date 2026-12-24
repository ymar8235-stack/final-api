"""What the verifier is allowed to judge, and what a repair is allowed to lose.

Each test here is one defect that dropped or mis-reported a real chapter:

    the plan            the writer's own scaffolding, checked as if it were the booklet
    the page window     a quote from the page the check just allowed, blocked
    the section label   the first section called `sections[1]` while everything else
                        called it `sections[0]`
    the carried report  a duplicate removed before the first check, then reported as
                        never removed because a repair re-verified from scratch
    the repair's answer a whole-chapter rewrite that returns content and silently
                        drops the page span, the plan and the attribution

The first three are gates that should not have been gates. The last two are the
report lying about what happened, which is how a passing run and a lossy one look
identical in the job row.
"""

from __future__ import annotations

import copy
import json

import pytest

from final_engine import booklet_agent as agent
from final_engine import booklet_verify as verify


PAGES = {
    3: "الصفحة اللي قبل الفصل بتقول «العرض بيتأثر بالسعر» وعدد السكان 104000000.",
    4: "العرض هو الكمية المعروضة في السوق. الطلب رغبة مع قدرة على الشراء.",
    5: "التوازن بيحصل لما العرض يساوي الطلب. السعر 1990 جنيه في المثال.",
    6: "المرونة بتقيس استجابة الكمية للتغير في السعر.",
}


def _packed(pages: dict[int, str]) -> str:
    return "\n".join(f"‹ص {page}›\n{text}" for page, text in sorted(pages.items()))


def _chapter(**over) -> dict:
    base = {
        "n": 1,
        "title_ar": "العرض والطلب",
        "title_en": "",
        "page_start": 4,
        "page_end": 6,
        "intro": "الفصل ده بيشرح العرض والطلب. وليه مهم لأي طالب اقتصاد.",
        "sections": [{"title": "العرض", "page": 4,
                      "explanation": ["العرض كمية معروضة في السوق. البايع بيحددها بالسعر. "
                                      "وكل ما السعر يعلى يعلى العرض."]}],
        "points": [],
        "definitions": [],
        "questions": [],
    }
    base.update(over)
    return base


def _model(replies):
    """A complete_json that answers by which prompt it was given."""

    def complete_json(prompt, **_kwargs):
        for marker, answer in replies:
            if marker in prompt:
                return copy.deepcopy(answer)
        raise AssertionError(f"unexpected prompt: {prompt[:160]}")

    return complete_json


# ---------------------------------------------------------------------------
# the plan is not the booklet


def test_a_year_in_the_planner_prose_does_not_drop_the_chapter(monkeypatch):
    plan = {
        "thesis": "الفصل بيقول إن السعر اتغير سنة 1990 في السوق المصري.",
        "topics": [
            {
                "id": "t1",
                "title": "العرض",
                "pages": [4, 5, 6],
                "importance": "core",
                "why_it_matters": "بيقول «الكمية المعروضة بتزيد» في 2020",
                "misconception": "",
            }
        ],
    }
    replies = [
        ("هذا فصل من كتاب", {"main_ideas": [{"idea": "العرض", "page": 4}]}),
        ("اكتب قسم واحد من فصل", {"title": "العرض", "page": 4,
                                   "explanation": ["العرض كمية معروضة.", "وكل ما السعر يعلى يعلى."]}),
        ("اكتب مقدمة فصل", {"intro": "الفصل ده بيشرح العرض. وليه مهم للطالب.",
                            "points": [{"text": "السعر بيحدد الكمية", "page": 4}],
                            "definitions": [{"term": "العرض", "text": "الكمية المعروضة", "page": 4}]}),
        ("اكتب أسئلة فصل", {"questions": [{"q": "إيه العرض؟", "a": "كمية معروضة.", "page": 4}]}),
        ("من مذكرة الطالب اتكتب", {"sections": [{"index": 0, "explanation": ["العرض كمية. السعر يحددها."]}]}),
    ]
    monkeypatch.setattr(agent.llm, "complete_json", _model(replies))

    chapter, report = agent.write_chapter(
        n=1,
        title_ar="العرض والطلب",
        page_start=4,
        page_end=6,
        text=_packed(PAGES),
        brief={"questions_per_chapter": 1},
        book_title="اقتصاد",
        plan=plan,
        max_repairs=0,
    )
    assert chapter is not None, report
    assert report["ok"], report["blocking"]


# ---------------------------------------------------------------------------
# the page window and the evidence window


def test_a_quote_from_the_page_the_check_allows_is_not_a_block():
    chapter = _chapter(
        sections=[{"title": "العرض", "page": 4,
                   "explanation": ["زي ما الصفحة اللي قبلها قالت «العرض بيتأثر بالسعر»."]}]
    )
    report = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    assert report["ok"], report["blocking"]


def test_a_figure_from_the_page_the_check_allows_is_not_a_block():
    chapter = _chapter(
        sections=[{"title": "العرض", "page": 4,
                   "explanation": ["زي ما الصفحة اللي قبلها قالت، عدد السكان 104000000."]}]
    )
    report = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    assert report["ok"], report["blocking"]


def test_a_claim_from_outside_the_window_still_blocks():
    """The allowance is one page, not any page."""
    chapter = _chapter(
        sections=[{"title": "العرض", "page": 4, "explanation": ["الرقم 555123 في صفحة بعيدة."]}]
    )
    report = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    assert not report["ok"]
    assert "number" in [f["code"] for f in report["blocking"]]


# ---------------------------------------------------------------------------
# the section label


def test_readability_names_the_first_section_the_way_the_chapter_indexes_it():
    chapter = _chapter(
        sections=[{"title": "العرض", "page": 4,
                   "explanation": [" ".join(["كلمة"] * 40) + "."]}]
    )
    report = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    assert [f["where"] for f in report["warnings"]] == ["sections[0]"]


# ---------------------------------------------------------------------------
# what a repair must not lose


def test_a_readability_repair_does_not_erase_the_duplicates_it_removed(monkeypatch):
    chapter, duplicates = verify.drop_duplicates(
        _chapter(
            sections=[{"title": "العرض", "page": 4,
                       "explanation": [" ".join(["كلمة"] * 40) + "."]}],
            questions=[
                {"q": "إيه العرض؟", "a": "كمية معروضة.", "page": 4},
                {"q": "إيه العرض؟", "a": "نفس السؤال.", "page": 4},
            ]
        )
    )
    assert len(duplicates) == 1
    prior = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    prior["duplicates_removed"] = len(duplicates)
    prior["warnings"].append(
        {"code": "duplicate", "where": "questions[1]", "detail": "متكرر",
         "fix": "شيله", "severity": "warn"}
    )
    monkeypatch.setattr(
        agent.llm, "complete_json",
        _model([("من مذكرة الطالب اتكتب", {"sections": [
            {"index": 0, "explanation": ["العرض كمية. السعر يحددها."]},
        ]})]),
    )
    _chapter_after, report = agent._repair_readability(
        chapter, prior, pages_map=PAGES, source_pages=6,
        brief={"questions_per_chapter": 1}, title_ar="العرض والطلب",
    )
    assert report["readability_fixed"] == 1
    assert report.get("duplicates_removed") == 1
    assert "duplicate" in [w["code"] for w in report["warnings"]]


def test_a_whole_chapter_repair_keeps_what_the_chapter_already_knew(monkeypatch):
    """The model answers with content. The page span, the plan and the attribution
    are ours: a model that was never told them cannot return them."""
    plan = {"thesis": "السعر بيحدد الكمية",
            "topics": [{"id": "t1", "title": "العرض", "pages": [4], "importance": "core"}]}
    replies = [
        ("هذا فصل من كتاب", {"main_ideas": [{"idea": "العرض", "page": 4}]}),
        # the first section carries a figure the book does not have: a block
        ("اكتب قسم واحد من فصل", {"title": "العرض", "page": 4,
                                   "explanation": ["العرض 777777 وحدة."]}),
        ("اكتب مقدمة فصل", {"intro": "الفصل ده بيشرح العرض. وليه مهم للطالب.",
                            "points": [], "definitions": []}),
        ("اكتب أسئلة فصل", {"questions": []}),
        ("من مذكرة الطالب اتكتب", {"sections": [{"index": 0, "explanation": ["العرض كمية. السعر يحددها."]}]}),
        # the repair answers with content only, and no page span at all
        ("فيه حاجات المراجع رفضها", {
            "intro": "الفصل ده بيشرح العرض. وليه مهم للطالب.",
            "sections": [{"title": "العرض", "page": 4, "explanation": ["العرض كمية معروضة."]}],
            "points": [], "definitions": [], "questions": [],
        }),
    ]
    monkeypatch.setattr(agent.llm, "complete_json", _model(replies))

    chapter, report = agent.write_chapter(
        n=1,
        title_ar="العرض والطلب",
        page_start=4,
        page_end=6,
        text=_packed(PAGES),
        brief={"questions_per_chapter": 0},
        book_title="اقتصاد",
        plan=plan,
        max_repairs=1,
    )
    assert chapter is not None, report
    assert report["ok"], report["blocking"]
    assert chapter["page_start"] == 4 and chapter["page_end"] == 6
    assert chapter["plan"]["thesis"] == "السعر بيحدد الكمية"


# ---------------------------------------------------------------------------
# the verification block names what it counted


def test_the_verification_block_carries_the_failures_it_counted(monkeypatch):
    chapter = _chapter()
    report = {
        "ok": True,
        "chapter": 1,
        "failures": [
            {"code": "readability", "where": "sections[0]", "detail": "جملة طويلة",
             "fix": "قسّم", "severity": "warn"}
        ],
        "blocking": [],
        "warnings": [
            {"code": "readability", "where": "sections[0]", "detail": "جملة طويلة",
             "fix": "قسّم", "severity": "warn"}
        ],
    }
    monkeypatch.setattr(agent.llm, "configured", lambda: True)
    monkeypatch.setattr(agent.llm, "provider_label", lambda: "test:model")
    monkeypatch.setattr(agent, "pages_from_segments", lambda segments: {1: "نص الفصل"})
    monkeypatch.setattr(
        agent.extract, "chapter_spans",
        lambda segments: [{"n": 1, "title_ar": "الفصل", "page": 1, "page_end": 1}],
    )
    monkeypatch.setattr(agent, "write_chapter", lambda **kwargs: (chapter, report))

    model = agent.build_booklet(
        [{"page": 1, "kind": "text", "text": "نص الفصل"}],
        brief={},
        title_ar="اقتصاد",
        student="",
        source_pages=1,
    )
    verification = model["verification"]
    assert verification["failures"] == 1
    assert verification["items"][0]["code"] == "readability"
    assert verification["items"][0]["where"] == "sections[0]"
    assert verification["blocking"] == 0


# ---------------------------------------------------------------------------
# a section has to be an explanation, not a stack of one-liners


def test_a_section_of_one_line_fragments_asks_for_a_paragraph_and_never_drops():
    chapter = _chapter(
        sections=[
            {
                "title": "العرض",
                "page": 4,
                "explanation": [
                    "العرض كمية معروضة.",
                    "السعر يحددها.",
                    "الطلب رغبة.",
                ],
            }
        ]
    )
    report = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    assert report["ok"], report["blocking"]  # never a drop
    shapes = [f for f in report["warnings"] if "فقرة" in str(f.get("detail"))]
    assert shapes, report["warnings"]
    assert shapes[0]["severity"] == "warn"
    assert "٣ جمل" in shapes[0]["fix"]


def test_a_section_with_one_real_paragraph_is_not_flagged_for_shape():
    chapter = _chapter(
        sections=[
            {
                "title": "العرض",
                "page": 4,
                "explanation": [
                    "العرض هو الكمية اللي البايع عايز يبيعها. كل ما السعر يعلى البايع عايز يبيع أكتر. "
                    "وعشان كده منحنى العرض بيطلع مع السعر.",
                ],
            }
        ]
    )
    report = verify.verify_chapter(chapter, pages_text=PAGES, source_pages=6)
    assert not [f for f in report["warnings"] if "فقرة" in str(f.get("detail"))]
