"""The store's three promises: one key, one way in, one assembly per reader.

The key decides whether a second student of the same book costs anything. The
door decides whether a defect is permanent. The assembly decides whether the
shared chapter can carry a name without carrying it into the next student's copy.
"""

from __future__ import annotations

import copy

import pytest

from final_engine import booklet_admission as admission, booklet_spec as spec, booklet_store as store


def _section(title: str, *, one_sentence: bool = False, example=None) -> dict:
    return {
        "title": title,
        "page": 4,
        "explanation": ["جملة واحدة بس."] if one_sentence else [
            "المحاسبة بتسجل العملية المالية في دفتر منظم. "
            "وبعد التسجيل بتحول الأرقام لمعلومة. "
            "والمعلومة دي هي اللي بيتبنى عليها القرار."
        ],
        "example": example,
        "table": None,
    }


def _chapter(**over) -> dict:
    base = {
        "n": 1,
        "title_ar": "دور المحاسبة",
        "page_start": 4,
        "page_end": 6,
        "intro": "الفصل ده بيشرح المحاسبة.",
        "sections": [_section("تعريف المحاسبة"), _section("الرصيد الطبيعي")],
        "points": [{"text": "الرقم لوحده مش معلومة.", "page": 4}],
        "definitions": [{"term": "المحاسبة", "text": "عملية تنظيم المعلومات.", "page": 4}],
        "questions": [
            {"q": f"سؤال {i}؟", "a": "لأنها بتفسر الرقم.", "page": 4, "kind": "short"}
            for i in range(1, 10)
        ],
        "plan": {
            "thesis": "المحاسبة لغة القرار.",
            "topics": [
                {"id": "t1", "title": "تعريف المحاسبة", "pages": [4], "importance": "core"},
                {"id": "t2", "title": "الرصيد الطبيعي", "pages": [5], "importance": "core"},
            ],
        },
    }
    base.update(over)
    return base


BRIEF = {"questions_per_chapter": 15}


def test_the_key_is_the_four_parts_and_nothing_else():
    """Not the student, not the notes: a chapter keyed on those cannot be shared."""
    key = store.store_key("blob-1", 3, "standard", "822729d580ae")
    assert key == "blob-1:3:standard:822729d580ae"
    # two different students of the same book, chapter and tier produce this same
    # key, which is the whole point of the store
    assert store.store_key("blob-1", 3, "standard", "822729d580ae") == key


def test_a_tier_outside_the_closed_set_is_refused_at_the_boundary():
    with pytest.raises(ValueError) as raised:
        store.store_key("blob-1", 1, "summary-ish", "v1")
    assert "quality_tier must be one of" in str(raised.value)
    for tier in spec.QUALITY_TIERS:
        assert store.store_key("blob-1", 1, tier, "v1").endswith(f":{tier}:v1")


def test_a_key_without_a_prompt_version_is_refused():
    """A chapter stored without one can never be invalidated when a prompt moves."""
    with pytest.raises(ValueError):
        store.store_key("blob-1", 1, "standard", "")


def test_a_chapter_that_fails_admission_is_never_written():
    """One way in, and the gate is inside it, so there is no way around it."""
    thin = _chapter(questions=[{"q": "سؤال؟", "a": "جواب.", "page": 4}])
    with pytest.raises(store.NotStorable) as raised:
        store.entry(thin, blob_id="blob-1", chapter_n=1, quality_tier="standard",
                    prompt_version="v1", brief=BRIEF)
    assert raised.value.verdict["admitted"] is False
    assert "too_few_questions" in str(raised.value)


def test_a_chapter_whose_render_went_outside_the_page_is_never_written():
    with pytest.raises(store.NotStorable) as raised:
        store.entry(_chapter(), blob_id="blob-1", chapter_n=1, quality_tier="standard",
                    prompt_version="v1", brief=BRIEF,
                    render={"ok": False, "problems": ["table x=612 outside 0..595"]})
    assert "render_out_of_bounds" in str(raised.value)


def test_an_admitted_chapter_is_written_with_its_verdict_beside_it():
    row = store.entry(_chapter(), blob_id="blob-1", chapter_n=1, quality_tier="standard",
                      prompt_version="v1", brief=BRIEF, render={"ok": True, "problems": []})
    assert row["key"] == "blob-1:1:standard:v1"
    assert row["admission"]["admitted"] is True
    assert row["admission"]["checks"]["rendered"] is True
    assert row["chapter"]["n"] == 1


def test_assembly_adds_the_reader_and_never_the_chapter():
    """The stored chapter is shared: a name baked into it would be the bug that
    serves one student's booklet to another."""
    stored = _chapter()
    untouched = copy.deepcopy(stored)
    model = store.assemble(
        [stored],
        brief={"notes": "أنا بحب الملخصات", "emphasis": ["الفروق"]},
        student="أحمد عمار",
        title_ar="مذكرة المحاسبة",
        source_pages=148,
    )
    assert stored == untouched, "assembly must not write the student into the chapter"
    assert model["student"] == "أحمد عمار"
    assert "ملاحظتك: أنا بحب الملخصات" in model["callout"]
    assert "ركّز على: الفروق" in model["callout"]
    assert model["scope"] == "chapter"
    assert model["totals"]["sections"] == 2


