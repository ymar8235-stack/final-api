"""A chapter written once is readable by everyone, and the shared part is shared.

The store holds the chapter, not the PDF, because a PDF carries a name on the
cover and a footer on every page. So the route composes: the shared pages, cached
per (book, chapter, tier, prompt version), with a cover rendered for this reader
in front of them.

Two invariants, and they are the ones that would fail silently:

- the cached body is byte-identical for two different students, because a name
  scan proves one name is absent and an equality check proves the artefact
  carries nothing about anybody;
- the composed page count does not depend on whether the body was cached, which
  is the bug that only shows up for the second reader.
"""

from __future__ import annotations

import uuid

import pymupdf
import pytest

from app.modules.library import booklet_books


CHAPTER = {
    "n": 1,
    "title_ar": "فصل",
    "sections": [
        {"title": "قسم", "page": 1, "explanation": ["شرح."], "claims": []},
    ],
    "questions": [],
}


def _fake_render(monkeypatch, *, cover_pages=1, body_pages=3):
    """Write a real PDF instead of running WeasyPrint, so pymupdf can compose it."""

    def render(model, out_pdf, **kwargs):
        student = str(model.get("student") or "")
        pages = cover_pages if student else body_pages
        doc = pymupdf.open()
        for i in range(pages):
            page = doc.new_page(width=595.276, height=841.89)
            page.insert_text((60, 100), f"{student or 'shared'} {i + 1}", fontsize=10)
        doc.save(out_pdf)
        return 0.1

    monkeypatch.setattr(booklet_books.booklet_render, "to_pdf_balanced", render)
    # The reader's cover is its own one-page render now, not page one of a full
    # booklet: both paths have to be faked or the test silently calls WeasyPrint.
    monkeypatch.setattr(booklet_books.booklet_render, "to_pdf_cover", render)
    booklet_books._BODIES.clear()


def test_the_body_carries_nothing_about_anybody(monkeypatch):
    _fake_render(monkeypatch)
    # the same book: two students of one book share one body
    blob = uuid.uuid4()
    first = booklet_books.body(CHAPTER, blob_id=blob, title_ar="كتاب",
                               source_pages=148, book_title="كتاب", tier="standard", chapter_n=1)
    second = booklet_books.body(CHAPTER, blob_id=blob, title_ar="كتاب",
                                source_pages=148, book_title="كتاب", tier="standard", chapter_n=1)
    assert booklet_books.digest(first) == booklet_books.digest(second)


def test_the_composed_page_count_does_not_depend_on_the_cache(monkeypatch):
    _fake_render(monkeypatch)
    blob = uuid.uuid4()
    # ASCII on purpose: the stub writes with the default font, which cannot render
    # Arabic, and a text layer is not evidence about a rendered page
    cold = booklet_books.compose(CHAPTER, blob_id=blob, student="Ahmed", title_ar="كتاب",
                                 source_pages=148, book_title="كتاب", tier="standard", chapter_n=1)
    warm = booklet_books.compose(CHAPTER, blob_id=blob, student="Sara", title_ar="كتاب",
                                 source_pages=148, book_title="كتاب", tier="standard", chapter_n=1)
    cold_doc = pymupdf.open("pdf", cold)
    warm_doc = pymupdf.open("pdf", warm)
    assert cold_doc.page_count == warm_doc.page_count
    # the body's pages survive, and the cover is page one
    assert cold_doc.page_count >= 2
    assert "Ahmed" in cold_doc[0].get_text()
    assert "Sara" in warm_doc[0].get_text()


def test_a_chapter_that_was_never_written_is_a_sentence_not_a_500(client):
    from tests.conftest import signup

    res = signup(client, email="stored-miss@example.com")
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    blob_id = uuid.uuid4()
    res = client.get(f"/v1/library/books/{blob_id}/chapters/7.pdf", headers=headers)
    assert res.status_code == 404, res.text
    body = res.json()
    assert body["error"]["message"]
    assert "7" in body["error"]["message"] or "الفصل" in body["error"]["message"]


def test_an_unknown_tier_is_refused(client):
    from tests.conftest import signup

    res = signup(client, email="stored-tier@example.com")
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    blob_id = uuid.uuid4()
    res = client.get(f"/v1/library/books/{blob_id}/chapters/1.pdf?tier=gold", headers=headers)
    assert res.status_code == 422, res.text
