"""The store gate: what may be the only copy we ever serve.

A booklet built on request is a draft - the next run replaces it and a defect
costs one download. A chapter in the store is the chapter, for every student of
that book, for as long as the entry lives. So the gate asks a different question
from the verifier's: not "is this grounded in the book" but "is this complete
enough to keep".

Every check here is a defect read off a real page: an objective the plan promised
and the chapter never taught, a definitions card clipped off the page, four
objectives printed twice, a question carrying a word that is not Arabic.
"""

from __future__ import annotations

from final_engine import booklet_admission as admission


def _section(title: str, *, sentences: int = 3, example=None, table=None) -> dict:
    return {
        "title": title,
        "page": 4,
        "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم. "
                        "وبعد التسجيل بتحول الأرقام لمعلومة. "
                        "والمعلومة دي هي اللي بيتبنى عليها القرار."][:1] if sentences == 3
        else ["جملة واحدة بس."],
        "example": example,
        "table": table,
    }


def _question(n: int = 1, *, answer: str = "لأنها بتفسر الرقم.", page=4) -> dict:
    return {"q": f"سؤال رقم {n}؟", "a": answer, "page": page, "kind": "short"}


def _chapter(**over) -> dict:
    base = {
        "n": 1,
        "title_ar": "دور المحاسبة",
        "page_start": 4,
        "page_end": 6,
        "intro": "الفصل ده بيشرح المحاسبة كعملية بتسجل وبتفسر.",
        "sections": [_section("تعريف المحاسبة"), _section("الرصيد الطبيعي")],
        "points": [{"text": "الرقم لوحده مش معلومة.", "page": 4}],
        "definitions": [{"term": "المحاسبة", "text": "عملية تنظيم المعلومات المالية.", "page": 4}],
        "questions": [_question(i) for i in range(1, 10)],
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


def test_a_complete_chapter_is_admitted_with_nothing_to_say():
    verdict = admission.admit(_chapter(), brief=BRIEF)
    assert verdict["admitted"] is True, verdict["reasons"]
    assert verdict["reasons"] == []
    assert admission.why_not(verdict) == ""
    assert verdict["checks"]["questions"] == 9


def test_a_planned_topic_nobody_taught_is_not_storable():
    """The plan is the promise; the sections are the delivery."""
    chapter = _chapter()
    chapter["plan"]["topics"].append(
        {"id": "t3", "title": "الاعتراف بالإيراد", "pages": [6], "importance": "core"}
    )
    verdict = admission.admit(chapter, brief=BRIEF)
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["topic_not_taught"]
    assert "الاعتراف بالإيراد" in verdict["reasons"][0]["detail"]


def test_a_topic_split_across_two_sections_counts_as_taught():
    """A topic split by the section writer comes back titled «(١ من ٢)»."""
    chapter = _chapter(sections=[
        _section("تعريف المحاسبة (١ من ٢)"),
        _section("تعريف المحاسبة (٢ من ٢)"),
        _section("الرصيد الطبيعي"),
    ])
    assert admission.admit(chapter, brief=BRIEF)["admitted"] is True


def test_thirteen_of_fifteen_is_a_question_bank_and_four_is_not():
    """The hybrid path lifts the book's own questions, and the book has thirteen.

    A threshold that demands the fifteen the brief asked for would reject the
    chapter that works. A threshold that accepts four accepts a chapter that ran
    out of room.
    """
    enough = _chapter(questions=[_question(i) for i in range(1, 14)])
    assert admission.admit(enough, brief=BRIEF)["admitted"] is True

    thin = _chapter(questions=[_question(i) for i in range(1, 5)])
    verdict = admission.admit(thin, brief=BRIEF)
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["too_few_questions"]
    assert verdict["checks"]["questions_required"] == 9


def test_a_one_sentence_section_is_a_fragment_unless_it_carries_more():
    """Twenty one-sentence lines read as a summary dump and leave the page empty.

    A section whose one sentence introduces a worked example or a table is not a
    fragment: the sentence is a lead-in and the section teaches with the rest.
    """
    bare = _chapter(sections=[
        _section("تعريف المحاسبة", sentences=1),
        _section("الرصيد الطبيعي"),
    ])
    verdict = admission.admit(bare, brief=BRIEF)
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["fragment_section"]

    with_example = _chapter(sections=[
        _section("تعريف المحاسبة", sentences=1, example={"prompt": "قيد", "steps": [], "result": "x"}),
        _section("الرصيد الطبيعي"),
    ])
    assert admission.admit(with_example, brief=BRIEF)["admitted"] is True


def test_a_question_without_an_answer_or_without_a_page_is_not_storable():
    no_answer = _chapter(questions=[_question(i) for i in range(1, 10)] + [_question(10, answer="")])
    verdict = admission.admit(no_answer, brief=BRIEF)
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["question_without_answer"]
    assert verdict["reasons"][0]["where"] == "questions[9]"

    no_page = _chapter(questions=[_question(i) for i in range(1, 10)] + [_question(10, page=None)])
    verdict = admission.admit(no_page, brief=BRIEF)
    assert [r["code"] for r in verdict["reasons"]] == ["question_without_answer"]
    assert "page" in verdict["reasons"][0]["detail"]


def test_the_same_objective_twice_is_not_storable():
    """Four objectives printed twice is what the page showed; the store keeps it
    forever, so the belt is here even though `drop_duplicates` runs first."""
    chapter = _chapter()
    chapter["points"] = [
        {"text": "الرقم لوحده مش معلومة.", "page": 4},
        {"text": "الرقم لوحده مش معلومة.", "page": 4},
    ]
    verdict = admission.admit(chapter, brief=BRIEF)
    assert [r["code"] for r in verdict["reasons"]] == ["printed_twice"]
    assert verdict["reasons"][0]["where"] == "points[1]"


def test_a_chapter_with_no_sections_is_not_thin_it_is_empty():
    verdict = admission.admit(_chapter(sections=[]), brief=BRIEF)
    codes = [r["code"] for r in verdict["reasons"]]
    assert "no_sections" in codes
    assert codes.count("topic_not_taught") == 2


def test_every_reason_is_named_not_just_counted():
    """An operator reading a parked chapter has to know which objective and why."""
    chapter = _chapter(
        sections=[_section("تعريف المحاسبة", sentences=1)],
        questions=[_question(1, answer="")],
    )
    verdict = admission.admit(chapter, brief=BRIEF)
    codes = [r["code"] for r in verdict["reasons"]]
    assert set(codes) == {"fragment_section", "topic_not_taught", "too_few_questions",
                          "question_without_answer"}
    line = admission.why_not(verdict)
    assert "fragment_section at sections[0]" in line
    assert "too_few_questions" in line


def test_the_booklet_records_the_verdict_for_every_chapter(monkeypatch):
    """A verdict nobody can see is a gate that is not there.

    The pipeline records it now, on the chapter and in the verification block, so
    the first fill can be measured against it before anything is kept.
    """
    from final_engine import booklet_agent, llm

    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "provider_label", lambda: "stub")
    thin = _chapter(questions=[_question(1)])

    def fake_write_chapter(**_kwargs):
        return dict(thin), {"ok": True, "failures": [], "blocking": [], "warnings": []}

    monkeypatch.setattr(booklet_agent, "write_chapter", fake_write_chapter)
    segments = [
        {"page": 1, "kind": "heading", "text": "المحاسبة المالية", "heading_level": 1},
        {"page": 3, "kind": "heading", "text": "1: دور المحاسبة", "heading_level": 1},
        {"page": 3, "kind": "paragraph", "text": "المحاسبة عملية تنظيم وتحليل وإيصال المعلومات المالية.",
         "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b1"},
        {"page": 4, "kind": "paragraph", "text": "يجب تسجيل الإيرادات عند اكتسابها.",
         "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b2"},
    ]
    model = booklet_agent.build_booklet(
        segments,
        brief={"pages": 6, "chapters": 1, "questions_per_chapter": 15},
        title_ar="المحاسبة", student="", source_pages=6,
    )
    chapter = model["chapters"][0]
    assert chapter["admission"]["admitted"] is False
    assert model["verification"]["admitted"] == 0
    assert model["verification"]["not_admitted"][0]["n"] == 1
    assert "too_few_questions" in model["verification"]["not_admitted"][0]["why"]


