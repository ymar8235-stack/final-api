"""Filling the store: which chapter next, and what a written booklet becomes.

The fill is the difference between "generate a booklet on request" and "the store
is full for this book". These tests hold the three rules it rests on: standard
only, resume at the first chapter the store lacks, and nothing written that failed
either gate.
"""

from __future__ import annotations

from final_engine import booklet_fill as fill, booklet_spec as spec


def _chapter(n: int, **over) -> dict:
    base = {
        "n": n,
        "title_ar": f"فصل {n}",
        "page_start": 4,
        "page_end": 6,
        "intro": "الفصل ده بيشرح المحاسبة.",
        "sections": [{
            "title": "تعريف المحاسبة",
            "page": 4,
            "explanation": ["المحاسبة بتسجل العملية المالية في دفتر منظم. "
                            "وبعد التسجيل بتحول الأرقام لمعلومة. "
                            "والمعلومة دي هي اللي بيتبنى عليها القرار."],
            "example": None, "table": None,
        }],
        "points": [{"text": "الرقم لوحده مش معلومة.", "page": 4}],
        "definitions": [{"term": "المحاسبة", "text": "عملية تنظيم المعلومات.", "page": 4}],
        "questions": [
            {"q": f"سؤال {i}؟", "a": "لأنها بتفسر الرقم.", "page": 4, "kind": "short"}
            for i in range(1, 10)
        ],
        "plan": {"thesis": "المحاسبة لغة القرار.",
                 "topics": [{"id": "t1", "title": "تعريف المحاسبة", "pages": [4],
                             "importance": "core"}]},
        "cost": {"calls": 9, "neurons": 4200},
    }
    base.update(over)
    return base


BRIEF = {"questions_per_chapter": 15}


def test_the_fill_writes_the_first_chapter_the_store_does_not_have():
    spans = [{"n": 1}, {"n": 2}, {"n": 3}]
    assert fill.next_chapter(spans, stored=[]) == 1
    assert fill.next_chapter(spans, stored=[1]) == 2
    # out of order is still book order: an interrupted fill leaves a readable
    # book with a missing end, not chapters scattered through it
    assert fill.next_chapter(spans, stored=[3]) == 1
    assert fill.next_chapter(spans, stored=[1, 2, 3]) is None


def test_the_fill_writes_standard_and_the_other_tiers_wait_to_be_asked_for():
    assert fill.FILL_TIER == "standard"
    assert fill.tiers_offered() == spec.QUALITY_TIERS


def test_a_written_booklet_becomes_one_row_per_chapter_with_its_cost():
    model = {"chapters": [_chapter(1), _chapter(2)]}
    rows, refused = fill.rows_for(
        model, blob_id="blob-1", prompt_version="v1", brief=BRIEF,
        render={"ok": True, "problems": []},
    )
    assert refused == []
    from final_engine import booklet_store as store
    assert [store.store_key(r["blob_id"], r["chapter_n"], r["quality_tier"], r["prompt_version"])
            for r in rows] == ["blob-1:1:standard:v1", "blob-1:2:standard:v1"]
    assert (rows[0]["llm_calls"], rows[0]["neurons"]) == (9, 4200)
    assert rows[0]["admission"]["admitted"] is True


def test_a_chapter_that_fails_a_gate_is_left_out_and_named():
    """A hole with an explanation, never a chapter written 'for now'."""
    thin = _chapter(2, questions=[{"q": "سؤال؟", "a": "جواب.", "page": 4}])
    model = {"chapters": [_chapter(1), thin]}
    rows, refused = fill.rows_for(
        model, blob_id="blob-1", prompt_version="v1", brief=BRIEF,
        render={"ok": True, "problems": []},
    )
    assert [r["chapter_n"] for r in rows] == [1]
    assert [r["n"] for r in refused] == [2]
    codes = [r["code"] for r in refused[0]["verdict"]["reasons"]]
    assert "too_few_questions" in codes
    # the cost of the refused chapter is kept too: it was paid for
    assert refused[0]["cost"] == {"calls": 9, "neurons": 4200}


def test_a_booklet_whose_render_left_the_page_is_refused_chapter_by_chapter():
    model = {"chapters": [_chapter(1)]}
    rows, refused = fill.rows_for(
        model, blob_id="blob-1", prompt_version="v1", brief=BRIEF,
        render={"ok": False, "problems": ["definitions card x=-223.9 outside 0..595"]},
    )
    assert rows == []
    assert refused and "render_out_of_bounds" in str(refused[0]["verdict"])


