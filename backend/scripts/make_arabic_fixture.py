"""Build a small, real Arabic PDF used by the retrieval tests.

The PDF is committed, so tests do not depend on a font being installed. This
script exists so the fixture can be regenerated or edited.

Note on why the text layer needs repair: pymupdf writes Arabic as presentation
forms (U+FE70-FEFF). The text is in correct logical order, but the letters are
shaped glyphs, so `final_ar_normalize` would not match a typed query. The ingest
package folds presentation forms back to base letters, which is why this
fixture works end to end and is a fair test of retrieval.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/amiri/Amiri-Regular.ttf",
]

PAGES = [
    (
        "الوحدة الأولى: الكهربية التيارية",
        [
            "الفصل الأول: التيار الكهربائي",
            "نتناول في هذا الفصل حركة الشحنة الكهربية داخل الموصلات، والمفاهيم الأساسية "
            "التي يعتمد عليها باقي المنهج.",
            # Deliberately does not repeat "شدة التيار الكهربائي": a page that
            # merely lists a term must not outrank the page that defines it, and
            # the fixture should not make that test ambiguous.
            "المفاهيم الأساسية في هذا الفصل هي الشحنة الكهربية، وفرق الجهد، والمقاومة "
            "الكهربية، والقدرة الكهربية.",
        ],
    ),
    (
        "تعريف شدة التيار الكهربائي",
        [
            "تعريف شدة التيار الكهربائي: هي كمية الشحنة الكهربية التي تعبر مقطعا من الموصل في وحدة الزمن.",
            "تقاس شدة التيار بوحدة الأمبير، وهي شحنة مقدارها كولوم واحد تعبر المقطع في ثانية واحدة.",
            "شدة التيار كمية قياسية، ويقاس اتجاهها في الدائرة من القطب الموجب إلى القطب السالب خارج المصدر.",
        ],
    ),
    (
        "قانون أوم",
        [
            "ينص قانون أوم على أن شدة التيار المار في موصل يتناسب طرديا مع فرق الجهد بين "
            "طرفيه، وعكسيا مع مقاومة الموصل.",
            "من أشهر تطبيقات قانون أوم حساب المقاومة الكهربية في الدوائر البسيطة.",
            "المقاومة الكهربية تقاس بوحدة الأوم، وتزداد بزيادة طول الموصل وتقل بزيادة مساحة مقطعه.",
        ],
    ),
]


def build(target: Path) -> Path:
    font = next((f for f in FONT_CANDIDATES if Path(f).exists()), None)
    if font is None:
        print("no Arabic font found; install fonts-noto-core", file=sys.stderr)
        raise SystemExit(1)

    doc = pymupdf.open()
    css = f"@font-face {{font-family: arabic; src: url({font});}}"
    for title, paragraphs in PAGES:
        page = doc.new_page(width=595, height=842)
        body = "".join(f'<p style="margin:0 0 12pt 0;">{p}</p>' for p in paragraphs)
        html = (
            '<div style="font-family: arabic; font-size:13pt; direction:rtl; '
            'text-align:right; line-height:1.7;">'
            f'<h1 style="font-size:20pt; margin:0 0 16pt 0;">{title}</h1>{body}</div>'
        )
        page.insert_htmlbox(pymupdf.Rect(50, 50, 545, 800), html, css=css)

    target.parent.mkdir(parents=True, exist_ok=True)
    doc.save(target)
    doc.close()
    return target


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "arabic_notes.pdf"
    print("wrote", build(out))
