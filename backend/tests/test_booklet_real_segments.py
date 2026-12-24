from final_engine import booklet_extract as E



BOOK_TEXT = " ".join(
    ["ضعيف", "مقبول", "جيد", "ممتاز", "صفر", "درجة", "الطالب", "المجموع", "الترتيب", "نهائي",
     "مع", "التكرار", "مادة", "الفصل", "الدرجة", "المتوسط", "الحسابي", "الانحراف", "المعياري",
     "الارتباط", "الانحدار", "معامل", "قيمة", "بيانات", "جدول", "مثال", "نشاط"] * 2
)


def test_a_table_that_crosses_a_page_is_one_table():
    """The extractor's table ids are page-scoped, so a table that runs off page 16
    and on at the top of 17 arrives as two. Printed as they arrive, the student
    gets one table broken in two, and the second half is a grid of numbers under
    no header at all."""
    segments = [
        {"kind": "table", "page": 16, "bbox": [20, 400, 400, 700],
         "table": {"table_id": "p0016t3", "cols": 3,
                   "header": ["الطالب", "الدرجة", "الترتيب"],
                   "cells": [["الطالب", "الدرجة", "الترتيب"], ["محمود", "80", "1"]]}},
        {"kind": "table", "page": 17, "bbox": [20, 60, 400, 300],
         "table": {"table_id": "p0017t1", "cols": 3,
                   "header": ["الطالب", "الدرجة", "الترتيب"],
                   "cells": [["الطالب", "الدرجة", "الترتيب"], ["سعيد", "70", "2"]]}},
    ]
    blocks = E.tables_from_segments(segments)
    assert len(blocks) == 1
    assert len(blocks[0]["rows"]) == 2


def test_two_tables_that_only_touch_the_same_page_edge_are_not_merged():
    """Same column count is not enough: joining two unrelated tables teaches the
    wrong figures under the wrong heading."""
    segments = [
        {"kind": "table", "page": 16, "bbox": [20, 200, 400, 320],
         "table": {"table_id": "p0016t1", "cols": 3,
                   "header": ["الطالب", "الدرجة", "الترتيب"],
                   "cells": [["الطالب", "الدرجة", "الترتيب"], ["محمود", "80", "1"]]}},
        {"kind": "table", "page": 17, "bbox": [20, 500, 400, 700],
         "table": {"table_id": "p0017t1", "cols": 3,
                   "header": ["الطالب", "الدرجة", "الترتيب"],
                   "cells": [["الطالب", "الدرجة", "الترتيب"], ["سعيد", "70", "2"]]}},
    ]
    assert len(E.tables_from_segments(segments)) == 2


def test_a_reversed_cell_is_turned_back_when_the_book_says_so():
    """«فيعض» is «ضعيف» written backwards: the segmenter hands some cells over
    mirrored. It is repaired only when the mirror is a word the book itself uses."""
    segments = [{"kind": "paragraph", "page": 16, "text": BOOK_TEXT},
                {"kind": "table", "page": 16, "bbox": [20, 400, 400, 700],
                 "table": {"table_id": "p0016t1", "cols": 3,
                           "header": ["الطالب", "الدرجة", "الترتيب"],
                           "cells": [["الطالب", "الدرجة", "الترتيب"],
                                     ["الدرجة", "80", "فيعض"]]}}]
    blocks = E.tables_from_segments(segments)
    assert blocks and blocks[0]["rows"][0][2] == "ضعيف"


def test_a_table_of_words_the_book_never_writes_is_dropped_and_says_why():
    """A grid whose words cannot be checked against the book is not printed: the
    page would look finished and teach a word the book never wrote."""
    segments = [{"kind": "paragraph", "page": 16, "text": BOOK_TEXT},
                {"kind": "table", "page": 16, "bbox": [20, 400, 400, 700],
                 "table": {"table_id": "p0016t1", "cols": 2,
                           "header": ["الطالب", "كلمةغريبةجدا"],
                           "cells": [["الطالب", "كلمةغريبةجدا"],
                                     ["محمود", "كلمةثانيةغريبة"]]}}]
    drops: list = []
    blocks = E.tables_from_segments(segments, drops=drops)
    assert blocks == []
    assert drops and drops[0]["dropped"] == "table" and drops[0]["why"]


def test_a_heading_the_book_repeats_on_every_page_is_not_a_topic():
    """«و ناقش فكر» is page furniture in the statistics book. It starts no section,
    and the text under it cannot be placed in one, so it is dropped rather than
    attributed upward — that is how a page about a statistics program ended up
    under the definition of correlation."""
    segs = [{"kind": "heading", "page": 10, "text": "تعريف الارتباط"},
            {"kind": "paragraph", "page": 10,
             "text": "الارتباط يقيس العلاقة بين متغيرين في البيانات"}]
    for page in (12, 14):
        segs.append({"kind": "heading", "page": page, "text": "و ناقش فكر"})
        segs.append({"kind": "paragraph", "page": page, "text": "نص الصفحة " * 20})
    topics, _ = E.topics_from_segments(segs, page_start=10, page_end=14)
    titles = [t["title"] for t in topics]
    assert "تعريف الارتباط" in titles
    assert not any("ناقش" in t for t in titles)


