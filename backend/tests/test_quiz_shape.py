"""What the app's practice paper keeps, and what it throws away in silence.

`chapter_practice.dart` builds a paper from the chapter's questions and keeps only
entries with `kind == "mcq"`, exactly four `options`, an `answer_index` and a
`page`. Everything else is dropped without a counter. So the engine has to know
which of its questions meet that shape, and say so in the row.

Nothing in this engine emitted `answer_index` before this, which means every MCQ
we produced was dropped by the app and the quiz never opened.
"""

from __future__ import annotations

from final_engine import booklet_agent as agent
from final_engine import booklet_blocks as B


def _q(**over):
    base = {"kind": "mcq", "options": ["أ", "ب", "ج", "د"], "answer_index": 0, "page": 8,
            "q": "سؤال؟", "a": "أ"}
    base.update(over)
    return base


def test_a_question_the_app_can_mark_counts_as_quiz_ready():
    assert agent.quiz_shape([_q()]) == {"produced": 1, "quiz_ready": 1, "mcq": 1}


def test_each_of_the_apps_four_conditions_alone_is_enough_to_lose_the_question():
    short = _q(kind="short", options=[], answer_index=None)
    three = _q(options=["أ", "ب", "ج"])
    no_index = _q(answer_index=None)
    no_page = _q(page=None)
    shape = agent.quiz_shape([short, three, no_index, no_page, _q()])
    assert shape == {"produced": 5, "quiz_ready": 1, "mcq": 4}


def test_the_index_is_derived_when_the_model_does_not_send_one():
    """A match between the answer and an option is a fact, not a guess."""
    assert agent._answer_index(["أ", "ب", "ج", "د"], "ج", None) == 2
    assert agent._answer_index(["أ", "ب", "ج", "د"], "ج", 2) == 2
    assert agent._answer_index(["أ", "ب", "ج", "د"], "مش من الخيارات", None) is None


def test_a_question_keeps_its_index_all_the_way_into_the_prose_view():
    chapter = {
        "n": 1, "title_ar": "ف", "page_start": 6, "page_end": 29,
        "topics": [{"n": 1, "title": "ق", "page": 8, "blocks": [
            {"type": "para", "page": 8, "paragraphs": [
                "نص شرح كافٍ للقسم عن الارتباط بين متغيرين في العينة المدروسة."]}]}],
        "questions": [B.question(1, "mcq", "سؤال؟", options=["أ", "ب", "ج", "د"],
                                 answer="ج", page=8, answer_index=2)],
    }
    prose = B.to_prose_chapter(chapter)
    assert prose["questions"][0]["answer_index"] == 2
    assert agent.quiz_shape(prose["questions"])["quiz_ready"] == 1