def test_a_chapter_whose_render_goes_outside_the_page_is_not_storable():
    """The gate cannot see the page, so the renderer's verdict is part of it.

    A definitions card clipped off the left margin is a box whose x went negative;
    a table past the right edge is a box wider than the content width. The
    renderer knows both, and a chapter is admitted on both gates or not at all.
    """
    chapter = _chapter()
    assert admission.admit(chapter, brief=BRIEF)["admitted"] is True

    refused = admission.admit(
        chapter,
        brief=BRIEF,
        render={"ok": False, "problems": ["definitions card x=-12.0 outside 0..595"]},
    )
    assert refused["admitted"] is False
    assert [r["code"] for r in refused["reasons"]] == ["render_out_of_bounds"]
    assert "x=-12.0" in refused["reasons"][0]["detail"]

    passed = admission.admit(chapter, brief=BRIEF, render={"ok": True, "problems": []})
    assert passed["admitted"] is True
    assert passed["checks"]["rendered"] is True


def test_an_unrendered_chapter_says_so_instead_of_looking_admitted():
    """No render verdict is not a pass: the row has to show it was never looked at."""
    verdict = admission.admit(_chapter(), brief=BRIEF)
    assert verdict["checks"]["rendered"] is False


def test_a_chapter_that_contradicts_itself_is_never_storable():
    """The worst defect found tonight, and it is not a rendering problem.

    Two consecutive lines from a real page: the same condition, «يسمى الارتباط
    طرديًا» and «يسمى الارتباط عكسيًا». A student who reads only the first learns
    that inverse correlation is called direct - a booklet that makes him worse off
    for having read it, and one the store would serve to everyone.
    """
    chapter = _chapter(sections=[
        _section("تعريف المحاسبة"),
        {
            "title": "شكل الانتشار",
            "page": 8,
            "explanation": [
                "إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان، "
                "يسمى الارتباط طرديًا (ص ٨).",
                "إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان، "
                "يسمى الارتباط عكسيًا (ص ٨).",
            ],
        },
        _section("الرصيد الطبيعي"),
    ])
    verdict = admission.admit(chapter, brief=BRIEF)
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["contradicts_itself"]
    assert "sections[1]" in verdict["reasons"][0]["detail"]


