"""Chapter spans divide the book; they are not one guess per chapter.

Measured on a real 148-page book: chapter 1 came back as 6-29 and chapter 3 as
25-78. Chapter 3 began four pages before chapter 1 ended and claimed fifty-four
pages where chapter 1 claimed twenty-four - two spans that cannot both describe
one book. The overlap is the proof that neither range was read off a contents
page; each was invented on its own.

So the resolver refuses that shape. When the parsed page numbers contradict each
other they are not evidence, and the chapters are laid over the body by
arithmetic instead: same numbers, same titles, no page claimed twice.
"""

from __future__ import annotations

from final_engine import booklet_agent, booklet_extract


BAD = [
    {"n": 1, "title_ar": "الوحدة الأولى", "page_start": 6, "page_end": 29},
    {"n": 2, "title_ar": "الوحدة الثانية", "page_start": 30, "page_end": 51},
    {"n": 3, "title_ar": "الوحدة الثالثة", "page_start": 25, "page_end": 78},
    {"n": 4, "title_ar": "الوحدة الرابعة", "page_start": 88, "page_end": 119},
    {"n": 5, "title_ar": "الوحدة الخامسة", "page_start": 120, "page_end": 148},
]

GOOD = [
    {"n": 1, "title_ar": "الوحدة الأولى", "page_start": 6, "page_end": 29},
    {"n": 2, "title_ar": "الوحدة الثانية", "page_start": 30, "page_end": 51},
    {"n": 3, "title_ar": "الوحدة الثالثة", "page_start": 52, "page_end": 87},
    {"n": 4, "title_ar": "الوحدة الرابعة", "page_start": 88, "page_end": 119},
    {"n": 5, "title_ar": "الوحدة الخامسة", "page_start": 120, "page_end": 148},
]


def _segments(pages=148) -> list[dict]:
    return [
        {"page": p, "kind": "paragraph", "text": f"نص الصفحة {p} عن الإحصاء والبيانات."}
        for p in range(1, pages + 1)
    ]


def test_an_overlap_is_the_shape_that_says_a_range_was_guessed():
    assert booklet_agent.spans_overlap(BAD) is True
    assert booklet_agent.spans_overlap(GOOD) is False
    # a chapter that starts inside the one before it, without any other symptom
    assert booklet_agent.spans_overlap([
        {"n": 1, "page": 6, "page_end": 40},
        {"n": 2, "page": 30, "page_end": 51},
    ]) is True


def test_the_resolver_refuses_an_overlapping_toc_and_divides_the_body_instead(monkeypatch):
    """Refusing means producing a partition, not producing something.

    The titles and numbers the parse got right are kept; the page numbers that
    contradict each other are thrown away and the body is divided by arithmetic.
    """
    monkeypatch.setattr(booklet_extract, "chapters_from_toc", lambda *a, **k: list(BAD))
    spans = booklet_agent.resolve_chapter_spans(_segments(), title_ar="الإحصاء")
    assert [s["n"] for s in spans] == [1, 2, 3, 4, 5]
    assert [s["title_ar"] for s in spans] == [s["title_ar"] for s in BAD]
    assert booklet_agent.spans_overlap(spans) is False
    assert spans[0]["page"] == 6
    assert spans[-1]["page_end"] == 148
    # contiguous: every chapter starts the page after the one before it ends
    for before, after in zip(spans, spans[1:]):
        assert after["page"] == before["page_end"] + 1


def test_a_real_toc_is_used_as_it_is(monkeypatch):
    """When the page numbers agree, they are the authority and nothing moves."""
    monkeypatch.setattr(booklet_extract, "chapters_from_toc", lambda *a, **k: list(GOOD))
    spans = booklet_agent.resolve_chapter_spans(_segments(), title_ar="الإحصاء")
    assert [(s["page"], s["page_end"]) for s in spans] == [
        (s["page_start"], s["page_end"]) for s in GOOD
    ]


def test_a_gap_between_chapters_belongs_to_the_chapter_before_it():
    """A book has no pages that belong to no chapter."""
    spans = booklet_agent.as_partition([
        {"n": 1, "page": 6, "page_end": 29},
        {"n": 2, "page": 40, "page_end": 51},
    ], last_page=51)
    assert [(s["page"], s["page_end"]) for s in spans] == [(6, 39), (40, 51)]


def test_the_last_chapter_ends_where_the_book_ends():
    spans = booklet_agent.as_partition([{"n": 1, "page": 6, "page_end": 100}], last_page=148)
    assert spans[0]["page_end"] == 148


def test_the_fallback_fires_on_an_impossible_range_and_not_on_a_surprising_one():
    """An even division is only for ranges that cannot describe the book.

    On a book whose contents page is real but one chapter is mistyped, dividing
    the body evenly makes every chapter worse than the single one that was wrong.
    So the trigger is impossibility - a start inside the chapter before it, or a
    range outside the book - and never suspicion.
    """
    assert booklet_agent.spans_impossible(BAD, page_count=148) is True
    # outside the book
    assert booklet_agent.spans_impossible(
        [{"n": 1, "page": 6, "page_end": 29}, {"n": 2, "page": 30, "page_end": 200}],
        page_count=148,
    ) is True
    # a merely surprising gap is not impossible: nothing fires
    assert booklet_agent.spans_impossible(
        [{"n": 1, "page": 6, "page_end": 29}, {"n": 2, "page": 40, "page_end": 51}],
        page_count=148,
    ) is False
    assert booklet_agent.spans_impossible(GOOD, page_count=148) is False