def test_an_equation_is_not_a_topic_heading():
    assert E.is_topic_heading("ب س+ C = ص") is False
    assert E.is_topic_heading("تعريف الارتباط") is True
    assert E.is_topic_heading("و ناقش فكر") is True  # furniture is a separate test
    assert E.is_topic_heading("أوجد معادلة خط الانحدار") is False


def test_a_long_chapter_is_read_in_windows_and_nothing_is_dropped():
    """A twelve-page Arabic chapter is about 30,000 characters. The old single
    window read six sevenths of it and marked the rest as cut."""
    from final_engine import booklet_agent as A
    pages = {p: "نص الصفحة " * 300 for p in range(1, 13)}
    full = sum(len(("نص الصفحة " * 300).strip()) for p in pages)
    windows = A.chapter_windows(pages, 1, 12)
    assert len(windows) >= 2
    assert windows[0][0] == 1 and windows[-1][1] == 12
    covered = sum(len(t) for _, _, t in windows)
    assert covered >= full * 0.98  # page marks are the only addition
    assert all(w <= A.CHAPTER_CHAR_BUDGET + 2000 for _, _, t in windows for w in [len(t)])


def test_an_idea_two_windows_both_saw_is_one_idea():
    from final_engine import booklet_agent as A
    merged = A.merge_understandings(
        [{"main_ideas": [{"idea": "الندرة", "page": 3}]},
         {"main_ideas": [{"idea": "الندرة", "page": 9}], "terms": [{"term": "الندرة", "page": 9}]}],
        title_ar="الفصل الأول",
    )
    assert len(merged["main_ideas"]) == 1
    assert merged["main_ideas"][0]["page"] == 3
    assert len(merged["terms"]) == 1


def test_a_table_whose_header_is_a_data_row_is_not_printed():
    """The segmenter sometimes hands the first body row over as the header. A grid
    of numbers under «٧٠ ٤٠ ٥٠» has no columns, and printing it teaches nothing."""
    segments = [{"kind": "paragraph", "page": 16, "text": BOOK_TEXT},
                {"kind": "table", "page": 16, "bbox": [20, 400, 400, 700],
                 "table": {"table_id": "p0016t1", "cols": 4,
                           "header": ["70", "40", "50", "60"],
                           "cells": [["70", "40", "50", "60"], ["1", "2", "3", "4"]]}}]
    drops: list = []
    assert E.tables_from_segments(segments, drops=drops) == []
    assert drops and drops[0]["why"] == "header does not name its columns"


def test_a_chapter_longer_than_the_old_cap_is_not_truncated():
    """CHAPTER_CHAR_BUDGET used to cut the tail and print «[باقي الفصل مقصوص]» in a
    student's booklet. The chapter is read whole now, in windows."""
    from final_engine import booklet_agent as A
    pages = {p: "نص الصفحة " * 700 for p in range(1, 13)}  # ~30,000 characters
    text = A.chapter_text(pages, 1, 12)
    assert "مقصوص" not in text
    for page in range(1, 13):
        assert f"نص الصفحة" in text
    assert len(text) > A.CHAPTER_CHAR_BUDGET


def test_chapter_spans_come_from_the_books_own_contents_page():
    """A 148-page book was planned as one chapter — the cover said «ص ١ – ١٤٨».
    The contents page is already extracted, so the spans come from there."""
    segs = [
        {"kind": "heading", "page": 4, "text": "الوحدة الأولى: الارتباط والانحدار"},
        {"kind": "equation", "page": 4, "text": "1 - 1"},
        {"kind": "paragraph", "page": 4, "text": "4 " + "˅" * 20},
        {"kind": "heading", "page": 4, "text": "الوحدة الثانية: مقاييس متقدمة في الاحصاء"},
        {"kind": "equation", "page": 4, "text": "1 - 2"},
        {"kind": "paragraph", "page": 4, "text": "28 " + "˅" * 20},
        {"kind": "heading", "page": 6, "text": "الوحدة الأولى: الارتباط والانحدار"},
        {"kind": "paragraph", "page": 6, "text": "نص الوحدة الأولى"},
        {"kind": "heading", "page": 30, "text": "الوحدة الثانية: مقاييس متقدمة في الاحصاء"},
        {"kind": "paragraph", "page": 30, "text": "نص الوحدة الثانية"},
    ]
    chapters = E.chapters_from_toc(segs, page_count=60)
    assert [c["page_start"] for c in chapters] == [6, 30]
    assert [c["page_end"] for c in chapters] == [29, 60]