def test_two_sentences_that_agree_are_not_a_contradiction():
    """The check must not refuse a chapter that says the same true thing twice."""
    chapter = _chapter(sections=[
        _section("تعريف المحاسبة"),
        {
            "title": "شكل الانتشار",
            "page": 8,
            "explanation": [
                "إذا تغير المتغيران في نفس الاتجاه يسمى الارتباط طرديًا (ص ٨).",
                "الارتباط الطردي معناه أن المتغيرين بيتحركوا في نفس الاتجاه (ص ٨).",
            ],
        },
        _section("الرصيد الطبيعي"),
    ])
    assert admission.contradictions(chapter) == []


def test_a_page_citation_does_not_hide_a_contradiction():
    """The citation is stripped before comparing: «(ص ٨)» is not a difference."""
    one = {"sections": [{"title": "x", "page": 8, "explanation": [
        "يسمى الارتباط طرديًا عندما يزيد المتغيران مع بعض (ص ٨)."]}]}
    two = {"sections": [{"title": "x", "page": 8, "explanation": [
        "يسمى الارتباط عكسيًا عندما يزيد المتغيران مع بعض (ص ١٢)."]}]}
    assert admission.contradictions(one) == []
    assert len(admission.contradictions(two)) == 0
    both = {"sections": [{"title": "x", "page": 8, "explanation": [
        "يسمى الارتباط طرديًا عندما يزيد المتغيران مع بعض (ص ٨).",
        "يسمى الارتباط عكسيًا عندما يزيد المتغيران مع بعض (ص ١٢).",
    ]}]}
    assert len(admission.contradictions(both)) == 1


def test_two_different_strengths_are_not_a_contradiction():
    """The failure mode of this gate: folding two true statements into a refusal.

    «الارتباط التام» and «الارتباط الضعيف» are two different things described in
    two different sentences. A pair list that treats them as opposites would refuse
    a chapter that is right, and a gate that refuses good chapters costs one each
    time it fires wrongly.
    """
    chapter = _chapter(sections=[
        _section("تعريف المحاسبة"),
        {
            "title": "قوة الارتباط",
            "page": 8,
            "explanation": [
                "الارتباط الطردي التام معناه أن المتغيرين بيتحركوا مع بعض بنفس النسبة (ص ٨).",
                "الارتباط الطردي الضعيف معناه أن المتغيرين بيتحركوا مع بعض بنفس النسبة (ص ٨).",
            ],
        },
    ])
    assert admission.contradictions(chapter) == []


def _contradicting_chapter() -> dict:
    return _chapter(sections=[
        _section("تعريف المحاسبة"),
        {
            "title": "شكل الانتشار",
            "page": 5,
            "explanation": [
                "إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان يسمى الارتباط طرديًا.",
                "إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان يسمى الارتباط عكسيًا.",
            ],
            "table": {
                "caption": "مقارنة أنواع الارتباط",
                "header": ["نوع الارتباط", "المعنى"],
                "rows": [["طردي", "المتغيران بيتحركوا في نفس الاتجاه"],
                         ["عكسي", "المتغيران بيتحركوا في اتجاهين متعاكسين"]],
                "page": 5,
            },
        },
    ])


