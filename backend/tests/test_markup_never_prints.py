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
    assert "الفصل: <b>ص ٥٢ – ٨٧</b>" in out
