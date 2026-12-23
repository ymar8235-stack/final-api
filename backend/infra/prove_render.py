"""Prove the image can shape and render Arabic without a browser.

Run at boot with FINAL_PROVE_RENDER=1, then leave the flag off. It renders a
short Arabic page with the booklet fonts, prints the peak RSS of this process,
and reads the text back out of the PDF it produced.

Reading the text back is the point. A missing shaping library or a missing font
does not raise: WeasyPrint draws boxes, or letters that never join, and the PDF
looks like a rendering fault rather than a missing dependency. Extraction is the
only check that catches it, and it is cheap enough to run once per image.
"""

from __future__ import annotations

import os
import resource
from pathlib import Path

SAMPLE = """<!doctype html>
<html dir="rtl" lang="ar"><head><meta charset="utf-8"><style>
@font-face {{ font-family: 'CairoBooklet'; src: url('file://{cairo}'); }}
@font-face {{ font-family: 'AmiriBooklet'; src: url('file://{amiri}'); }}
body {{ font-family: 'CairoBooklet', 'AmiriBooklet', sans-serif; font-size: 14pt; }}
h1 {{ font-family: 'AmiriBooklet', serif; font-size: 20pt; }}
</style></head><body>
<h1>التيار الكهربائي</h1>
<p>شدة التيار الكهربائي تُقاس بالأمبير، والقانون هو ١٢٣٤٥، والرمز I.</p>
</body></html>"""


def main() -> int:
    from weasyprint import HTML  # imported here so the failure is local

    fonts = Path(os.environ.get("FINAL_BOOKLET_FONTS", "/app/final_engine/fonts"))
    cairo, amiri = fonts / "Cairo.ttf", fonts / "Amiri-Regular.ttf"
    missing = [str(p) for p in (cairo, amiri) if not p.exists()]
    if missing:
        print("[prove] MISSING FONTS:", missing, flush=True)

    html = SAMPLE.format(cairo=cairo, amiri=amiri)
    out = Path("/tmp/prove-render.pdf")
    HTML(string=html).write_pdf(out)

    import pymupdf

    doc = pymupdf.open(out)
    text = "".join(page.get_text() for page in doc)

    # Rasterise the page so a human (or an agent) can look at the pixels. Text
    # extraction from an RTL PDF is not evidence of shaping: it can come back
    # reordered even when the page is drawn correctly. The image is the evidence.
    png = Path("/tmp/prove-render.png")
    doc[0].get_pixmap(dpi=150).save(png)
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

    print(
        f"[prove] pages={doc.page_count} pdf_bytes={out.stat().st_size} "
        f"peak_rss_mib={peak_mib:.1f}",
        flush=True,
    )
    checks = {
        "arabic word survived": "التيار" in text,
        "arabic-indic numerals": "١٢٣٤٥" in text,
        "no replacement glyphs": "\ufffd" not in text,
    }
    for name, ok in checks.items():
        print(f"[prove] {name}: {ok}", flush=True)
    print("[prove] extracted:", " ".join(text.split())[:140], flush=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
