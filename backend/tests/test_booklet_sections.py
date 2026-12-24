"""The sections are written in parallel, bounded, and a rate limit is not a failure.

A chapter is seven model calls now, and 385 seconds of model time did not fit in
420. Three sections in flight is the difference between a ten-minute chapter and
a four-minute one, and concurrency finds the provider's rate limit, so a 429 on
one section has to back off and retry that section rather than fail the chapter.
"""

from __future__ import annotations

import threading
import time

from final_engine import booklet_agent, llm

PAGES = 8


def _text() -> str:
    parts = []
    for page in range(1, PAGES + 1):
        parts.append(f"‹ص {page}›")
        parts.append(f"نص الصفحة {page} عن المحاسبة والأرقام والقرارات.")
    return "\n".join(parts)


def _plan() -> dict:
    return {
        "thesis": "المحاسبة لغة القرار.",
        "topics": [
            {"id": f"t{i}", "title": f"قسم {i}", "pages": [i], "importance": "core"}
            for i in range(1, PAGES + 1)
        ],
        "teach_order": [f"t{i}" for i in range(1, PAGES + 1)],
        "page_budget": {f"t{i}": 1 for i in range(1, PAGES + 1)},
        "assessment_focus": [],
        "unanswerable": [],
    }


def _fake(monkeypatch, *, on_section):
    def fake(prompt, **kwargs):
        if "اقرا الفصل كله" in prompt:
            # the reading call plans the chapter it just read: there is no second
            # planning request any more
            return {
                "title_ar": "فصل",
                "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}],
                "plan": _plan(),
            }
        if "اكتب قسم واحد" in prompt:
            return on_section(prompt)
        if "اكتب مقدمة فصل" in prompt:
            return {
                "intro": (
                    "الفصل ده بيشرح المحاسبة كعملية بتسجل وبتفسر. "
                    "الفكرة إن الرقم لوحده مش معلومة. "
                    "والطالب هيطلع فاهم إزاي القرار بيتاخد من الأرقام."
                ),
                "points": [],
                "definitions": [],
            }
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": []}
        return {}

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "used_model", lambda: "stub:model")


def test_sections_are_written_three_at_a_time_and_bounded(monkeypatch):
    active = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def on_section(prompt):
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
        time.sleep(0.05)  # long enough for the other two to arrive
        with lock:
            active["now"] -= 1
        title = prompt.split("العنوان: ", 1)[1].split("\n", 1)[0]
        return {
            "title": title,
            "page": 1,
            "explanation": [
                "المحاسبة بتسجل العملية المالية في دفتر منظم. "
                "وبعد التسجيل بتحول الأرقام لمعلومة تنفع القرار."
            ],
            "claims": [],
        }

    _fake(monkeypatch, on_section=on_section)
    chapter, report = booklet_agent.write_chapter(
        n=1, title_ar="الفصل", page_start=1, page_end=PAGES, text=_text(),
        brief={"pages": 8, "chapters": 1, "questions_per_chapter": 0}, book_title="كتاب",
    )

    assert chapter is not None, report
    assert len(chapter["sections"]) == PAGES
    assert active["peak"] <= booklet_agent.SECTION_CONCURRENCY
    assert active["peak"] >= 2, "the sections were written one at a time"


def test_a_rate_limited_section_is_retried_not_failed(monkeypatch):
    seen = {"n": 0}
    lock = threading.Lock()

    def on_section(prompt):
        with lock:
            seen["n"] += 1
            first = seen["n"] <= 2  # the first two calls are the rate limit
        if first:
            raise llm.LLMHTTPError("429 RESOURCE_EXHAUSTED", status=429,
                                   provider_status="RESOURCE_EXHAUSTED")
        title = prompt.split("العنوان: ", 1)[1].split("\n", 1)[0]
        return {
            "title": title,
            "page": 1,
            "explanation": [
                "المحاسبة بتسجل العملية المالية في دفتر منظم. "
                "وبعد التسجيل بتحول الأرقام لمعلومة تنفع القرار."
            ],
            "claims": [],
        }

    _fake(monkeypatch, on_section=on_section)
    chapter, report = booklet_agent.write_chapter(
        n=1, title_ar="الفصل", page_start=1, page_end=PAGES, text=_text(),
        brief={"pages": 8, "chapters": 1, "questions_per_chapter": 0}, book_title="كتاب",
    )

    # two sections hit the limit, were retried on their own, and the chapter is whole
    assert chapter is not None, report
    assert len(chapter["sections"]) == PAGES


def test_a_chapter_that_cannot_write_any_section_raises_the_chain_error(monkeypatch):
    def on_section(prompt):
        raise llm.LLMHTTPError("503 UNAVAILABLE", status=503)

    _fake(monkeypatch, on_section=on_section)
    try:
        booklet_agent.write_chapter(
            n=1, title_ar="الفصل", page_start=1, page_end=PAGES, text=_text(),
            brief={"pages": 8, "chapters": 1, "questions_per_chapter": 0}, book_title="كتاب",
        )
    except llm.LLMError as exc:
        assert "503" in str(exc) or "UNAVAILABLE" in str(exc)
    else:
        raise AssertionError("a chapter with no sections must raise, not return empty")
