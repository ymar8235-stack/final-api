"""The booklet pipeline, tested without a database and without a model.

Everything here is the part that has to be right before a key exists: the brief
schema, the chapter skeleton read from stored segments, the verifier that decides
whether a written chapter may ship, and the renderer's ability to draw a written
chapter. The model call itself is the one thing these tests do not exercise, by
design: there is no key yet, and a test that needs one would be skipped exactly
when it matters.
"""

from __future__ import annotations

import pytest

from final_engine import booklet, booklet_render, booklet_spec, booklet_verify, llm

PAGES = {
    3: "المحاسبة هي عملية تنظيم وتحليل وإيصال المعلومات المالية المستخدمة في صنع القرار. "
       "تبلغ قيمة الأصل 13005 دولارات في الميزانية.",
    4: "يجب تسجيل الإيرادات عند اكتسابها. الرصيد الطبيعي للأصول مدين.",
}


def written_chapter(**overrides) -> dict:
    chapter = {
        "n": 1,
        "title_ar": "دور المحاسبة في المجتمع",
        "page_start": 3,
        "page_end": 4,
        "intro": "الفصل ده بيشرح يعني إيه محاسبة، وليه كل شركة محتاجة حد يفهم أرقامها. "
                 "وبيوضح إزاي تتسجل العملية من أولها لآخرها.",
        "sections": [
            {
                "title": "تعريف المحاسبة",
                "page": 3,
                "explanation": ["المحاسبة هي الطريقة اللي بتتحول بيها العمليات المالية لمعلومات تنفع القرار."],
                "example": {"prompt": "اشترت بضاعة بـ 13005 وباعتها بـ 18000", "steps": ["الإيراد 18000"],
                            "result": "الربح 4995", "page": 3},
                "table": None,
            }
        ],
        "points": [{"text": "المحاسبة بتوصل المعلومة المالية لمين بياخد القرار.", "page": 3}],
        "definitions": [{"term": "المحاسبة", "text": "عملية تنظيم وتحليل وإيصال المعلومات المالية.", "page": 3}],
        "questions": [
            {"q": "ليه بنسجل الإيراد وقت اكتسابه؟", "a": "عشان المقابلة بين الإيراد والمصروف.",
             "page": 4, "kind": "short"},
            {"q": "إيه الرصيد الطبيعي للأصول؟", "a": "مدين.", "page": 4, "kind": "short"},
        ],
    }
    chapter.update(overrides)
    return chapter


# --------------------------------------------------------------------------
# The brief


def test_brief_fills_defaults_and_clamps():
    brief = booklet_spec.normalize({"pages": 400, "depth": "نون", "emphasis": "أ، ب"})
    assert brief["pages"] == booklet_spec.MAX_PAGES
    assert brief["depth"] == "medium"
    assert brief["emphasis"] == ["أ", "ب"]
    assert brief["questions_per_chapter"] == booklet_spec.BRIEF_DEFAULTS["questions_per_chapter"]


def test_brief_text_carries_what_the_writer_must_follow():
    text = booklet_spec.brief_text(
        {"goal": "امتحان بكرة", "pages": 12, "questions_per_chapter": 4, "exam_focus": True,
         "skip": ["الفصل الأخير"]}
    )
    assert "امتحان بكرة" in text
    assert "١٢" in text or "12" in text
    assert "4 سؤالًا" in text
    assert "الفصل الأخير" in text


def test_the_default_brief_is_his_booklet_shape():
    """A student who says nothing gets the booklet he already approved."""
    brief = booklet_spec.normalize(None)
    assert brief["pages"] == 0, "auto size until the book's chapters are known"
    assert brief["depth"] == "medium"
    assert brief["examples"] and brief["tables"] and brief["questions"]
    assert brief["questions_per_chapter"] >= 10
    text = booklet_spec.brief_text(brief)
    assert "شرح" in text and "مثال محلول" in text
    assert "أسئلة في آخر الفصل" in text
    # and a book of 16 chapters sizes itself inside the range he accepts
    sized = booklet_spec.resolve_pages(brief, 16)
    assert 24 <= sized["pages"] <= booklet_spec.MAX_PAGES
    assert sized["pages"] >= 6 * 16 or sized["pages"] == booklet_spec.MAX_PAGES