def test_a_contradiction_is_repaired_against_the_chapters_own_table(monkeypatch):
    """A faithful chapter of a book with a typo in it must not be unfillable.

    The repair is told to settle it from the chapter's own material - here the
    table that says direct means both move the same way - and to rewrite only the
    wrong sentence, with the smallest change.
    """
    from final_engine import booklet_agent, llm

    chapter = _contradicting_chapter()
    findings = admission.contradictions(chapter)
    assert len(findings) == 1

    prompts_seen: list[str] = []

    def fake(prompt, **kwargs):
        prompts_seen.append(prompt)
        return {
            "wrong": "إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان يسمى الارتباط طرديًا.",
            "fixed": "إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان يسمى الارتباط عكسيًا.",
            "why": "الجدول بيقول إن الطردي لما الاتنين يتحركوا في نفس الاتجاه",
        }

    monkeypatch.setattr(llm, "complete_json", fake)
    fixed, report = booklet_agent._repair_contradiction(
        chapter, findings,
        pages_map={5: "المحاسبة عملية تنظيم. الارتباط الطردي لما الاتنين يزيدوا مع بعض. "
                     "الارتباط العكسي لما واحد يزيد والتاني ينقص."},
        source_pages=6, brief={"questions_per_chapter": 15},
    )
    assert report.get("contradiction_fixed") == 1, report
    assert admission.contradictions(fixed) == []
    # the evidence it was given is the chapter's own table, not the open question
    assert "الجدول" in prompts_seen[0] or "طردي" in prompts_seen[0]


def test_a_contradiction_the_book_does_not_settle_is_left_for_a_person(monkeypatch):
    """Guessing a label is how a booklet teaches the wrong one twice instead of
    once. An unsettled contradiction stays, is recorded, and the store refuses."""
    from final_engine import booklet_agent, llm

    chapter = _contradicting_chapter()
    findings = admission.contradictions(chapter)
    monkeypatch.setattr(llm, "complete_json", lambda prompt, **kw: {"wrong": "", "fixed": ""})
    kept, report = booklet_agent._repair_contradiction(
        chapter, findings, pages_map={5: "نص"}, source_pages=6, brief={},
    )
    assert kept["sections"][1]["explanation"] == chapter["sections"][1]["explanation"]
    assert report.get("contradiction_unresolved")
    assert admission.admit(kept, brief=BRIEF)["admitted"] is False


def test_the_adversary_can_only_refuse_with_a_quote_that_is_in_the_chapter(monkeypatch):
    """The gate most likely to do harm, so its quotes are checked.

    A model that half-remembers a sentence and calls it a contradiction must not
    be able to stop a chapter from being stored. Both quotes have to be verbatim
    substrings of the chapter; a finding that fails that is discarded and counted.
    """
    from final_engine import booklet_agent, llm

    chapter = _chapter()
    # the reader needs a chapter with enough prose to judge; below forty words it
    # is not asked at all
    chapter["sections"][0]["explanation"].append(
        "المحاسبة بتسجل كل عملية مالية بتحصل في الشركة في دفتر منظم. "
        "وبعد ما تتسجل، بتتحول الأرقام لمعلومة يقدر اللي بياخد القرار يفهمها. "
        "والمعلومة دي هي اللي بيتبنى عليها القرار في آخر الشهر."
    )
    real = chapter["sections"][0]["explanation"][0].split(".")[0]

    replies = {
        "invented": {"findings": [{"statement": "المحاسبة مش بتسجل أي عملية مالية خالص.",
                                   "kind": "contradiction",
                                   "against": "المحاسبة بتسجل العملية المالية.",
                                   "why": "نفي"}]},
        "invented_against": {"findings": [{"statement": real,
                                           "kind": "contradiction",
                                           "against": "جملة مش موجودة في المذكرة خالص ولا في الكتاب",
                                           "why": "بتخالف جملة مش موجودة"}]},
        "real": {"findings": [{"statement": real,
                               "kind": "unsupported",
                               "against": "الكتاب مبيقولش كده في الصفحة ٤",
                               "why": "الكتاب مش بيدعم الجملة دي"}]},
    }
    for name, reply in replies.items():
        monkeypatch.setattr(llm, "complete_json", lambda prompt, _r=reply, **kw: _r)
        findings, discarded = booklet_agent.adversary(
            chapter, source_text="نص الكتاب عن المحاسبة والعمليات المالية."
        )
        if name in ("invented", "invented_against"):
            assert findings == [] and discarded == 1, "an invented quote must not survive"
        else:
            assert len(findings) == 1 and discarded == 0


