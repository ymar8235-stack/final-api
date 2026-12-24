"""The hybrid: the model explains, the book supplies the questions.

The chapter is written by the model-first chain as it always was, and its
questions are replaced by a set asked of the book's own text for the chapter's
pages. Every lifted question passes the same gate the generated ones get - a page
inside the chapter, no markup, no mirrored text, a stem that ends in a question -
and a set that comes back short says so instead of padding itself.
"""

from __future__ import annotations

from final_engine import booklet_agent


BODY = (
    "المحاسبة هي فن تسجيل وتحليل وتفسير العمليات المالية بهدف اعداد القوائم "
    "المالية التي تحتاجها ادارة المشروع في اتخاذ قراراتها."
)


def _seg(page: int, text: str, kind: str = "paragraph") -> dict:
    return {
        "page": page,
        "kind": kind,
        "text": text,
        "reading_order": 0,
        "bbox": [50.0, 700.0, 500.0, 715.0],
    }


def _book() -> list[dict]:
    units = [
        ("الوحدة الأولى: الارتباط والانحدار", "٦", 6),
        ("الوحدة الثانية: مقاييس متقدمة في الاحصاء", "٣٠", 30),
        ("الوحدة الثالثة: التوزيعات الاحتمالية", "٥٢", 52),
        ("الوحدة الرابعة: الاحصاء الاستدلالي", "٨٨", 88),
        ("الوحدة الخامسة: التطبيقات", "١٢٠", 120),
    ]
    segments: list[dict] = []
    for title, printed, _ in units:
        segments.append(_seg(4, title, kind="heading"))
        segments.append(_seg(4, f"{printed} ˅˅˅˅˅˅˅˅˅˅"))
    for title, _, body_page in units:
        segments.append(_seg(body_page, title, kind="heading"))
    segments.append(_seg(53, BODY))
    segments.append(_seg(80, BODY))
    return segments


def _chapter_with_questions():
    return {
        "n": 3,
        "title_ar": "الوحدة الثالثة",
        "page_start": 52,
        "page_end": 87,
        "intro": "الفصل عن الاحتمال.",
        "sections": [{"title": "قسم", "page": 54, "explanation": ["شرح كافٍ للقسم هنا."]}],
        "points": [],
        "definitions": [],
        "questions": [{"n": 1, "kind": "short", "q": "سؤال من الموديل؟", "a": "جواب", "page": 54}],
        "answer_key": "",
    }


def test_lifted_questions_replace_the_models_and_failures_are_dropped(monkeypatch):
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    monkeypatch.setattr(booklet_agent, "write_chapter", lambda **kw: (_chapter_with_questions(), {
        "ok": True, "failures": [], "blocking": [], "warnings": [], "chapter": kw["n"],
    }))
    lifted = {
        "questions": [
            {"q": "ما هو تعريف المحاسبة؟", "a": "فن تسجيل وتحليل.", "page": 54},
            {"q": "ما هي فروع المحاسبة؟", "a": "مالية وإدارية.", "page": 60},
            {"q": "ما هو تعريف المحاسبة؟", "a": "مكرر.", "page": 54},
            {"q": "سؤال من بره الفصل؟", "a": "لا.", "page": 140},
            {"q": "تعريف (SC \\cap BS)؟", "a": "لا.", "page": 54},
            {"q": "جملة مش سؤال", "a": "لا.", "page": 54},
            {"q": "اذكر ثلاثة من فروع المحاسبة؟", "a": "مالية، إدارية، حكومية.", "page": 61},
            {"q": "ما الفرق بين المحاسبة والتدقيق؟", "a": "الأولى تسجل.", "page": 62},
            {"q": "لماذا نحتاج القوائم المالية؟", "a": "لاتخاذ القرارات.", "page": 63},
        ]
    }
    monkeypatch.setattr(booklet_agent.llm, "complete_json", lambda *a, **k: lifted)

    model = booklet_agent.build_booklet(
        _book(), title_ar="الإحصاء", student="طالب", source_pages=148,
        chapters=[3], questions_from_book=True, questions_wanted=8,
    )
    chapter = model["chapters"][0]
    stems = [q["q"] for q in chapter["questions"]]
    assert "سؤال من الموديل؟" not in stems
    assert all("\\" not in s for s in stems)
    assert "جملة مش سؤال" not in stems
    assert "سؤال من بره الفصل؟" not in stems
    assert all(52 <= q["page"] <= 87 for q in chapter["questions"])
    assert chapter["answer_key"]