def test_assembly_of_several_chapters_orders_them_and_scopes_the_booklet():
    model = store.assemble(
        [_chapter(n=2), _chapter(n=1)],
        brief={}, student="", title_ar="مذكرة", source_pages=148,
    )
    assert [c["n"] for c in model["chapters"]] == [1, 2]
    assert model["scope"] == "book"
    assert model["callout"] == ""


def test_two_students_of_one_stored_chapter_get_two_booklets_from_one_chapter():
    """The claim the product rests on: zero model calls for the second student."""
    stored = _chapter()
    first = store.assemble([stored], brief={"notes": "ملاحظة أحمد"}, student="أحمد",
                           title_ar="مذكرة", source_pages=148)
    second = store.assemble([stored], brief={}, student="سارة", title_ar="مذكرة",
                            source_pages=148)
    assert first["chapters"][0] is not second["chapters"][0]
    assert first["chapters"][0] == second["chapters"][0]
    assert first["callout"] != second["callout"]
    assert first["student"] != second["student"]


def test_the_stored_chapter_carries_no_students_name():
    """The other half of the safety the byte-identical test does not cover.

    Assembly not mutating the store proves nothing about what was in the store to
    begin with. This builds a chapter from a brief with a name in it and a student
    name in the call, then serialises the stored chapter and looks for both names
    in it - because a name in the stored row is every student of that book getting
    it on their cover, which is the leak the brief split exists to prevent.
    """
    import json as _json

    from final_engine import booklet_agent, llm

    plan = {
        "thesis": "المحاسبة لغة القرار.",
        "topics": [{"id": "t1", "title": "قسم 1", "pages": [1], "importance": "core"}],
        "teach_order": ["t1"], "page_budget": {"t1": 6},
        "assessment_focus": [], "unanswerable": [],
    }

    def fake(prompt, **kwargs):
        if "اقرا الفصل كله" in prompt:
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}],
                    "plan": plan}
        if "اكتب قسم واحد" in prompt:
            return {"title": "قسم 1", "page": 1,
                    "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم. "
                                    "وبعد التسجيل بتحول الأرقام لمعلومة. "
                                    "واللي بيقرا الرقم بيعرف يعمل إيه بعده."],
                    "example": None, "table": None}
        if "اكتب مقدمة فصل" in prompt:
            return {"intro": "الفصل ده بيشرح المحاسبة.", "points": [], "definitions": []}
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": []}
        return {}

    import pytest as _pytest
    monkeypatch = _pytest.MonkeyPatch()
    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "used_model", lambda: "stub")
    try:
        chapter, _report = booklet_agent.write_chapter(
            n=1, title_ar="فصل", page_start=1, page_end=2,
            text="‹ص 1›\nالمحاسبة بتسجل العملية المالية.\n‹ص 2›\nوالمعلومة بتفسر الرقم.",
            brief={"notes": "أنا أحمد عمار وبذاكر بالليل", "emphasis": ["الفروق"]},
            book_title="كتاب",
        )
    finally:
        monkeypatch.undo()

    stored = _json.dumps(chapter, ensure_ascii=False)
    assert "أحمد عمار" not in stored, "a student's name is in the stored chapter"
    assert "بذاكر بالليل" not in stored, "a student's note is in the stored chapter"

    model = store.assemble([chapter], brief={"notes": "أنا أحمد عمار وبذاكر بالليل"},
                           student="أحمد عمار", title_ar="مذكرة", source_pages=148,
                           book_title="الإحصاء — الصف الثالث الثانوي")
    assert model["student"] == "أحمد عمار"
    assert "بذاكر بالليل" in model["callout"]
    assert model["source"]["title_ar"] == "الإحصاء — الصف الثالث الثانوي"
    # and the chapter is still free of him after assembly
    assert "أحمد عمار" not in _json.dumps(model["chapters"][0], ensure_ascii=False)


def test_a_prompt_bump_invalidates_every_stored_chapter():
    """The requirement the key exists for: a prompt change must not serve old prose.

    `prompt_version` is a digest of the prompt bodies, so the bump is automatic -
    but automatic only means something if the key actually moves with it. Two
    versions of the same chapter are two entries, and nothing can serve one as the
    other.
    """
    from final_engine import booklet_prompts as prompts

    before = store.store_key("blob-1", 1, "standard", "822729d580ae")
    after = store.store_key("blob-1", 1, "standard", prompts.PROMPT_VERSION)
    assert before != after
    # and the digest is what a stored row is keyed by, not a hand-written number
    assert prompts.PROMPT_VERSION == prompts._prompt_digest()


def test_the_row_keeps_the_bounds_verdict_it_was_kept_on():
    """The render column is not decoration: years later the store has to be able
    to say the page was checked, and what the check said."""
    row = store.entry(_chapter(), blob_id="blob-1", chapter_n=1, quality_tier="standard",
                      prompt_version="v1", brief=BRIEF,
                      render={"ok": True, "problems": [], "fills": [100, 99, 99]})
    assert row["render"]["ok"] is True
    assert row["admission"]["checks"]["rendered"] is True
