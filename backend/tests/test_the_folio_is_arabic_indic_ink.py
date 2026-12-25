"""The folio is the ink the page prints, and the ink is Arabic-Indic.

The app's bar shows the page's own folio beside its position in the file, because
the two are different facts. They stopped looking different when a decimal page
label was added beside Arabic-Indic ink: the same number, twice, in two scripts.
PDF has no Arabic-Indic numbering style, and the readers available return a
UTF-16BE label undecoded, so the file declares no labels at all and the folio is
what `number_pages` stamps. **The folio script is a property of the document, not
of the reader.**
"""

from __future__ import annotations

import pymupdf

from final_engine import booklet_render
from final_engine.booklet import arabic_digits


def _blank_pdf(path, pages=3):
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=595.276, height=841.89)
    doc.save(path)
    doc.close()


def test_every_page_after_the_cover_carries_an_arabic_indic_folio(tmp_path):
    pdf = tmp_path / "booklet.pdf"
    _blank_pdf(str(pdf), pages=3)

    stamped = booklet_render.number_pages(str(pdf), first=2)

    assert stamped == 2
    doc = pymupdf.open(str(pdf))
    corner = pymupdf.Rect(0, doc[1].rect.height - 70, 160, doc[1].rect.height)
    for index in (1, 2):
        ink = doc[index].get_text("text", clip=corner).strip()
        assert ink == arabic_digits(str(index + 1))
        # and never the western digit, which is what a decimal label would say
        assert ink not in {str(index + 1)}
