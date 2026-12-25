"""Chapter-on-demand: the tests that catch a student paying twice.

The whole point of the two-way caching rule is that a free quota is not spent on
work already done. The output looks identical whether a chapter was reused or
rebuilt, so every test here counts model calls rather than inspecting prose, and
the one query test checks which row the service asks the database for. That
branch returns the wrong booklet and still looks correct on the page.
"""

from __future__ import annotations

import uuid

import pytest

from final_engine import booklet_agent, booklet_spec, llm


SEGMENTS = []
for n, (start, end) in enumerate([(1, 2), (3, 4), (5, 6)], start=1):
    SEGMENTS.append(
        {"page": start, "kind": "heading", "text": f"{n}: فصل {n}", "heading_level": 1}
    )
    for page in (start, end):
        SEGMENTS.append(
            {
                "page": page,
                "kind": "paragraph",
                "text": "المحاسبة هي عملية تنظيم وتحليل وإيصال المعلومات المالية المستخدمة في صنع القرار.",
                "bbox": [10, 10, 500, 30],
                "reading_order": 1,
                "heading_level": None,
                "block_id": f"b{n}-{page}",
            }
        )


def _chapter(n: int, start: int | None = None) -> dict:
    start = start if start is not None else {1: 1, 2: 3, 3: 5}[n]
    return {
        "n": n,
        "title_ar": f"فصل {n}",
        "title_en": "",
        "page_start": start,
        "page_end": start + 1,
        "intro": (
            "الفصل ده بيشرح فكرة واحدة بسيطة، وهي إن المحاسبة بتسجل اللي حصل فعلًا. "
            "وبعد ما تسجله، بتفسره للطالب اللي محتاج يفهم قرار الشركة. "
            "والفصل اللي بعده هيبني على الفكرة دي، فخد وقتك فيها."
        ),
        "sections": [
            {
                "title": "قسم",
                "page": start,
                "explanation": [
                    "المحاسبة لغة بتتكلم بيها الشركة عن فلوسها. كل رقم في الدفاتر وراه حدث حصل، "
                    "وكل حدث ليه أثر على صورة الشركة اللي بيشوفها صاحبها والمستثمر. "
                    "لما الطالب يفهم الفكرة دي، يبقى قادر يقرا أي قايمة حسابات قدامه.",
                    "والفرق اللي بيتكرر في الأسئلة إن التسجيل مش غاية، الغاية إن اللي يقرا الرقم "
                    "يعرف يعمل إيه بعده. يعني المحاسبة بتوصل معلومة تصلح لصنع قرار، "
                    "ومش مجرد دفتر بيتكتب فيه كل اللي حصل.",
                ],
            }
        ],
        "points": [{"text": "المحاسبة بتسجل وبتفسر، مش بتسجل وخلاص.", "page": start}],
        "definitions": [{"term": "المحاسبة", "text": "عملية تنظيم وتحليل وإيصال المعلومات المالية.", "page": start}],
        "questions": [],
    }