def test_a_short_lifted_set_leaves_the_models_questions_in_place(monkeypatch):
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    monkeypatch.setattr(booklet_agent, "write_chapter", lambda **kw: (_chapter_with_questions(), {
        "ok": True, "failures": [], "blocking": [], "warnings": [], "chapter": kw["n"],
    }))
    monkeypatch.setattr(
        booklet_agent.llm,
        "complete_json",
        lambda *a, **k: {"questions": [{"q": "سؤال واحد بس؟", "a": "جواب", "page": 54}]},
    )
    model = booklet_agent.build_booklet(
        _book(), title_ar="الإحصاء", student="طالب", source_pages=148,
        chapters=[3], questions_from_book=True, questions_wanted=8,
    )
    chapter = model["chapters"][0]
    assert [q["q"] for q in chapter["questions"]] == ["سؤال من الموديل؟"]


def test_the_hybrid_does_not_ask_the_model_for_questions(monkeypatch):
    """The verifier must not demand a set the book is about to supply.

    A rebuilt chapter carrying the book's own question bank was dropped for
    «0 سؤالًا بدل 15» before the bank was attached: the writer was still asked
    for fifteen, and the verifier checked for them first.
    """
    monkeypatch.setattr(booklet_agent.llm, "configured", lambda: True)
    monkeypatch.setattr(booklet_agent.llm, "provider_label", lambda: "stub")
    seen: dict = {}

    def fake_write_chapter(**kw):
        seen.update(kw)
        return (
            {
                "n": kw["n"], "title_ar": kw["title_ar"], "page_start": kw["page_start"],
                "page_end": kw["page_end"], "intro": "مقدمة.", "sections": [],
                "points": [], "definitions": [], "questions": [], "answer_key": "",
            },
            {"ok": True, "failures": [], "blocking": [], "warnings": [], "chapter": kw["n"]},
        )

    monkeypatch.setattr(booklet_agent, "write_chapter", fake_write_chapter)
    monkeypatch.setattr(
        booklet_agent.llm, "complete_json",
        lambda *a, **k: {"questions": [
            {"q": f"سؤال رقم {i}؟", "a": "جواب", "page": 54} for i in range(1, 7)
        ]},
    )
    booklet_agent.build_booklet(
        _book(), title_ar="الإحصاء", student="طالب", source_pages=148,
        chapters=[3], questions_from_book=True, questions_wanted=6,
        brief={"questions_per_chapter": 15},
    )
    assert seen["brief"]["questions_per_chapter"] == 0, seen["brief"]


def test_a_word_one_edit_from_the_books_own_word_is_a_corruption():
    """«منحماً» where the book prints «متهماً» is a bad lift, not a new word.

    The gate is a near miss rather than a membership test: a question's framing
    words need not appear in the body, so "unknown" alone would drop good
    questions, and a dictionary would fight the book's own technical terms.
    """
    from final_engine.booklet_agent import question_problem, source_words

    words = source_words(
        "المحاسبة هي فن تسجيل وتحليل العمليات المالية، ويُعتبر المحاسب القانوني "
        "متهماً إذا خبى الحقائق أو ضلل المستخدمين."
    )
    assert question_problem("ما هو تعريف المحاسبة كما ورد في الكتاب؟", 1, 1, 6, words=words) is None
    assert question_problem("متى يُعتبر المحاسب القانوني متهماً قانونياً؟", 1, 1, 6, words=words) is None
    reason = question_problem("متى يُعتبر المحاسب القانوني متهما قانونياً؟", 1, 1, 6, words=words)
    assert reason is None
    # one letter wrong in a word the book prints
    assert question_problem("ما هو تعريف المحاسبةة في الكتاب؟", 1, 1, 6, words=words) is not None
