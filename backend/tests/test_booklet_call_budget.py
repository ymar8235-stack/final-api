"""The pipeline pays for the calls that land, and only those.

Measured on a real five-page chapter: fourteen calls, of which up to six were
repairs. Two of them could never have worked - the whole-chapter rewrite asks a
model whose output cap is about four thousand tokens to return a chapter that
does not fit, so it truncated and the chapter was dropped after paying for it -
and the item repairs were three calls that each re-sent the whole chapter to fix
a figure.

These are the guards: the expensive call is skipped when the failures are items,
the item repairs are one call, that call carries no chapter text, and the plan
comes back with the reading instead of costing a second request.
"""

from __future__ import annotations

from final_engine import booklet_agent, booklet_plan, booklet_prompts, llm

PAGES = 4


def _text() -> str:
    return "\n".join(
        f"‹ص {page}›\nنص الصفحة {page} عن المحاسبة والأرقام والقرارات." for page in range(1, PAGES + 1)
    )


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


def _frame() -> dict:
    return {
        "intro": "الفصل ده بيشرح المحاسبة كعملية بتسجل وبتفسر الأرقام.",
        "points": [
            {"text": "الرقم لوحده مش معلومة.", "page": 1},
            {"text": "قيمة الأصل 88888 جنيه.", "page": 2},
        ],
        "definitions": [
            {"term": "المحاسبة", "text": "عملية تنظيم المعلومات المالية.", "page": 1},
            {"term": "الدفتر", "text": "سجل بـ 77777 صفحة.", "page": 3},
        ],
    }


def _questions() -> dict:
    return {
        "questions": [
            {"q": "إيه فايدة المحاسبة؟", "a": "إنها بتحول الأرقام لمعلومة.", "page": 1},
            {"q": "كام قيمة الأصل؟", "a": "قيمته 99999 جنيه.", "page": 2},
            {"q": "إيه الرصيد الطبيعي؟", "a": "مدين.", "page": 3},
        ]
    }


def _stub(monkeypatch, *, prompts_seen: list[str]):
    calls = {"plan": 0, "understand": 0, "sections": 0, "frame": 0, "questions": 0,
             "repair": 0, "item": 0, "fix_section": 0, "other": 0}

    def fake(prompt, **kwargs):
        prompts_seen.append(prompt)
        if "خطّط فصل" in prompt:
            calls["plan"] += 1
            return _plan()
        if "اقرا الفصل كله" in prompt:
            calls["understand"] += 1
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}],
                    "plan": _plan()}
        if "اكتب قسم واحد" in prompt:
            calls["sections"] += 1
            n = calls["sections"]
            return {"title": f"قسم {n}", "page": min(n, PAGES),
                    "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم."],
                    "example": None, "table": None}
        if "اكتب مقدمة فصل" in prompt:
            calls["frame"] += 1
            return _frame()
        if "اكتب أسئلة فصل" in prompt:
            calls["questions"] += 1
            return _questions()
        if "القسم ده من مذكرة الطالب اتكتب" in prompt or "الأقسام دي من مذكرة الطالب" in prompt:
            calls["fix_section"] += 1
            return {"sections": [
                {"index": i, "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم."]}
                for i in range(PAGES)
            ]}
        if "رفضها المراجع" in prompt:
            calls["item"] += 1
            # the repair returns nothing: this test counts calls, not whether a
            # model can fix a figure
            return {"items": []}
        calls["repair"] += 1
        return {}

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "used_model", lambda: "stub:model")
    return calls


def _write(monkeypatch, seen: list[str]) -> dict:
    calls = _stub(monkeypatch, prompts_seen=seen)
    try:
        booklet_agent.write_chapter(
            n=1, title_ar="فصل", page_start=1, page_end=PAGES, text=_text(),
            brief={"pages": 4, "chapters": 1, "questions_per_chapter": 3},
            book_title="كتاب",
        )
    except Exception:
        pass
    return calls


def test_item_failures_never_pay_for_the_whole_chapter_rewrite(monkeypatch):
    seen: list[str] = []
    calls = _write(monkeypatch, seen)
    assert calls["item"] >= 1, "the item repair is the one that can land"
    assert calls["repair"] == 0, "the whole-chapter rewrite must not be paid for"


def test_all_failing_items_are_repaired_in_one_call(monkeypatch):
    seen: list[str] = []
    calls = _write(monkeypatch, seen)
    # bad points, bad definitions and a bad question: three lists, and the call
    # that repairs them is one, not one per list
    assert calls["item"] == 1


def test_an_item_repair_carries_no_chapter_text(monkeypatch):
    seen: list[str] = []
    _write(monkeypatch, seen)
    item_prompts = [p for p in seen if "رفضها المراجع" in p]
    assert item_prompts, "the item repair has to have run"
    for prompt in item_prompts:
        assert "نص الصفحة" not in prompt, "a repair of three items does not need the chapter"
        assert "88888" in prompt or "77777" in prompt or "99999" in prompt, (
            "the failing items themselves must be there"
        )


def test_every_flagged_section_is_rewritten_in_one_call(monkeypatch):
    """Four long sections used to be four calls, each carrying one section.

    The failure is the same in every section and so is the instruction, so the
    sections travel together: one call for the readability pass, not one per
    section.
    """
    seen: list[str] = []
    calls = _write(monkeypatch, seen)
    assert calls["fix_section"] == 1, "one call for all the flagged sections"


