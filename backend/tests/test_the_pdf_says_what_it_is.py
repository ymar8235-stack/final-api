"""A chapter PDF declares what it is, so no reader has to scrape it out.

Until this, a reader that wanted to know what page it was on had to read glyph
positions, and glyph positions are the one thing the extractor is inconsistent
about: a folio merged into a running title, a digit read backwards. Scraping was
not the bug; scraping being the only path was.

Three things are checked here, and the third is the one that matters: the declared
label has to be the number the ink carries. A label that disagrees with the page is
worse than no label at all.
"""

from __future__ import annotations

import uuid

import pymupdf

from app.modules.library import booklet_books
from tests.test_booklet_store import BRIEF, _chapter


def _compose(monkeypatch, *, pages: int = 4) -> bytes:
    def render(model, out_pdf, **kwargs):
        doc = pymupdf.open()
        for _ in range(pages):
            doc.new_page(width=595, height=842)
        doc.save(out_pdf)
        doc.close()
        return 0.01

    monkeypatch.setattr(booklet_books.booklet_render, "to_pdf_balanced", render)
    monkeypatch.setattr(booklet_books.booklet_render, "to_pdf_cover", render)
    booklet_books._BODIES.clear()

    chapter = _chapter()
    chapter["page_start"], chapter["page_end"] = 52, 87
    return booklet_books.compose(
        chapter,
        blob_id=uuid.uuid4(),
        student="أحمد عمار",
        title_ar="الإحصاء",
        source_pages=148,
        book_title="الإحصاء — الصف الثالث الثانوي",
        tier="standard",
        chapter_n=3,
    )


def test_the_info_dictionary_names_the_chapter(monkeypatch):
    data = _compose(monkeypatch)
    doc = pymupdf.open("pdf", data)

    meta = doc.metadata
    assert "الإحصاء" in meta["title"]
    assert "الفصل 3" in meta["title"]
    assert meta["subject"] == "الإحصاء — الصف الثالث الثانوي"
    assert "chapter=3" in meta["keywords"]
    assert "pages=52-87" in meta["keywords"]


def test_the_custom_keys_carry_the_chapter_identity(monkeypatch):
    data = _compose(monkeypatch)
    doc = pymupdf.open("pdf", data)

    info = doc.xref_get_key(-1, "Info")
    assert info[0] == "xref"
    number = int(info[1].split()[0])

    assert doc.xref_get_key(number, "FinalChapter")[1] == "3"
    assert doc.xref_get_key(number, "FinalTier")[1] == "standard"
    assert doc.xref_get_key(number, "FinalPages")[1] == "52-87"
    assert "arabic-indic" in doc.xref_get_key(number, "FinalFolio")[1]


def test_the_page_labels_are_the_numbers_the_pages_carry(monkeypatch):
    """The cover prints no folio and declares none; page 2 declares 2, and so on."""
    data = _compose(monkeypatch, pages=3)
    doc = pymupdf.open("pdf", data)

    labels = [doc[i].get_label() for i in range(doc.page_count)]

    assert labels[0] == ""
    assert labels[1:] == [str(i) for i in range(2, doc.page_count + 1)]
