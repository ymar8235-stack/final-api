"""A pool that dies mid-chapter parks the job, and the resume costs nothing twice.

The parent's rule: with one test that guards the thing that would quietly double
the cost of every book - kill the pool mid-chapter, requeue, and assert the
second attempt makes zero calls for sections already written.

The defect it guards: `write_chapter`'s retry loop caught `Exception` and passed,
so a dry pool shipped a chapter with missing sections that still reported «done».
A chapter that is silently short is worse than a red one, and a resume that
rewrites every section doubles the price of every interrupted book.

This drives `build_booklet`, the way the worker does, with the draft the worker
actually persists (`on_draft` -> `result.drafts` -> `drafts=`).
"""

from __future__ import annotations

from final_engine import booklet_agent, llm

PAGES = 6

BRIEF = {"pages": PAGES, "chapters": 1, "questions_per_chapter": 0}


def _book() -> list[dict]:
    # the geometry matters: paragraphs are rebuilt from line boxes, not block ids
    return [
        {
            "page": p,
            "kind": "paragraph",
            "text": f"نص الصفحة {p} عن المحاسبة والأرقام والقرارات.",
            "reading_order": 0,
            "bbox": [50.0, 700.0, 500.0, 715.0],
        }
        for p in range(1, PAGES + 1)
    ]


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


def _section(title: str) -> dict:
    return {
        "title": title,
        "page": 1,
        "explanation": [
            "المحاسبة بتسجل العملية المالية في دفتر منظم. "
            "وبعد التسجيل بتحول الأرقام لمعلومة تنفع القرار."
        ],
        "claims": [],
    }


def _fake(monkeypatch, *, on_section):
    asked: list[str] = []

    def fake(prompt, *, system=None, **kwargs):
        if "اقرا الفصل كله" in prompt:
            return {
                "title_ar": "فصل",
                "main_ideas": [
                    {"idea": f"فكرة {i}", "why": "لأنها", "page": i} for i in range(1, PAGES + 1)
                ],
                "plan": _plan(),
            }
        if "اكتب قسم واحد" in prompt:
            title = prompt.split("العنوان: ", 1)[1].split("\n", 1)[0]
            asked.append(title)
            return on_section(title)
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
    return asked


def _build(**kwargs):
    return booklet_agent.build_booklet(
        _book(),
        brief=dict(BRIEF),
        title_ar="كتاب",
        student="طالب",
        source_pages=PAGES,
        chapters=[1],
        **kwargs,
    )


def test_the_pool_dies_mid_chapter_the_draft_is_kept_and_the_resume_writes_only_what_is_missing(
    monkeypatch,
):
    dry = llm.LLMBudgetExhausted("الحصة اليومية خلصت", reset_at=None)
    first_attempt = {"n": 0}
    drafts: dict = {}

    def dies_after_three(title: str) -> dict:
        first_attempt["n"] += 1
        if first_attempt["n"] > 3:
            raise dry
        return _section(title)

    _fake(monkeypatch, on_section=dies_after_three)
    try:
        _build(on_draft=lambda n, draft: drafts.update({str(n): draft}))
    except llm.LLMBudgetExhausted:
        pass
    else:  # pragma: no cover - the whole point is that it does not pass silently
        raise AssertionError("a dry pool must reach the caller, not ship a short chapter")

    kept = [s["title"] for s in (drafts.get("1") or {}).get("sections") or []]
    assert len(kept) == 3, kept

    # second attempt: the worker reloads the draft from the row and resumes
    second: list[str] = []

    def resumed(title: str) -> dict:
        second.append(title)
        return _section(title)

    _fake(monkeypatch, on_section=resumed)
    model = _build(drafts=drafts)

    chapter = model["chapters"][0]
    titles = [s["title"] for s in chapter["sections"]]
    # the chapter is whole, and the three sections already paid for were not
    # written a second time
    assert len(titles) == PAGES, titles
    assert not (set(second) & set(kept)), (second, kept)
    assert len(second) == PAGES - len(kept), second