def _stub(monkeypatch):
    """A model that answers every prompt, counting the ones that cost writing."""
    calls = {"plan": 0, "understand": 0, "sections": 0, "section_pages": [], "written": []}

    def fake(prompt, **kwargs):
        if "خطّط فصل" in prompt:
            calls["plan"] += 1
            return {
                "thesis": "فكرة واحدة.",
                "topics": [
                    {"id": "t1", "title": "أ", "pages": [1], "importance": "core"},
                    {"id": "t2", "title": "ب", "pages": [1], "importance": "supporting"},
                    {"id": "t3", "title": "ج", "pages": [1], "importance": "context"},
                ],
                "teach_order": ["t1", "t2", "t3"],
                "page_budget": {"t1": 2, "t2": 2, "t3": 2},
                "assessment_focus": ["t1"],
                "unanswerable": [],
            }
        if "اقرا الفصل كله" in prompt:
            calls["understand"] += 1
            return {"title_ar": "فصل", "main_ideas": [{"idea": "فكرة", "why": "لأنها", "page": 1}]}
        import re as _re

        if "اكتب قسم واحد" in prompt:
            # one call per section now: the section carries its own schema
            calls["sections"] += 1
            n = int(_re.search(r'الفصل (\d+) من المذكرة', prompt).group(1))
            start = int(_re.search(r'"page":\s*(\d+)', prompt).group(1))
            calls["section_pages"].append(start)
            calls["written"].append(n)
            return dict(_chapter(n, start)["sections"][0])
        if "اكتب مقدمة فصل" in prompt:
            chapter = _chapter(1, 1)
            return {"intro": chapter["intro"], "points": chapter["points"],
                    "definitions": chapter["definitions"]}
        if "اكتب أسئلة فصل" in prompt:
            return {"questions": []}
        if "دوّر على الغلط" in prompt or "بتدوّر على الغلط" in prompt:
            # the adversary that runs at admission: nothing wrong
            return {"findings": []}
        # the repair prompt carries the chapter it is repairing
        n = int(_re.search(r'"n":\s*(\d+)', prompt).group(1))
        start = int(_re.search(r'"page_start":\s*(\d+)', prompt).group(1))
        calls["written"].append(n)
        return _chapter(n, start)

    monkeypatch.setattr(llm, "complete_json", fake)
    monkeypatch.setattr(llm, "configured", lambda: True)
    return calls


BRIEF = {"pages": 18, "chapters": 3, "questions_per_chapter": 0, "question_types": ["short"]}


def test_whole_book_takes_a_finished_chapter_instead_of_rebuilding(monkeypatch):
    calls = _stub(monkeypatch)
    done_three = _chapter(3)

    model = booklet_agent.build_booklet(
        SEGMENTS,
        brief=dict(BRIEF),
        title_ar="كتاب",
        student="أحمد عمار",
        source_pages=6,
        chapters=[1, 2, 3],
        existing=[done_three],
    )

    # two invariants, on separate lines so a failure says which one broke:
    # identity catches a copy, the count catches a rebuild.
    assert model["chapters"][2] is done_three
    assert 3 not in calls["written"]


def test_a_chapter_job_writes_only_that_chapter(monkeypatch):
    calls = _stub(monkeypatch)

    model = booklet_agent.build_booklet(
        SEGMENTS,
        brief=dict(BRIEF),
        title_ar="كتاب",
        student="أحمد عمار",
        source_pages=6,
        chapters=[3],
    )

    assert [c["n"] for c in model["chapters"]] == [3]
    assert set(calls["written"]) == {3}


class FakeSession:
    """Enough of a Session for the service and the worker, and nothing more."""

    def __init__(self, scalars=(), scalar_values=()):
        self._scalars = list(scalars)
        self._scalar_values = list(scalar_values)
        self.added = []
        self.commits = 0
        self.queries = []

    def scalar(self, query):
        self.queries.append(str(query))
        return self._scalar_values.pop(0) if self._scalar_values else None

    def scalars(self, query):
        self.queries.append(str(query))
        return self._scalars

    def add(self, row):
        self.added.append(row)

    def commit(self):
        self.commits += 1

    def refresh(self, row):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def test_chapter_request_twice_is_a_lookup(monkeypatch):
    from app.modules.library import booklet_service
    from app.modules.library.models import BookletJob

    monkeypatch.setattr(llm, "configured", lambda: True)

    class Blob:
        extraction_state = "extracted"

    document = type("Doc", (), {})()
    document.id = uuid.uuid4()
    document.student_profile_id = uuid.uuid4()
    document.blob_id = uuid.uuid4()

    session = FakeSession(scalar_values=[Blob()])
    first, fresh_first = booklet_service.request(session, document, chapter=3)
    assert fresh_first is True
    assert first.chapter_n == 3

    # the row now exists: the second call finds it and queues nothing
    session._scalar_values = [Blob(), first]
    second, fresh_second = booklet_service.request(session, document, chapter=3)
    assert fresh_second is False
    assert second is first
    assert second.status == "queued"