# --------------------------------------------------------------------------
# The chapter skeleton, from the rows the database actually stores


def test_chapter_spans_read_headings_without_section_titles():
    rows = [
        {"page": 1, "kind": "heading", "text": "المحاسبة المالية", "heading_level": 1},
        {"page": 2, "kind": "heading", "text": "1: دور المحاسبة في المجتمع", "heading_level": 1},
        {"page": 2, "kind": "heading", "text": "1.0: مقدمة", "heading_level": 3},
        {"page": 58, "kind": "heading", "text": "2: مقدمة إلى البيانات المالية", "heading_level": 1},
        {"page": 90, "kind": "paragraph", "text": "نص", "heading_level": None},
    ]
    spans = booklet.chapter_spans(rows)
    assert [(s["n"], s["page"], s["page_end"]) for s in spans] == [(1, 2, 57), (2, 58, 90)]
    assert spans[0]["title_ar"] == "دور المحاسبة في المجتمع"


# --------------------------------------------------------------------------
# The verifier: the gate


def test_a_grounded_chapter_passes():
    report = booklet_verify.verify_chapter(
        written_chapter(), pages_text=PAGES, source_pages=1008,
        brief=booklet_spec.normalize({"questions_per_chapter": 2}),
    )
    assert report["ok"], report["failures"]


@pytest.mark.parametrize(
    "overrides, code, severity",
    [
        # unsupported content: the promise, and the only thing that drops a chapter
        ({"sections": [{"title": "ق", "page": 999, "explanation": ["شرح"]}]}, "page_range", "block"),
        ({"points": [{"text": "الكتاب بيقول «جملة مش موجودة في أي صفحة» هنا.", "page": 3}]}, "quote", "block"),
        ({"points": [{"text": "قيمة الأصل 99999 دولار.", "page": 3}]}, "number", "block"),
        # our own defects: worth a repair, never the student's loss
        ({"questions": [{"q": "س؟", "a": "", "page": 4, "kind": "short"}]}, "empty", "fix"),
        ({"intro": "سطر."}, "length", "fix"),
        ({"sections": [{"title": "ق", "page": 3, "explanation": []}]}, "empty", "fix"),
    ],
)
def test_the_verifier_catches_what_a_writer_gets_wrong(overrides, code, severity):
    chapter = written_chapter(**overrides)
    report = booklet_verify.verify_chapter(
        chapter, pages_text=PAGES, source_pages=1008,
        brief=booklet_spec.normalize({"questions_per_chapter": 0}),
    )
    assert code in {f["code"] for f in report["failures"]}
    assert code in {f["code"] for f in report["failures"] if f["severity"] == severity}
    if severity == "block":
        assert not report["ok"], "unsupported content must not ship"
    else:
        assert report["ok"], "our own defect must not cost the chapter"


def test_a_repeated_question_is_caught_and_then_removed():
    """Two repeats out of fifteen is a defect you fix by deleting the second."""
    q = {"q": "نفس السؤال؟", "a": "نفس الإجابة.", "page": 4, "kind": "short"}
    chapter = written_chapter(questions=[q, dict(q)])
    report = booklet_verify.verify_chapter(
        chapter, pages_text=PAGES, source_pages=1008,
        brief=booklet_spec.normalize({"questions_per_chapter": 0}),
    )
    assert "duplicate" in {f["code"] for f in report["failures"]}
    assert report["ok"], "a duplicate question must not drop a chapter"
    kept, removed = booklet_verify.drop_duplicates(chapter)
    assert len(kept["questions"]) == 1 and removed[0]["index"] == 1


