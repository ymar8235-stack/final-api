"""A booklet printed «(SC \\cap BS)» and «(SC \\icup BS)» to a student.

The model wrote LaTeX, `\\icup` is not even a command, and Latin event names sat
inside Arabic sentences. The writer is told not to; this pins the backstop, so a
run that ignores the instruction still cannot print markup, and pins the cover
chip to the chapter's span rather than the pages its sections happen to cite.
"""

from __future__ import annotations

from final_engine import booklet_render


def _model(sections, page_start=52, page_end=87):
    return {
        "scope": "chapter",
        "title_ar": "الوحدة الثالثة: الاحتمال",
        "title_en": "",
        "student": "طالب",
        "source": {"pages": 148},
        "brief": {},
        "chapters": [
            {
                "n": 3,
                "title_ar": "الوحدة الثالثة: الاحتمال",
                "title_en": "",
                "page_start": page_start,
                "page_end": page_end,
                "intro": "الفصل عن الاحتمال.",
                "sections": sections,
                "points": [],
                "definitions": [],
                "questions": [],
            }
        ],
        "totals": {},
        "verification": {"ok": True, "chapters": 1, "items": []},
    }


def test_a_sentence_with_latex_is_dropped_and_the_clean_one_is_kept():
    sections = [
        {
            "title": "التقاطع",
            "page": 54,
            "explanation": [
                "التقاطع الحدثين (SC \\cap BS) هو الحدث الذي يحتوي على العناصر المشتركة.",
                "التقاطع هو الحدث الذي يشترك فيه الحدثان معًا.",
            ],
        }
    ]
    out = booklet_render.html(_model(sections))
    assert "\\cap" not in out
    assert "يشترك فيه الحدثان" in out


def test_the_cover_chip_prints_the_chapters_span_not_the_cited_pages():
    sections = [
        {"title": "المفاهيم الأساسية", "page": 54, "explanation": ["نص الشرح هنا."]},
        {"title": "الاحتمال الشرطي", "page": 81, "explanation": ["نص الشرح هنا."]},
    ]
    out = booklet_render.html(_model(sections))
    assert "٥٢" in out and "٨٧" in out
    # the dash carries a left-to-right mark on each side, so the text layer keeps
    # 52 before 87 instead of swapping them
    assert "الفصل: <b>ص ٥٢\u200e–\u200e٨٧</b>" in out


def test_a_page_range_carries_the_marks_that_keep_its_order():
    """The text layer reverses «٥٢ – ٨٧» without a left-to-right mark on each side.

    A student searching the PDF for a page range finds nothing, and a copied page
    reference points at the wrong pages. The block renderer measured this and
    anchored its ranges; the prose renderer printed every range backwards.
    """
    sections = [{"title": "المفاهيم", "page": 54, "explanation": ["شرح."]}]
    out = booklet_render.html(_model(sections))
    assert "\u200e" in out
    assert "٥٢\u200e–\u200e٨٧" in out
