"""What the page actually prints, read from glyph positions rather than text.

Arabic in a PDF extracts in reverse, and Arabic-Indic digits extract reversed
again, so a string comparison says a correct page is broken and a broken page is
correct. Both mistakes were made on this lane in one evening: a page range was
reported as backwards when it printed correctly, and a font that drew ف as ض at
6.9 pt was read as a wrong question count. These tests measure where the glyphs
are, which is what a student sees.

They need WeasyPrint and PyMuPDF: the renderer's own dependency and the one used
to read the page back. Where they are absent the tests skip rather than pass
silently.
"""

from __future__ import annotations

import pytest

pytest.importorskip("weasyprint")
fitz = pytest.importorskip("pymupdf")

from weasyprint import HTML  # noqa: E402

DIGITS = "٠١٢٣٤٥٦٧٨٩"


def _digits_left_to_right(html_body: str, font: str | None = None) -> list[str]:
    """The digits on the page, ordered by where they are drawn, left to right."""
    face = ""
    if font:
        face = f'@font-face {{ font-family: "T"; src: url("file://{font}"); }}'
        html_body = f'<div style="font-family:T">{html_body}</div>'
    html = f"""<html><head><meta charset="utf-8"><style>
    {face}
    body {{ direction: rtl; font-size: 14pt; }}
    </style></head><body>{html_body}</body></html>"""
    HTML(string=html).write_pdf("/tmp/_dir.pdf")
    page = fitz.open("/tmp/_dir.pdf")[0]
    chars = [
        c
        for block in page.get_text("rawdict")["blocks"]
        for line in block.get("lines", [])
        for span in line["spans"]
        for c in span["chars"]
        if c["c"] in DIGITS
    ]
    chars.sort(key=lambda c: c["bbox"][0])
    return [c["c"] for c in chars]


def test_a_page_range_prints_in_reading_order():
    # «ص ١ – ١٢» in an RTL line: the range end sits left of the chapter number,
    # and the two digits of the end read left to right
    digits = _digits_left_to_right("ص ١ – ١٢")
    assert digits[:2] == ["١", "٢"]
    assert digits[2:] == ["١"]


def test_a_three_digit_range_prints_in_reading_order():
    # a fix that only holds for 1–12 breaks at 1–100
    digits = _digits_left_to_right("ص ١ – ١٠٠")
    assert digits[:3] == ["١", "٠", "٠"]


def test_a_page_count_prints_in_reading_order():
    assert _digits_left_to_right("١٢ صفحة") == ["١", "٢"]
    assert _digits_left_to_right("٥ صفحات") == ["٥"]
    assert _digits_left_to_right("٥٠ صفحة") == ["٥", "٠"]


def test_a_question_count_prints_in_reading_order():
    assert _digits_left_to_right("الأسئلة: ١٥") == ["١", "٥"]
    assert _digits_left_to_right("الأسئلة: ١٠") == ["١", "٠"]
