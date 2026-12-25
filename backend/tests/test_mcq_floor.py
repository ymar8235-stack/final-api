"""The quiz needs markable questions, and the prompt has to ask for them.

The app's practice paper keeps a question only if it is `kind: mcq`, has exactly
four options, an `answer_index` and a page. On the live chapter that opened this,
fifteen questions arrived and two were markable, so the app hid the quiz. The floor
is beside the short-answer questions, not instead of them.
"""

from __future__ import annotations

from final_engine import booklet_agent as agent
from final_engine import booklet_prompts as prompts
from final_engine import booklet_spec as spec


def test_the_brief_carries_the_floor_and_names_why():
    assert spec.MCQ_FLOOR == 8
    assert spec.normalize({})["mcq_floor"] == 8


def test_the_floor_never_exceeds_the_questions_a_chapter_asks_for():
    assert spec.normalize({"questions_per_chapter": 5})["mcq_floor"] == 5
    assert spec.normalize({"questions_per_chapter": 0})["mcq_floor"] == 0


def test_the_prompt_states_the_four_conditions_the_app_checks():
    text = prompts.QUESTIONS_PROMPT.format(
        title_ar="الاحتمال", brief="ب", body="ن", questions_per_chapter=15,
        question_types="short، mcq", mcq_floor=8,
    )
    assert "{mcq_floor}" not in text
    assert "8" in text
    for condition in ("mcq", "options", "answer_index", "page"):
        assert condition in text


def test_the_writer_actually_passes_the_floor_into_the_prompt(monkeypatch):
    seen: dict = {}

    def complete_json(prompt, **_kw):
        seen["prompt"] = prompt
        return {"questions": []}

    monkeypatch.setattr(agent.llm, "complete_json", complete_json)
    agent.book_questions(
        title_ar="الاحتمال", body="نص الفصل", brief=spec.normalize({}), want=15,
        page_start=52, page_end=87,
    )
    assert "{mcq_floor}" not in seen["prompt"]
    assert "8 على الأقل" in seen["prompt"]