def test_the_reading_call_plans_the_chapter_and_no_second_call_does(monkeypatch):
    seen: list[str] = []
    calls = _write(monkeypatch, seen)
    assert calls["understand"] == 1
    assert calls["plan"] == 0


def test_a_plan_that_comes_with_the_reading_is_used_as_it_is():
    plan = booklet_plan.plan_from_understanding(
        {"main_ideas": [], "plan": _plan()},
        n=1, title_ar="فصل", page_start=1, page_end=PAGES,
        brief={"pages": 4, "chapters": 1},
    )
    assert [t["title"] for t in plan["topics"]] == [f"قسم {i}" for i in range(1, PAGES + 1)]
    assert plan["source"] == "understand"


def test_a_reading_with_no_plan_falls_back_without_a_call():
    plan = booklet_plan.plan_from_understanding(
        {"main_ideas": [{"idea": "فكرة أولى", "why": "لأنها", "page": 2}]},
        n=1, title_ar="فصل", page_start=1, page_end=PAGES,
        brief={"pages": 4, "chapters": 1},
    )
    assert plan["topics"], "a plan is always produced"
    assert plan["source"] == "fallback"


def test_a_plan_that_does_not_hold_up_falls_back():
    broken = {**_plan(), "topics": [{"id": "t1", "title": "خارج الفصل", "pages": [90],
                                     "importance": "core"}]}
    broken["page_budget"] = {"t1": 6}
    plan = booklet_plan.plan_from_understanding(
        {"main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}], "plan": broken},
        n=1, title_ar="فصل", page_start=1, page_end=PAGES,
        brief={"pages": 4, "chapters": 1},
    )
    assert plan["source"] == "fallback"
    assert all(min(t["pages"]) <= PAGES for t in plan["topics"])


# --------------------------------------------------------------------------
# The prompt version


def test_the_prompt_version_is_a_digest_of_the_prompts():
    """A stored chapter is keyed by this, so it must move when a prompt moves.

    A version somebody has to remember to raise is a version that will be stale
    the first time a prompt is edited in a hurry, and the student then reads a
    chapter the current prompts would not have written.
    """
    first = booklet_prompts._prompt_digest()
    assert first == booklet_prompts.PROMPT_VERSION
    assert len(first) == 12

    original = booklet_prompts.SECTION_PROMPT
    try:
        booklet_prompts.SECTION_PROMPT = original + "\nقاعدة جديدة"
        assert booklet_prompts._prompt_digest() != first
    finally:
        booklet_prompts.SECTION_PROMPT = original
    assert booklet_prompts._prompt_digest() == first


# --------------------------------------------------------------------------
# The shape of the prose


def test_a_section_is_written_in_paragraphs_not_in_sentences():
    """One sentence per paragraph is why the pages read as a summary dump.

    Pages 2 and 3 of the hybrid run were about twenty one-sentence paragraphs
    each, nearly every one ending in «ص ٣»: the model cited each sentence because
    it wrote each sentence as its own paragraph. That is a dump instead of a
    lesson, and it is also why a third of each page was empty - twenty short
    lines do not fill a page. The rule lives in the prompt, because the prompt is
    where the shape of the prose is decided.
    """
    prompt = booklet_prompts.SECTION_PROMPT
    assert "٣ لـ ٦ جمل متصلة" in prompt, "a paragraph is 3 to 6 connected sentences"
    assert "رقم الصفحة بيتكتب مرة واحدة في آخر الفقرة" in prompt, (
        "one citation at the end of the paragraph, not after every sentence"
    )
    assert "تعريف أو حقيقة واقفة لوحدها" in prompt, (
        "a one-sentence paragraph is allowed for a definition or a standalone fact"
    )
    assert "اكتب أقل" in prompt, "if it cannot fill a paragraph it says less"


def test_the_row_is_touched_around_every_section_call(monkeypatch):
    """Five 60-second calls inside one section is five minutes of silence.

    No single call can hang - each has its own timeout - but a chain of them looks
    exactly like a wedged job from the row, which is how a chapter sat at
    «writing, 10%» for half an hour tonight while it was working. A beat before and
    after each call is what makes the stall watchdog able to tell them apart.
    """
    beats: list[int] = []
    plan = _plan()

    def fake(prompt, **kwargs):
        if "اقرا الفصل كله" in prompt:
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}],
                    "plan": plan}
        if "اكتب قسم واحد" in prompt:
            n = len([1 for b in beats if b == 0])  # unused; keeps the shape explicit
            return {"title": f"قسم {n + 1}", "page": 1,
                    "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم."],
                    "example": None, "table": None}
        if "اكتب مقدمة فصل" in prompt:
            return {"intro": "الفصل ده بيشرح المحاسبة.", "points": [], "definitions": []}
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": []}
        return {}

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "used_model", lambda: "stub")
    try:
        booklet_agent.write_chapter(
            n=1, title_ar="فصل", page_start=1, page_end=PAGES, text=_text(),
            brief={"pages": 4, "chapters": 1, "questions_per_chapter": 0},
            book_title="كتاب",
            on_progress=lambda stage, pct: beats.append(pct),
        )
    except Exception:
        pass
    # four sections, each beaten before and after its call
    assert len(beats) >= 2 * PAGES, f"only {len(beats)} heartbeats for {PAGES} sections"