def test_a_verified_finding_is_what_refuses_the_chapter():
    chapter = _chapter()
    verdict = admission.admit(
        chapter,
        brief=BRIEF,
        findings=[{"statement": "المحاسبة بتسجل العملية المالية في دفتر منظم.",
                   "kind": "unsupported",
                   "against": "ص ٤",
                   "why": "الكتاب مبيقولش إن الدفتر منظم"}],
    )
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["contradicts_or_unsupported"]
    # and with no findings the same chapter is admitted
    assert admission.admit(chapter, brief=BRIEF, findings=[])["admitted"] is True


def test_two_true_properties_of_a_coefficient_are_not_a_contradiction():
    """A false refusal found on the real statistics chapter, not invented.

    It says both «القيمة ١ هي أعلى قيمة للارتباط الطردي» and «... للارتباط العكسي»,
    and both are true: 1 is the maximum for either sign. The pair folds, the
    sentences become identical, and a gate that stops there costs the chapter for
    nothing. What makes the real defect a defect is that it states a *label* -
    «يسمى الارتباط طرديًا» - so the check only folds a sentence that names one.
    """
    chapter = _chapter(sections=[
        _section("تعريف المحاسبة"),
        {
            "title": "معامل الارتباط",
            "page": 5,
            "explanation": [
                "القيمة ١ هي أعلى قيمة للارتباط الطردي عندنا.",
                "القيمة ١ هي أعلى قيمة للارتباط العكسي عندنا.",
            ],
        },
    ])
    assert admission.contradictions(chapter) == []


def test_a_chapter_with_prose_and_no_plan_cannot_be_checked_and_is_refused():
    """A completeness gate cannot pass a chapter it cannot check.

    The plan is what the chapter promises; without it there is nothing to compare
    the sections to, and in a store that is served for as long as the entry lives
    "we cannot check it" is a refusal.
    """
    chapter = _chapter()
    chapter["plan"] = {"thesis": "المحاسبة لغة القرار.", "topics": []}
    verdict = admission.admit(chapter, brief=BRIEF)
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["plan_missing"]


# ---------------------------------------------------------------------------
# the two fields nothing checked
#
# A definition or a point prints in the student's booklet beside everything that
# was checked, so an English one with a page that does not hold reads exactly like
# a real one. The 24 Dec chapter of the statistics book carried five English
# definitions and five English points, none of whose sentences exists anywhere in
# the 148-page book.


def test_an_english_definition_is_not_storable():
    chapter = _chapter(definitions=[
        {"term": "Correlation", "text": "The degree of association between two variables.", "page": 4},
    ])
    verdict = admission.admit(chapter, brief=BRIEF, render={"ok": True, "problems": []})
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["definition_not_arabic"]
    assert verdict["checks"]["definitions"] == 1


def test_an_english_point_is_not_storable():
    chapter = _chapter(points=[
        {"text": "Scatter plots are used to visualize the relationship between two variables.", "page": 4},
    ])
    verdict = admission.admit(chapter, brief=BRIEF, render={"ok": True, "problems": []})
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["point_not_arabic"]


def test_a_definition_citing_a_page_outside_the_chapter_is_not_storable():
    chapter = _chapter(definitions=[
        {"term": "المحاسبة", "text": "عملية تنظيم المعلومات المالية.", "page": 90},
    ])
    verdict = admission.admit(chapter, brief=BRIEF, render={"ok": True, "problems": []})
    assert verdict["admitted"] is False
    assert [r["code"] for r in verdict["reasons"]] == ["definition_page_outside"]


def test_an_english_term_with_an_arabic_definition_is_storable():
    """The book's own glossary prints «Correlation» and «Regression». A term is a
    heading, and a heading in English is allowed; the definition is not."""
    chapter = _chapter(definitions=[
        {"term": "Correlation", "text": "درجة الارتباط بين متغيرين، بمعامل بين سالب واحد وواحد.", "page": 5},
        {"term": "Regression", "text": "أسلوب إحصائي لتقدير قيمة متغير بمعلومية متغير تاني.", "page": 6},
    ])
    verdict = admission.admit(chapter, brief=BRIEF, render={"ok": True, "problems": []})
    assert verdict["admitted"] is True, verdict["reasons"]
