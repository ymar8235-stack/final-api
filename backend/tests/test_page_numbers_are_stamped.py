"""The page number is stamped after pagination, not counted as pages are added.

A five-page booklet printed «٠» on its last page: the running CSS counter lost its
place when the questions block added a page. A page numbered zero makes a reader
distrust every other number on the sheet, so the number now comes from the
finished page list.
"""

from __future__ import annotations

import subprocess

import pymupdf

from final_engine import booklet_render


def _blank(path: str, pages: int) -> None:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    doc.save(path)
    doc.close()


def test_every_page_after_the_cover_carries_its_own_number(tmp_path):
    pdf = str(tmp_path / "booklet.pdf")
    _blank(pdf, 5)
    assert booklet_render.number_pages(pdf) == 4
    text = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True).stdout
    pages = [p.strip() for p in text.split("\f")]
    assert pages[0] == ""  # the cover is not numbered
    assert pages[1:5] == ["٢", "٣", "٤", "٥"], pages[:5]


def test_the_last_page_is_the_page_count_and_never_zero(tmp_path):
    pdf = str(tmp_path / "booklet.pdf")
    _blank(pdf, 5)
    booklet_render.number_pages(pdf)
    text = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True).stdout
    assert "٠" not in text
    assert "٥" in text
