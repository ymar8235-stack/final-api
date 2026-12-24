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

# These are the renderer's own dependencies. A module-level importorskip makes the
# whole file collect ZERO tests in an environment that lacks them — it looks like a
# file with nothing in it rather than a file that did not run, and the direction and
# LRM work would ship untested while the suite stayed green. So the tests collect
# always and skip visibly, and one test fails outright when a dependency is missing,
# because the pipeline cannot render a page without them.
try:  # pragma: no cover - the import itself is the assertion
    from weasyprint import HTML
    import fitz  # pymupdf
    _RENDER_DEPS = True
except Exception:  # noqa: BLE001
    HTML = None
    fitz = None
    _RENDER_DEPS = False

pytestmark = pytest.mark.skipif(
    not _RENDER_DEPS, reason="weasyprint and pymupdf are the renderer's own dependencies"
)


def test_the_renderer_dependencies_are_installed():
    """The service renders PDFs, so a tree without them cannot produce a booklet."""
    missing = [name for name, ok in (("weasyprint", HTML is not None), ("pymupdf", fitz is not None)) if not ok]
    assert not missing, f"the renderer cannot run without {', '.join(missing)}"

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
