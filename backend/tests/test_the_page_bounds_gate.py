"""A page with content outside its content box is not stored.

The admission gate the booklet lane built reads the chapter: topics taught,
question count, no fragments, no duplicate text. It cannot see the page. Every
visual defect found by reading a rendered booklet was invisible to it - a
definitions card clipped off the left margin, a table past the right edge, a
heading sitting over nothing - and those are the defects that get cached and
served to every student of a book. So the renderer answers for the page, and a
booklet is admitted only when the chapter passes the gate and the render passes
the bounds check.

The pages here are drawn with PyMuPDF, so the geometry is exact and the test
asserts on the page number and the side that broke, not on a picture of a page.
"""

from __future__ import annotations

import pymupdf
import pytest

from final_engine import booklet_render as render

A4 = (595.276, 841.89)
LEFT, TOP = 15 * render.MM, 16 * render.MM
RIGHT, BOTTOM = A4[0] - 15 * render.MM, A4[1] - 18 * render.MM


def _pdf(tmp_path, pages, name="booklet.pdf") -> str:
    """One page per callable; each callable draws on its page."""
    path = str(tmp_path / name)
    doc = pymupdf.open()
    for draw in pages:
        page = doc.new_page(width=A4[0], height=A4[1])
        draw(page)
    doc.save(path)
    return path


def _body(page, *, x=None, size=10):
    page.insert_text((x if x is not None else LEFT + 4, TOP + 40),
                     "شرح الفصل في وسط الصفحة", fontsize=size)


def page_out_of_bounds(draw_on):
    _body(draw_on)
    draw_on.draw_rect(pymupdf.Rect(LEFT - 18, TOP + 80, LEFT + 200, TOP + 120),
                      color=None, fill=(0.98, 0.95, 0.9))


def test_a_clean_page_passes(tmp_path):
    path = _pdf(tmp_path, [_body])
    assert render.check_bounds(path) == []


def _blank(page):
    _body(page)


def test_a_card_clipped_off_the_left_margin_is_a_violation(tmp_path):
    def page(draw_on):
        _body(draw_on)
        # the definitions card: a filled box that starts left of the margin
        draw_on.draw_rect(pymupdf.Rect(LEFT - 18, TOP + 80, LEFT + 200, TOP + 120),
                          color=None, fill=(0.98, 0.95, 0.9))

    path = _pdf(tmp_path, [_blank, page])
    found = render.check_bounds(path)
    assert found, "a box outside the left margin has to be caught"
    assert found[0]["page"] == 2
    assert "left" in found[0]["side"]
    assert found[0]["box"] == "drawing"


def test_a_table_past_the_right_edge_is_a_violation(tmp_path):
    def page(draw_on):
        _body(draw_on)
        draw_on.draw_rect(pymupdf.Rect(LEFT + 100, TOP + 80, RIGHT + 26, TOP + 120),
                          color=(0, 0, 0), width=0.5)

    path = _pdf(tmp_path, [_blank, page])
    found = render.check_bounds(path)
    assert any("right" in v["side"] for v in found), found


def test_a_heading_over_nothing_at_the_foot_of_a_page_is_a_violation(tmp_path):
    def page(draw_on):
        for i in range(8):
            draw_on.insert_text((LEFT + 4, TOP + 20 + i * 14), "شرح الفصل في وسط الصفحة", fontsize=10)
        draw_on.insert_text((LEFT + 4, BOTTOM - 6), "الخريطة الذهنية", fontsize=18)

    path = _pdf(tmp_path, [_blank, page])
    found = render.check_bounds(path)
    assert any(v["box"] == "heading" for v in found), found


def test_the_footer_in_the_bottom_margin_is_not_a_defect(tmp_path):
    def page(draw_on):
        _body(draw_on)
        # `@bottom-right` prints the student's line inside the bottom margin
        draw_on.insert_text((RIGHT - 60, BOTTOM + 20), "أحمد · إحصاء", fontsize=7)

    path = _pdf(tmp_path, [page])
    assert render.check_bounds(path) == []


def test_the_cover_is_full_bleed_and_is_not_measured_against_the_margins(tmp_path):
    def cover(draw_on):
        # the navy band reaches the paper edge on purpose
        draw_on.draw_rect(pymupdf.Rect(0, 0, A4[0], 200), color=None, fill=(0.07, 0.13, 0.25))

    path = _pdf(tmp_path, [cover])
    assert render.check_bounds(path) == []
    # and the page after it is measured, so the cover is not a hole in the gate
    path = _pdf(tmp_path, [cover, page_out_of_bounds], name="cover-and-page.pdf")
    assert render.check_bounds(path)