def test_the_service_asks_for_the_right_row():
    """`chapter_n IS NULL` versus `chapter_n = :chapter_n_1`.

    This is the branch that returns the whole-book row when a chapter was asked
    for, or the other way round. The response looks plausible either way.
    """
    from app.modules.library import booklet_service

    document_id = uuid.uuid4()

    whole = FakeSession()
    booklet_service.get(whole, document_id)
    assert "chapter_n IS NULL" in whole.queries[0]

    one = FakeSession()
    booklet_service.get(one, document_id, 3)
    assert "chapter_n =" in one.queries[0]
    assert "IS NULL" not in one.queries[0]


def test_whole_book_leaves_a_row_per_chapter(monkeypatch, tmp_path):
    from app.jobs import booklet_worker
    from app.modules.library import storage

    from final_engine import booklet_render

    monkeypatch.setattr(
        booklet_render, "to_pdf_balanced", lambda model, path: _fake_pdf(path)
    )
    monkeypatch.setattr(booklet_worker.storage, "sha256_of", lambda data: "sha-" + str(len(data)))
    monkeypatch.setattr(booklet_worker.storage, "save_bytes", lambda data, sha, ext: "key-" + sha)
    monkeypatch.setattr(booklet_worker, "_pdf_pages", lambda data: 3)

    document = type("Doc", (), {})()
    document.id = uuid.uuid4()
    job = type("Job", (), {})()
    job.id = uuid.uuid4()
    job.document_id = document.id
    job.chapter_n = None
    job.student_profile_id = uuid.uuid4()
    job.params = {}

    session = FakeSession()
    model = {"chapters": [_chapter(1), _chapter(2), _chapter(3)], "totals": {}}
    booklet_worker._keep_chapter_rows(session, job, document, model, finished=[])

    assert [row.chapter_n for row in session.added] == [1, 2, 3]
    assert all(row.status == "done" for row in session.added)
    assert session.added[0].result["chapter"]["n"] == 1


def test_a_chapter_that_already_has_a_row_is_not_written_again(monkeypatch):
    from app.jobs import booklet_worker

    from final_engine import booklet_render

    monkeypatch.setattr(
        booklet_render,
        "to_pdf_balanced",
        lambda model, path: pytest.fail("chapter 2 already exists and must not be re-rendered"),
    )
    monkeypatch.setattr(booklet_worker.storage, "sha256_of", lambda data: "sha")
    monkeypatch.setattr(booklet_worker.storage, "save_bytes", lambda data, sha, ext: "key")
    monkeypatch.setattr(booklet_worker, "_pdf_pages", lambda data: 3)

    document = type("Doc", (), {})()
    document.id = uuid.uuid4()
    job = type("Job", (), {})()
    job.id = uuid.uuid4()
    job.document_id = document.id
    job.chapter_n = None
    job.student_profile_id = uuid.uuid4()
    job.params = {}

    session = FakeSession()
    model = {"chapters": [_chapter(2)], "totals": {}}
    booklet_worker._keep_chapter_rows(session, job, document, model, finished=[_chapter(2)])

    assert session.added == []


def _fake_pdf(path: str) -> None:
    with open(path, "wb") as fh:
        fh.write(b"%PDF-1.4\n%fake\n")


def test_the_chapter_payload_carries_a_tappable_page_reference():
    """The app cannot make «ص ٤٧» tappable if it only arrives inside a sentence."""
    import uuid as _uuid

    from app.modules.library import booklet_service

    document_id = _uuid.uuid4()
    job = type("Job", (), {})()
    job.result = {
        "chapter": {
            "n": 3,
            "title_ar": "دور المحاسبة",
            "page_start": 12,
            "page_end": 18,
            "intro": "مقدمة",
            "plan": {"thesis": "فكرة حاكمة"},
            "sections": [{"title": "قسم", "page": 13, "explanation": ["شرح"]}],
            "points": [{"text": "نقطة", "page": 14}],
            "definitions": [{"term": "مصطلح", "text": "تعريف", "page": 15}],
            "questions": [{"q": "سؤال", "a": "جواب", "page": 16, "kind": "short"}],
            "model": "model-a",
        }
    }

    payload = booklet_service.chapter_payload(job, document_id)

    assert payload["document_id"] == str(document_id)
    assert payload["source"]["document_id"] == str(document_id)
    assert payload["thesis"] == "فكرة حاكمة"
    assert payload["sections"][0]["page"] == 13
    assert isinstance(payload["points"][0]["page"], int)
    assert payload["definitions"][0]["page"] == 15
    assert payload["questions"][0]["page"] == 16
    assert payload["model"] == "model-a"