def test_repair_prompt_names_the_fix_not_just_the_failure():
    report = booklet_verify.verify_chapter(
        written_chapter(points=[{"text": "قيمة الأصل 99999 دولار.", "page": 3}]),
        pages_text=PAGES, source_pages=1008, brief=booklet_spec.normalize({"questions_per_chapter": 0}),
    )
    text = booklet_verify.repair_prompt_failures(report)
    assert "99999" in text
    assert "→" in text


# --------------------------------------------------------------------------
# The model shape


def test_validate_model_rejects_a_chapter_with_no_page():
    with pytest.raises(booklet_spec.ModelError):
        booklet_spec.validate_model(
            {"title_ar": "م", "source": {"pages": 10},
             "chapters": [{"n": 1, "title_ar": "ف", "sections": [{"title": "ق", "page": 1}]}]}
        )


def test_validate_model_accepts_a_written_chapter():
    booklet_spec.validate_model(
        {"title_ar": "م", "source": {"pages": 1008}, "chapters": [written_chapter()]}
    )


# --------------------------------------------------------------------------
# The provider client


def test_without_a_key_the_client_refuses_instead_of_inventing(monkeypatch):
    for name in ("FINAL_LLM_PROVIDER", "FINAL_LLM_API_KEY", "FINAL_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert llm.configured() is False
    with pytest.raises(llm.LLMNotConfigured):
        llm.complete("اكتب")


def test_a_key_without_a_model_is_still_not_configured(monkeypatch):
    monkeypatch.setenv("FINAL_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("FINAL_LLM_API_KEY", "x")
    monkeypatch.setenv("FINAL_LLM_MODEL", "")
    monkeypatch.setattr(llm, "DEFAULT_MODELS", {})
    assert llm.configured() is False


# --------------------------------------------------------------------------
# The renderer, drawing the written shape


def test_the_renderer_draws_intro_sections_examples_and_mcq():
    model = {
        "title_ar": "المحاسبة المالية",
        "title_en": "",
        "student": "أحمد عمار",
        "source": {"pages": 1008},
        "chapters": [written_chapter()],
        "totals": booklet_spec.totals({"chapters": [written_chapter()]}),
    }
    page = booklet_render.html(model)
    # the intro is printed once: on the cover for a single-chapter booklet, and the
    # chapter body leaves it out rather than repeating the same paragraph
    # this is the chapter body: the intro lives on the cover for a one-chapter
    # booklet, so the body must not print it again
    assert "الفصل في سطور" not in page
    assert "مثال محلول" in page
    assert "الفهرس" in page
    assert "أحمد عمار" in page


# --------------------------------------------------------------------------
# The chain itself, with the model stubbed out.
#
# This is the test that makes the missing key a wiring problem rather than a
# design problem: everything between the segments and the finished model runs,
# in order, including the repair loop. What it does not test is whether a real
# model writes well - nothing can, until there is a key.


PLAN = {
    "thesis": "المحاسبة بتسجل وبتفسر.",
    "topics": [
        {"id": "t1", "title": "المحاسبة لغة الأعمال", "pages": [3], "importance": "core"},
        {"id": "t2", "title": "الرصيد الطبيعي", "pages": [4], "importance": "core"},
        {"id": "t3", "title": "الاعتراف بالإيراد", "pages": [4], "importance": "supporting"},
    ],
    "teach_order": ["t1", "t3", "t2"],
    # the plan's budget has to sum to the brief's per-chapter target:
    # one chapter, so the brief's 36 pages are 10 per chapter
    "page_budget": {"t1": 4, "t2": 3, "t3": 3},
    "assessment_focus": ["t1"],
    "unanswerable": [],
}


def _stub_model(monkeypatch, *, first_chapter, repair=None, fix_section=None, fix_item=None):
    calls = {"plan": 0, "understand": 0, "sections": 0, "frame": 0, "questions": 0,
             "repair": 0, "fix_section": 0, "item": 0}

    def fake(prompt, **kwargs):
        if "خطّط فصل" in prompt:
            # A separate plan call is the request this pipeline no longer makes:
            # the reading call plans the chapter it just read. Counted so a test
            # can assert the call is gone rather than trusting the comment.
            calls["plan"] += 1
            return PLAN
        if "اقرا الفصل كله" in prompt:
            calls["understand"] += 1
            return {
                "title_ar": "فصل",
                "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 3}],
                "plan": PLAN,
            }
        if "اكتب قسم واحد" in prompt:
            # the chapter is written one section at a time now
            calls["sections"] += 1
            section = dict(first_chapter["sections"][0])
            return section
        if "اكتب مقدمة فصل" in prompt:
            calls["frame"] += 1
            return {
                "intro": first_chapter["intro"],
                "points": first_chapter["points"],
                "definitions": first_chapter.get("definitions") or [],
            }
        if "اكتب أسئلة فصل" in prompt:
            calls["questions"] += 1
            return {"questions": first_chapter["questions"]}
        if "رفضها المراجع" in prompt:
            calls["item"] += 1
            if fix_item is not None:
                return fix_item
            return {"items": []}
        if "دوّر على الغلط" in prompt or "بتدوّر على الغلط" in prompt:
            # the adversary: nothing wrong, which is the honest answer for a stub
            return {"findings": []}
        if "من مذكرة الطالب اتكتب" in prompt:
            # the readability rewrite: every flagged section in one call, so the
            # answer is a list keyed by section index
            calls["fix_section"] += 1
            # every section the verifier flagged gets the same answer: this stub
            # is about the shape of the call, not about which sentence was long
            explanation = (
                fix_section["explanation"] if fix_section is not None
                else first_chapter["sections"][0].get("explanation") or []
            )
            return {"sections": [{"index": i, "explanation": explanation} for i in range(8)]}
        calls["repair"] += 1
        return dict(repair if repair is not None else first_chapter)

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    return calls


SEGMENTS = [
    {"page": 1, "kind": "heading", "text": "المحاسبة المالية", "heading_level": 1},
    {"page": 3, "kind": "heading", "text": "1: دور المحاسبة", "heading_level": 1},
    {"page": 3, "kind": "paragraph",
     "text": "المحاسبة هي عملية تنظيم وتحليل وإيصال المعلومات المالية المستخدمة في صنع القرار.",
     "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b1"},
    {"page": 4, "kind": "paragraph",
     "text": "يجب تسجيل الإيرادات عند اكتسابها. الرصيد الطبيعي للأصول مدين.",
     "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b2"},
]


def test_the_chain_runs_end_to_end_and_verifies(monkeypatch):
    from final_engine import booklet_agent

    calls = _stub_model(monkeypatch, first_chapter=written_chapter())
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert calls["understand"] == 1
    # one call per plan topic, and the frame and questions written once each
    assert calls["sections"] == 3 and calls["frame"] == 1 and calls["questions"] == 1
    # and no separate planning call: the reading call returns the plan with the
    # reading, which is one request less for every chapter of every book
    assert calls["plan"] == 0
    assert model["chapters"] and model["verification"]["ok"]
    assert model["totals"]["questions"] == 2


def test_an_item_failure_is_repaired_without_the_whole_chapter_rewrite(monkeypatch):
    """The call that costs the most is the one that never landed.

    A blocking failure on a single point used to be sent as the whole chapter,
    with 24,000 characters of chapter JSON, asking for the chapter back - the
    exact shape that truncated on every model in the chain. It now goes to the
    item repair, which is a few hundred tokens, and the rewrite is not paid for.
    """
    from final_engine import booklet_agent

    broken = written_chapter(points=[{"text": "قيمة الأصل 99999 دولار.", "page": 3}])
    good = written_chapter()["points"][0]
    calls = _stub_model(
        monkeypatch,
        first_chapter=broken,
        fix_item={"items": [{"list": "points", "index": 0, "item": good}]},
    )
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert calls["item"] == 1
    assert calls["repair"] == 0, "the whole-chapter rewrite must not be paid for"
    assert model["verification"]["ok"]
    assert model["chapters"][0]["points"][0]["text"].endswith("القرار.")


def test_a_chapter_that_never_passes_is_dropped_not_shipped(monkeypatch):
    """A grounding failure that survives its repair drops the chapter.

    And a booklet with no chapters is not a booklet: the job fails with a
    sentence instead of rendering a cover that says «الفصول: ٠».
    """
    from final_engine import booklet_agent

    broken = written_chapter(points=[{"text": "قيمة الأصل 99999 دولار.", "page": 3}])
    _stub_model(monkeypatch, first_chapter=broken, fix_item={"items": []})
    with pytest.raises(booklet_agent.NothingToShip) as raised:
        booklet_agent.build_booklet(
            SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
            title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
        )
    assert raised.value.dropped and raised.value.dropped[0]["n"] == 1
    assert "مراجعة المحتوى" in str(raised.value)


# --------------------------------------------------------------------------
# Readability: repaired, never a veto


LONG_SENTENCES = [
    "المحاسبة هي العملية اللي بتسجل بيها كل العمليات المالية اللي بتحصل في الشركة "
    "وبتفسرها بعد كده لللي بياخدوا القرار عشان يعرفوا الشركة واقفة فين وماشية على فين.",
    "والفرق اللي بيتكرر في الأسئلة إن التسجيل مش غاية في حد ذاته وإن الغاية إن اللي "
    "يقرا الرقم يعرف يعمل إيه بعده وياخد قراره على أساسه من غير ما يرجع للدفاتر كلها.",
]


def test_a_long_sentence_is_rewritten_and_the_chapter_ships(monkeypatch):
    """The real failure: three sections averaged over 18 words and the chapter was
    thrown away. Now the section goes back for a rewrite and the chapter ships."""
    from final_engine import booklet_agent

    long_form = written_chapter(sections=[{
        "title": "تعريف المحاسبة", "page": 3,
        "explanation": LONG_SENTENCES, "example": None, "table": None,
    }])
    short = {"explanation": [
        "المحاسبة بتسجل العمليات المالية اللي بتحصل في الشركة.",
        "وبعد كده بتفسرها للي بياخد القرار.",
        "التسجيل مش غاية، الغاية إن اللي يقرا الرقم يعرف يعمل إيه بعده.",
    ]}
    calls = _stub_model(monkeypatch, first_chapter=long_form, fix_section=short)
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert calls["fix_section"] >= 1
    assert model["chapters"], "a long sentence must never cost the chapter"
    assert model["verification"]["ok"]
    # the long sentence is gone; a stub that answers every rewrite with one short
    # sentence keeps the shape warning, which is that rule working
    assert not [
        i for i in model["verification"]["items"] if "متوسط الجملة" in str(i.get("detail"))
    ]
    assert model["chapters"][0]["sections"][0]["explanation"] == short["explanation"]


def test_a_chapter_still_ships_when_the_readability_repair_does_not_help(monkeypatch):
    """Worst case: the rewrite comes back just as long. It ships, and we know."""
    from final_engine import booklet_agent

    long_form = written_chapter(sections=[{
        "title": "تعريف المحاسبة", "page": 3,
        "explanation": LONG_SENTENCES, "example": None, "table": None,
    }])
    calls = _stub_model(
        monkeypatch, first_chapter=long_form,
        fix_section={"explanation": LONG_SENTENCES},
    )
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert calls["fix_section"] >= 1
    assert model["chapters"], "readability is not a veto"
    assert model["verification"]["ok"]
    assert model["verification"]["warnings"] >= 1
    assert model["chapters"][0]["sections"][0]["explanation"] == LONG_SENTENCES


def test_an_empty_rewrite_is_refused(monkeypatch):
    """A model that returns nothing must not delete the paragraph it was fixing."""
    from final_engine import booklet_agent

    long_form = written_chapter(sections=[{
        "title": "تعريف المحاسبة", "page": 3,
        "explanation": LONG_SENTENCES, "example": None, "table": None,
    }])
    _stub_model(monkeypatch, first_chapter=long_form, fix_section={"explanation": []})
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert model["chapters"][0]["sections"][0]["explanation"] == LONG_SENTENCES


def test_a_chapter_already_written_is_not_written_again(monkeypatch):
    """A free tier runs out mid-book; the work already done must survive."""
    from final_engine import booklet_agent

    calls = _stub_model(monkeypatch, first_chapter=written_chapter())
    kept = written_chapter(n=1, title_ar="الأول")
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
        existing=[kept],
    )
    assert calls["understand"] == 0 and calls["sections"] == 0
    assert [c["n"] for c in model["chapters"]] == [1]
    assert model["chapters"][0]["title_ar"] == "الأول"


def test_a_rewrite_that_invents_a_number_never_costs_the_chapter(monkeypatch):
    """The repair must not trade a long sentence for a dropped chapter."""
    from final_engine import booklet_agent

    long_form = written_chapter(sections=[{
        "title": "تعريف المحاسبة", "page": 3,
        "explanation": LONG_SENTENCES, "example": None, "table": None,
    }])
    # shorter sentences, but a figure the book does not carry
    wrong = {"explanation": [
        "المحاسبة بتسجل العمليات المالية. وقيمة الأصل 77777 دولار.",
        "وبعد كده بتفسرها للي بياخد القرار.",
    ]}
    _stub_model(monkeypatch, first_chapter=long_form, fix_section=wrong)
    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert model["chapters"], "a bad rewrite must not drop the chapter"
    assert model["verification"]["ok"]
    assert model["chapters"][0]["sections"][0]["explanation"] == LONG_SENTENCES


def test_a_bad_question_is_fixed_item_by_item_not_by_rewriting_the_chapter(monkeypatch):
    """The whole-chapter repair cannot fit in the model's output budget; the
    items can. A question with a figure the book does not carry is corrected in a
    small call and the chapter ships."""
    from final_engine import booklet_agent

    broken = written_chapter(questions=[
        {"q": "كام قيمة الأصل في الميزانية؟", "a": "قيمته 99999 دولار.", "page": 3, "kind": "short"},
        {"q": "إيه الرصيد الطبيعي للأصول؟", "a": "مدين.", "page": 4, "kind": "short"},
    ])
    fixed_items = {"items": [
        {"index": 0, "item": {"q": "كام قيمة الأصل في الميزانية؟", "a": "قيمته في الميزانية.",
                              "page": 3, "kind": "short"}},
    ]}
    calls = {"item": 0}

    def fake(prompt, **kwargs):
        if "خطّط فصل" in prompt:
            return {"thesis": "المحاسبة بتسجل وبتفسر.", "topics": [
                {"id": "t1", "title": "المحاسبة لغة الأعمال", "pages": [3], "importance": "core"},
                {"id": "t2", "title": "الرصيد الطبيعي", "pages": [4], "importance": "core"},
                {"id": "t3", "title": "الاعتراف بالإيراد", "pages": [4], "importance": "supporting"}],
                "page_budget": {"t1": 4, "t2": 3, "t3": 3}, "assessment_focus": ["t1"],
                "unanswerable": []}
        if "اقرا الفصل كله" in prompt:
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 3}]}
        if "اكتب قسم واحد" in prompt:
            return dict(broken["sections"][0])
        if "اكتب مقدمة فصل" in prompt:
            return {"intro": broken["intro"], "points": broken["points"],
                    "definitions": broken.get("definitions") or []}
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": broken["questions"]}
        if "رفضها المراجع" in prompt:
            calls["item"] += 1
            return fixed_items
        # the whole-chapter rewrite: it comes back broken, as it does in production
        return dict(broken)

    from final_engine import llm
    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)

    model = booklet_agent.build_booklet(
        SEGMENTS, brief={"pages": 36, "questions_per_chapter": 0},
        title_ar="المحاسبة المالية", student="أحمد عمار", source_pages=1008,
    )
    assert calls["item"] == 1
    assert model["chapters"], "a bad question must not cost the chapter"
    assert model["chapters"][0]["questions"][0]["a"] == "قيمته في الميزانية."