def test_a_student_waiting_for_a_chapter_gets_a_sentence_not_an_error():
    """A tier nobody has filled is a queue position, and the app has to say so."""
    one = fill.waiting_reason([3])
    two = fill.waiting_reason([2, 5])
    many = fill.waiting_reason([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    assert "فصل واحد" in one
    assert "فصلان" in two
    assert "١١ فصلاً" in many
    assert "هتتجهز لوحدها" in one
    # a variant nobody filled says which one, so the wait is not a mystery
    assert "«deep»" in fill.waiting_reason([1], tier="deep")


def test_assembly_answers_ready_or_waiting_and_never_a_partial_booklet():
    """Three of five chapters is worse than a queue position: a student reads it
    and never learns what is missing."""
    spans = [{"n": 1}, {"n": 2}]
    waiting = fill.assembly({1: _chapter(1)}, spans=spans, brief={}, student="أحمد",
                            title_ar="مذكرة", source_pages=148)
    assert waiting["status"] == "waiting"
    assert waiting["missing"] == [2]
    assert "فصل واحد" in waiting["reason"]

    ready = fill.assembly({1: _chapter(1), 2: _chapter(2)}, spans=spans, brief={},
                          student="أحمد", title_ar="مذكرة", source_pages=148,
                          book_title="الإحصاء")
    assert ready["status"] == "ready"
    assert [c["n"] for c in ready["model"]["chapters"]] == [1, 2]
    assert ready["model"]["student"] == "أحمد"
    assert ready["model"]["source"]["title_ar"] == "الإحصاء"


def test_the_fill_walks_the_book_in_order_and_records_every_refusal():
    """The loop the worker will call: order, refusals, and where it stopped."""
    spans = [{"n": 1}, {"n": 2}, {"n": 3}]
    saved: list[list[dict]] = []
    built: list[int] = []
    beats: list[int] = []

    def build(n: int) -> dict:
        built.append(n)
        if n == 2:
            return {"source": {"blob_id": "blob-1"}, "render": {"ok": True, "problems": []},
                "chapters": [_chapter(2, questions=[{"q": "سؤال؟", "a": "جواب.", "page": 4}])]}
        return {"source": {"blob_id": "blob-1"}, "render": {"ok": True, "problems": []},
                "chapters": [_chapter(n)]}

    result = fill.run_fill(
        spans=spans, stored=[], build=build, save=saved.append, on_beat=beats.append,
    )
    assert built == [1, 2, 3], "book order, and no chapter built twice"
    assert [w["n"] for w in result["written"]] == [1, 3]
    assert [r["n"] for r in result["refused"]] == [2]
    assert result["stopped"] is None
    assert beats == [1, 2, 3], "the row is touched between chapters"
    assert len(saved) == 2


def test_a_build_that_raises_stops_the_fill_and_says_why():
    """A dry pool stops the fill; it does not skip a chapter and carry on."""
    spans = [{"n": 1}, {"n": 2}]

    def build(n: int) -> dict:
        if n == 2:
            raise RuntimeError("every bucket is spent")
        return {"source": {"blob_id": "blob-1"}, "render": {"ok": True, "problems": []},
                "chapters": [_chapter(n)]}

    result = fill.run_fill(spans=spans, stored=[], build=build, save=lambda rows: None)
    assert [w["n"] for w in result["written"]] == [1]
    assert "every bucket is spent" in result["stopped"]


def test_a_row_carries_only_columns_the_table_has():
    """A row key the table does not have is an insert that fails at 3am.

    The store's own model is the authority: every key `rows_for` produces has to
    exist as a column, and the cost has to land in `llm_calls` and `neurons`
    rather than in a dict the insert cannot use - a column of zeroes looks like a
    measurement.
    """
    from app.modules.library.models import BookletChapter

    columns = {c.name for c in BookletChapter.__table__.columns}
    rows, _refused = fill.rows_for(
        {"chapters": [_chapter(1)]}, blob_id="blob-1", prompt_version="v1", brief=BRIEF,
        render={"ok": True, "problems": []},
    )
    row = rows[0]
    unknown = set(row) - columns
    assert unknown == set(), f"keys the table does not have: {sorted(unknown)}"
    assert row["llm_calls"] == 9
    assert row["neurons"] == 4200
    assert row["chapter_n"] == 1
    assert row["quality_tier"] == "standard"


def test_a_fill_without_a_bounds_verdict_stores_nothing():
    """Half the admission is the page, and nobody looked at it.

    A chapter in the store is served to every student of that book for as long as
    the entry lives, so a fill that stores chapters whose pages were never checked
    is a fill of unverified pages - and the count of them would look like success.
    """
    rows, refused = fill.rows_for(
        {"chapters": [_chapter(1), _chapter(2)]}, blob_id="blob-1", prompt_version="v1",
        brief=BRIEF,
    )
    assert rows == []
    assert [r["n"] for r in refused] == [1, 2]
    assert refused[0]["verdict"]["reasons"][0]["code"] == "render_missing"


def test_a_stored_chapter_on_impossible_pages_is_not_served():
    """Its prose came from pages that are not this chapter's, so it is not made.

    Only impossibility does this: a range outside the book, or one that collides
    with another chapter. A boundary that moved by a page is drift, and refilling
    every chapter for a page of drift would spend a free pool re-making what was
    already right.
    """
    spans = [{"n": 1, "page": 6, "page_end": 29}, {"n": 2, "page": 30, "page_end": 51}]
    good = _chapter(1, page_start=6, page_end=29)
    drifted = _chapter(1, page_start=6, page_end=28)          # a page short: fine
    collides = _chapter(1, page_start=6, page_end=40)          # runs into chapter 2
    outside = _chapter(1, page_start=6, page_end=200)          # past the book

    assert fill.stored_range_impossible(good, spans=spans, page_count=148) is False
    assert fill.stored_range_impossible(drifted, spans=spans, page_count=148) is False
    assert fill.stored_range_impossible(collides, spans=spans, page_count=148) is True
    assert fill.stored_range_impossible(outside, spans=spans, page_count=148) is True
    # one page of overlap into the next unit is drift, not a wrong chapter: the
    # collision test used to call this impossible and cost a fill for a page
    overlap = _chapter(1, page_start=6, page_end=30)
    assert fill.stored_range_impossible(overlap, spans=spans, page_count=148) is False

    answer = fill.assembly({1: collides, 2: _chapter(2, page_start=30, page_end=51)},
                           spans=spans, brief={}, student="", title_ar="مذكرة",
                           source_pages=148)
    assert answer["status"] == "waiting"
    assert answer["stale"] == [1]
    assert "بيتعمل من جديد" in answer["reason"]

    served = fill.assembly({1: drifted, 2: _chapter(2, page_start=30, page_end=51)},
                           spans=spans, brief={}, student="", title_ar="مذكرة",
                           source_pages=148)
    assert served["status"] == "ready"