def test_a_job_without_a_stored_chapter_has_no_payload():
    from app.modules.library import booklet_service

    job = type("Job", (), {})()
    job.result = {"pages": 3}
    assert booklet_service.chapter_payload(job, uuid.uuid4()) is None


def test_a_book_with_no_detectable_chapters_becomes_one_span(monkeypatch):
    """Most Arabic textbooks have no clean numbered headings.

    A student who uploads one should get a summary of the book, not «no chapter
    of [1] in this book» in a log.
    """
    calls = _stub(monkeypatch)
    flat = [
        {"page": 1, "kind": "paragraph", "text": "المحاسبة هي عملية تنظيم وتحليل وإيصال المعلومات المالية.",
         "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "a"},
        {"page": 2, "kind": "paragraph", "text": "يجب تسجيل الإيرادات عند اكتسابها والرصيد الطبيعي للأصول مدين.",
         "bbox": [10, 10, 500, 30], "reading_order": 1, "heading_level": None, "block_id": "b"},
    ]
    model = booklet_agent.build_booklet(
        flat, brief=dict(BRIEF), title_ar="كتاب بلا فصول",
        student="أحمد عمار", source_pages=2, chapters=[1],
    )
    assert len(model["chapters"]) == 1
    assert set(calls["written"]) == {1}


def test_asking_for_a_chapter_the_book_does_not_have_names_the_ones_it_has(monkeypatch):
    _stub(monkeypatch)
    with pytest.raises(booklet_agent.NoSuchChapter) as caught:
        booklet_agent.build_booklet(
            SEGMENTS, brief=dict(BRIEF), title_ar="كتاب",
            student="أحمد عمار", source_pages=6, chapters=[9],
        )
    message = str(caught.value)
    assert "مفيش فصل 9" in message
    assert "1" in message and "2" in message


def test_the_chapter_payload_carries_the_question_count_the_quiz_gate_reads():
    """The app's quiz entry point reads one number, and it must be the practice
    set, not the book's lifted bank.

    `BookChapter.questions` in the app is the lifted bank and is empty on an
    ordinary chapter, so a gate reading it hid the quiz on every ordinary chapter
    while the code looked right. `question_count` is the number the student is
    actually quizzed on: the length of the chapter's own question list, whatever
    path produced it.
    """
    import uuid as _uuid

    from app.modules.library import booklet_service

    document_id = _uuid.uuid4()
    job = type("Job", (), {})()
    job.result = {
        "chapter": {
            "n": 3, "title_ar": "دور المحاسبة", "page_start": 12, "page_end": 18,
            "intro": "مقدمة", "plan": {"thesis": "فكرة"},
            "sections": [{"title": "قسم", "page": 13, "explanation": ["شرح"]}],
            "points": [], "definitions": [],
            "questions": [{"q": f"سؤال {i}؟", "a": "جواب", "page": 16, "kind": "short"}
                          for i in range(1, 8)],
        }
    }

    payload = booklet_service.chapter_payload(job, document_id)

    assert payload["question_count"] == 7
    assert payload["question_count"] == len(payload["questions"])


def test_a_chapter_with_no_questions_says_zero_not_absent():
    import uuid as _uuid

    from app.modules.library import booklet_service

    job = type("Job", (), {})()
    job.result = {"chapter": {"n": 1, "title_ar": "ف", "page_start": 1, "page_end": 2,
                              "sections": [], "points": [], "definitions": [], "questions": []}}
    payload = booklet_service.chapter_payload(job, _uuid.uuid4())
    assert payload["question_count"] == 0
