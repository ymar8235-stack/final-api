"""The cover is one page, and it is the page the full render would have made.

The store serves a shared body with a cover rendered for the reader in front of
it, so the cover is the only page whose cost multiplies by the number of students.
It was produced by rendering the whole booklet and keeping page one: five pages
rendered, four thrown away, the balancer run over pages nobody would see, and a
minute per reader on the instance this ships on.

Three things have to stay true, and only one of them is about speed:

- the cover document carries the same head and the same stylesheet as the booklet,
  because a cover built from a second copy of the stylesheet is a cover that
  drifts;
- its body is the first thing the full document draws, so the page a reader gets
  from the store is the page the booklet itself would have put first;
- `compose` renders once, and the HTML it renders does not contain the chapter's
  pages.

The comparison is of markup, not of file bytes. Two renders are never
byte-identical - the PDF writer puts a fresh `/ID` in the trailer - and this
sandbox has no WeasyPrint, which is the other reason the assertion belongs at the
markup rather than at the pixels.
"""

from __future__ import annotations

import uuid

from final_engine import booklet_render, booklet_store
from tests.test_booklet_store import BRIEF, _chapter


def _model(student: str = "أحمد عمار") -> dict:
    return booklet_store.assemble(
        [_chapter()],
        brief=BRIEF,
        student=student,
        title_ar="مذكرة الإحصاء",
        source_pages=148,
        book_title="الإحصاء — الصف الثالث الثانوي",
    )


def _split(markup: str) -> tuple[str, str]:
    head, _, body = markup.partition("<body>")
    return head, body


def test_the_cover_carries_the_booklets_own_head_and_stylesheet():
    model = _model()
    cover_head, _ = _split(booklet_render.cover_html(model))
    full_head, _ = _split(booklet_render.html(model))

    assert cover_head == full_head


def test_the_cover_body_is_the_first_thing_the_booklet_draws():
    model = _model()
    _, cover_body = _split(booklet_render.cover_html(model))
    _, full_body = _split(booklet_render.html(model))

    assert cover_body.strip()
    assert full_body.startswith(cover_body.rstrip("</body></html>"))


def test_compose_renders_the_cover_and_not_the_chapter(tmp_path, monkeypatch):
    """One render per reader, and the HTML it renders has no chapter pages in it."""
    seen: list[str] = []

    def fake_render(html_text: str, out_pdf: str) -> float:
        seen.append(html_text)
        import pymupdf

        doc = pymupdf.open()
        doc.new_page(width=595, height=842)
        doc.save(out_pdf)
        doc.close()
        return 0.01

    monkeypatch.setattr(booklet_render, "to_pdf_weasy", fake_render)
    monkeypatch.setattr(booklet_render, "engine", lambda: "weasyprint")

    chapter = _chapter()
    # a marker that can only appear if the chapter's own pages were rendered.
    # Arabic, because normalise_chapter() drops a paragraph with no Arabic in it -
    # which is the right rule and would have made a Latin marker vanish silently.
    chapter["sections"][0]["explanation"] = ["علامة-جسم-الفصل"]

    from app.modules.library import booklet_books

    booklet_books._BODIES.clear()
    data = booklet_books.compose(
        chapter,
        blob_id=uuid.uuid4(),
        student="أحمد عمار",
        title_ar="مذكرة الإحصاء",
        source_pages=148,
        book_title="الإحصاء — الصف الثالث الثانوي",
        tier="standard",
        chapter_n=1,
    )

    assert data.startswith(b"%PDF")
    # The body goes through the balancer, so it renders more than once; the cover
    # is rendered once and it is the last render. What matters is what is in it.
    cover_html_text = seen[-1]
    assert "أحمد عمار" in cover_html_text
    assert "علامة-جسم-الفصل" not in cover_html_text
    assert any("علامة-جسم-الفصل" in h for h in seen[:-1]), (
        "the shared body must still be the thing that carries the chapter"
    )
    # exactly one cover render: only the last render names the reader
    assert [i for i, h in enumerate(seen) if "أحمد عمار" in h] == [len(seen) - 1]


def test_a_reader_with_no_name_gets_no_empty_author_chip():
    """«إعداد:» with nothing after it is a label that promises a value and fails.

    The QA account has no display name, so the chip was a rounded box holding a
    colon. A cover asks before it prints a label.
    """
    named = booklet_render.cover_html(_model("أحمد عمار"))
    anonymous = booklet_render.cover_html(_model(""))

    assert "إعداد" in named
    assert "أحمد عمار" in named
    assert "إعداد" not in anonymous


def test_the_how_to_box_is_in_the_flow_and_not_pinned_over_the_content():
    """It was `position: absolute; bottom: 14mm`, so a long contents list ran under it.

    In the flow it sits after the intro, and a cover with more content pushes it
    down instead of printing on top of it.
    """
    css = booklet_render.CSS
    rule = css.split(".howto {", 1)[1].split("}", 1)[0]

    assert "position: absolute" not in rule
    assert "position: static" in rule
