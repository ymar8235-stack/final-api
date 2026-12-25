"""A cost of zero has to mean nothing was spent, not that nobody counted.

`llm.start_calls()` seeds the per-context call log, and `calls()` returns `[]`
until somebody calls it. A worker that forgets leaves every chapter's cost at zero
- a number that reads like a measurement and is the absence of one - and it is
indistinguishable from a chapter that genuinely cost nothing.

So the log starts in the engine's own entry point, and this test enters there.
"""

from __future__ import annotations

from final_engine import booklet_agent, llm

SEGMENTS = [
    {"page": 1, "kind": "heading", "text": "المحاسبة المالية", "heading_level": 1},
    {"page": 3, "kind": "heading", "text": "1: دور المحاسبة", "heading_level": 1},
    {"page": 3, "kind": "paragraph", "text": "المحاسبة عملية تنظيم وتحليل وإيصال المعلومات المالية.",
     "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b1"},
    {"page": 4, "kind": "paragraph", "text": "يجب تسجيل الإيرادات عند اكتسابها.",
     "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b2"},
]


def test_a_chapter_built_through_the_engine_records_what_it_cost(monkeypatch):
    plan = {
        "thesis": "المحاسبة لغة القرار.",
        "topics": [{"id": "t1", "title": "دور المحاسبة", "pages": [3], "importance": "core"}],
        "teach_order": ["t1"], "page_budget": {"t1": 6},
        "assessment_focus": [], "unanswerable": [],
    }

    def fake(prompt, **kwargs):
        if "اقرا الفصل كله" in prompt:
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 3}],
                    "plan": plan}
        if "اكتب قسم واحد" in prompt:
            return {"title": "دور المحاسبة", "page": 3,
                    "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم. "
                                    "وبعد التسجيل بتحول الأرقام لمعلومة. "
                                    "والمعلومة دي هي اللي بيتبنى عليها القرار."],
                    "example": None, "table": None}
        if "اكتب مقدمة فصل" in prompt:
            return {"intro": "الفصل ده بيشرح المحاسبة.", "points": [], "definitions": []}
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": []}
        if "بتدوّر على الغلط" in prompt or "دوّر على الغلط" in prompt:
            return {"findings": []}
        return {}

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "used_model", lambda: "stub")
    monkeypatch.setattr(llm, "provider_label", lambda: "stub")

    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 6, "chapters": 1, "questions_per_chapter": 0},
        title_ar="المحاسبة", student="", source_pages=6,
    )
    # The log is live: a call recorded after the build survives. Without
    # `start_calls()` the log is `None` and every record is dropped on the floor,
    # which is what made every chapter's cost read zero.
    llm._record(kind="test", model="stub", provider="stub")
    assert llm.calls(), "the call log is still dead after a build: nobody started it"
    assert model["chapters"], "the build has to have produced a chapter"


def test_without_start_calls_every_record_is_dropped():
    """The bug itself, in one assertion: a log that was never started drops.

    A zero from a dead log and a zero from a chapter that spent nothing look
    identical from outside. That is why the log is started in the engine's own
    entry point rather than left to whichever caller remembers.
    """
    import contextvars

    def dead_log() -> list:
        llm._CALLS.set(None)
        llm._record(kind="dropped", model="stub", provider="stub")
        return llm.calls()

    assert contextvars.copy_context().run(dead_log) == []