def test_a_booklet_that_renders_out_of_bounds_is_never_written(monkeypatch, tmp_path):
    """Driven through `to_pdf_balanced`, the way the worker calls it."""
    monkeypatch.setattr(render, "engine", lambda: "weasyprint")

    def broken_render(html_text, out_pdf):
        doc = pymupdf.open()
        _body(doc.new_page(width=A4[0], height=A4[1]))  # the cover, full-bleed
        page = doc.new_page(width=A4[0], height=A4[1])
        _body(page)
        page.draw_rect(pymupdf.Rect(LEFT - 18, TOP + 80, LEFT + 200, TOP + 120),
                       color=None, fill=(0.98, 0.95, 0.9))
        doc.save(out_pdf)
        return 0.1

    monkeypatch.setattr(render, "to_pdf_weasy", broken_render)
    monkeypatch.setattr(render, "measure_fill", lambda path: [90])
    # the HTML is irrelevant here: the render is what writes the page
    monkeypatch.setattr(render, "html", lambda model, **kw: "<html></html>")
    model = {
        "title_ar": "مذكرة",
        "student": "أحمد",
        "scope": "chapter",
        "chapters": [{"n": 1, "title_ar": "فصل", "sections": []}],
    }
    with pytest.raises(render.LayoutOutOfBounds) as caught:
        render.to_pdf_balanced(model, str(tmp_path / "out.pdf"))
    assert caught.value.violations
    assert "left" in caught.value.violations[0]["side"]


def test_the_verdict_is_the_shape_the_store_reads():
    """`admit(render=...)` takes {"ok": bool, "problems": [...]}, and a person
    reads the problems at three in the morning, so each one names box and page."""
    clean = render.render_verdict([])
    assert clean == {"ok": True, "problems": []}

    verdict = render.render_verdict([
        {"page": 4, "box": "تعريفات", "side": "left", "rect": [31.2, 609.8, 286.3, 677.9],
         "text": "المحاسبة"},
    ])
    assert verdict["ok"] is False
    assert len(verdict["problems"]) == 1
    assert "صفحة 4" in verdict["problems"][0]
    assert "تعريفات" in verdict["problems"][0]
    assert "left" in verdict["problems"][0]


def test_definitions_are_one_cell_per_column_not_one_cell_per_card():
    """The defect the gate found on the real booklets, at its source.

    `_column_panes` emitted a `<td>` per item, so a three-item definitions pane
    was a three-cell row of 50% cells - 150% of the content width - and the third
    card printed past the left margin. Measured on the rendered page: three
    255pt boxes at x 42.5, 31.2 and -223.9.
    """
    html_text = render._column_panes(["<div class='def'>أ</div>",
                                      "<div class='def'>ب</div>",
                                      "<div class='def'>ج</div>"], 6)
    assert html_text.count("<td>") == 2, html_text
    assert html_text.count("class='def'") == 3, html_text


def test_a_glyph_hanging_four_points_into_the_margin_is_not_a_defect(tmp_path):
    """Justified Arabic pushes the last glyph of a line past the edge by a hair.

    Measured on a real chapter: 2.4pt of overhang on two pages that read
    perfectly, refused at a 2.0pt tolerance. The gate was wrong, not the page.
    """
    def page(draw_on):
        # a line whose glyph box ends 2.4pt past the right content edge
        draw_on.insert_text((LEFT + 4, TOP + 40), "شرح الفصل في وسط الصفحة", fontsize=10)
        draw_on.insert_text((RIGHT - 60, TOP + 80), "نهاية السطر", fontsize=10)

    path = _pdf(tmp_path, [_blank, page])
    assert render.check_bounds(path) == []


def test_a_drawing_off_the_paper_is_not_a_margin_violation(tmp_path):
    """A box at x=1018 on a 595pt page is transformed or clipped, not overflowing."""
    def page(draw_on):
        _body(draw_on)
        draw_on.draw_rect(pymupdf.Rect(1018.2, 281.0, 1030.7, 293.5), color=None, fill=(0.1, 0.1, 0.1))

    path = _pdf(tmp_path, [_blank, page])
    assert render.check_bounds(path) == []
