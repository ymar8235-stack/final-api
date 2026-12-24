"""Draw a block document the way the booklet the student trusts is drawn.

The reference is a 20-page Chromium booklet: navy `#1e3a8a`, ink `#1e293b`, no
cover, no index, page 1 already content. Body 9.5 pt, main 10.5, headings 11.5,
tight leading, and not one empty band on any page — density is the spec.

Blocks come from `booklet_blocks`; this module knows nothing about where a block
was filled. A `defs` block from a regex over a textbook definition and a `defs`
block from a model draw the same page, which is the point.
"""



from __future__ import annotations
import re

import os

from . import booklet_blocks as blocks
from .booklet_render import FONT_DIR, arabic_digits

NAVY = "#1e3a8a"
INK = "#1e293b"
MUTED = "#475569"
FAINT = "#64748b"
RULE = "#cad4e0"
TINT = "#f8f9fb"
ORANGE = "#c2410c"
TEAL = "#0f766e"

CSS = """
@font-face { font-family: "KufiX"; src: url("FONTDIR/NotoKufiArabic.ttf"); font-weight: 100 900; }
@font-face { font-family: "AmiriX"; src: url("FONTDIR/Amiri-Regular.ttf"); font-weight: 400; }
@font-face { font-family: "AmiriX"; src: url("FONTDIR/Amiri-Bold.ttf"); font-weight: 700; }

@page {
  size: A4;
  margin: 13mm 14mm 15mm 14mm;
  @bottom-left {
    content: "Page " counter(page) " of " counter(pages);
    font-family: "KufiX"; font-size: 7.5pt; color: #64748b;
    padding-top: 2.5mm;
  }
  @bottom-right {
    content: string(foottitle);
    font-family: "KufiX"; font-size: 7.5pt; color: #64748b;
    padding-top: 2.5mm;
  }
}

html { direction: rtl; }
body {
  font-family: "AmiriX", serif; color: #1e293b;
  font-size: 9.5pt; line-height: 1.52; margin: 0;
}
p { margin: 0 0 1.6mm; text-align: justify; }
b, strong { color: #1e293b; font-weight: 700; }

/* 1. document header: no band, no cover — page 1 is already content */
.doc-head { margin-bottom: 3.5mm; }
.doc-eyebrow {
  font-family: "KufiX"; font-weight: 700; font-size: 8pt; color: #c2410c;
  letter-spacing: .1px; margin-bottom: .8mm;
}
.doc-title {
  font-family: "KufiX"; font-weight: 800; font-size: 19pt; color: #1e3a8a;
  line-height: 1.15; margin-bottom: 1.2mm;
}
.doc-sub { font-size: 8.4pt; color: #475569; line-height: 1.45; }
.doc-rule { border-top: 1.1pt solid #1e3a8a; margin-top: 2.4mm; }

/* 2. part band */
.part-band {
  background: #1e3a8a; color: #fff; font-family: "KufiX"; font-weight: 700;
  font-size: 11pt; padding: 2.1mm 3.5mm; margin: 3mm 0 2.6mm;
  display: flex; align-items: center; gap: 2.4mm; break-after: avoid;
}
.part-band .sq { width: 2.4mm; height: 2.4mm; background: #c2410c; display: inline-block; }

/* 3. chapter header */
.ch-head {
  font-family: "KufiX"; font-weight: 700; font-size: 11.5pt; color: #1e3a8a;
  text-align: center; padding-bottom: 1.6mm; border-bottom: .8pt solid #1e3a8a;
  margin: 0 0 3mm; break-after: avoid;
}

/* 4. numbered topic heading */
.topic { break-inside: auto; margin: 0 0 3.2mm; }
.topic-h {
  font-family: "KufiX"; font-weight: 700; font-size: 11pt; color: #0f766e;
  display: flex; align-items: baseline; gap: 1.6mm; margin: 2.4mm 0 1.6mm;
  break-after: avoid;
}
.topic-h .n { font-weight: 800; }
.topic-h .sq { width: 1.8mm; height: 1.8mm; background: #0f766e; display: inline-block; }
/* his rule is teal and belongs to each paragraph, not to the whole topic body:
   two short segments beside two definitions, not one line down the page */
.topic-body > p, .topic-body > .def {
  border-right: .7mm solid #0f766e; padding-right: 3mm; margin-right: 0;
}

/* 5. definition paragraphs */
.def { margin: 0 0 1.5mm; text-align: justify; }
.def .term { font-weight: 700; color: #1e293b; }

/* 6. comparison table */
table.cmp { width: 100%; border-collapse: collapse; margin: 1.6mm 0 2.6mm; font-size: 8.8pt; }
table.cmp th {
  background: #1e3a8a; color: #fff; font-family: "KufiX"; font-weight: 700; font-size: 8.4pt;
  padding: 1.5mm 2mm; text-align: center; border: .3pt solid #1e3a8a;
}
table.cmp td {
  padding: 1.4mm 2mm; border: .3pt solid #cad4e0; vertical-align: top; line-height: 1.45;
}
table.cmp tr:nth-child(even) td { background: #f8f9fb; }
table.cmp td.axis {
  background: #eef2f8; font-family: "KufiX"; font-weight: 700; font-size: 8.2pt;
  color: #1e3a8a; text-align: center; width: 22%;
}

/* 7. bullet list */
ul.bul { margin: .6mm 0 1.8mm; padding-right: 4.6mm; list-style: none; }
ul.bul > li { position: relative; margin-bottom: .7mm; text-align: justify; }
ul.bul > li:before {
  content: ""; position: absolute; right: -3.4mm; top: 1.5mm;
  width: 1.5mm; height: 1.5mm; background: #1e3a8a;
}
ol.sub { margin: .4mm 0 .6mm; padding-right: 5mm; }
ol.sub > li { margin-bottom: .3mm; }

/* 8. figure */
.fig { border: .4pt solid #cad4e0; padding: 2mm; margin: 2mm 0 1mm; break-inside: avoid; }
.fig .cap {
  font-size: 8pt; color: #475569; text-align: center; padding: 1.4mm 0 .4mm;
  border-top: .3pt solid #e6ebf2; margin-top: 1.6mm;
}
.fig img { width: 100%; }

/* 9. question bank */
.q-head {
  font-family: "KufiX"; font-weight: 700; font-size: 10.5pt; color: #c2410c;
  border-bottom: .7pt solid #c2410c; padding-bottom: 1.1mm; margin: 3.4mm 0 2mm;
  break-after: avoid;
}
.q-row { margin: 0 0 1.1mm; text-align: justify; break-inside: avoid; }
.q-row .n { color: #c2410c; font-weight: 700; }
.q-row .tag {
  font-family: "KufiX"; font-weight: 700; font-size: 7.6pt; color: #0f766e;
  background: #ecfdf5; border-radius: .8mm; padding: 0 1.1mm; margin: 0 .8mm;
}
.q-row .opt { color: #334155; }

/* 11. answer key */
.answer-key {
  margin: 2.4mm 0 0; font-size: 8.6pt; line-height: 1.6; color: #1e293b;
  border-top: .5pt solid #cad4e0; padding-top: 1.8mm; text-align: justify;
}
.answer-key .h {
  font-family: "KufiX"; font-weight: 700; font-size: 9.2pt; color: #1e3a8a;
  display: block; margin-bottom: 1mm;
}
"""


_NUMBER_RUN = re.compile(r"[0-9\u0660-\u0669]+(?:\s*[-–]\s*[0-9\u0660-\u0669]+)?")

dropped_chars: set[str] = set()

_UNDRAWABLE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f"  # control bytes: what the boxes actually were
    "\ue000-\uf8ff"      # private use: the segmenter's own symbols
    "\ufffd"               # the replacement character
    "\u25a0-\u25ff"       # geometric shapes, the box itself
    "\u2600-\u27bf"       # symbols and dingbats the Arabic face has no glyph for
    "]"
)


_SEPARATED_NUMBER = re.compile(
    r"([0-9\u0660-\u0669]+)\s*[-–]\s*([0-9\u0660-\u0669]+)"
)


def keep_number_order(text: str) -> str:
    """«١-٢» prints as «٢-١» unless the hyphen is anchored.

    Arabic-Indic digits are bidi class AN and the hyphen between them is a
    neutral: in a right-to-left line that neutral takes the paragraph direction and
    the two numbers swap places, so a student looking for lesson 2 of unit 1 is
    sent to lesson 1 of unit 2. Isolate characters (U+2066) are dropped by the
    shaper and a dir="ltr" span does not survive either — both measured on the
    text layer. A left-to-right mark on each side of the hyphen does survive it:
    the extracted text then reads ١ then - then ٢ in that order.
    """
    return _SEPARATED_NUMBER.sub(
        lambda m: f"{m.group(1)}\u200e-\u200e{m.group(2)}", text or ""
    )


def drawable(text: str) -> str:
    """What the page can actually print.

    A character the font has no glyph for is drawn as an empty box, and a run of
    them is a line the student cannot read — «معامل الارتباط الخطي □ □ □ الشكل □».
    A missing glyph has to be invisible, not a visible failure, so anything the
    Kufi face cannot draw becomes a space. What was dropped is recorded on the
    module so the segmenter's output can be inspected later.
    """
    body = str(text if text is not None else "")
    dropped = _UNDRAWABLE.findall(body)
    if dropped:
        dropped_chars.update(dropped)
    return _UNDRAWABLE.sub(" ", body)


_MARKUP = re.compile(r"[\\$]")


def _plain(text) -> str:
    """Drop a sentence carrying markup rather than printing it literally."""
    value = "" if text is None else str(text)
    if not _MARKUP.search(value):
        return value
    sentences = re.split(r"(?<=[.!؟:؛])\s+", value)
    return " ".join(s for s in sentences if not _MARKUP.search(s)).strip()


def _esc(text) -> str:
    from html import escape

    return escape(keep_number_order(arabic_digits(drawable(_plain(text)))))


def _doc_head(doc: dict) -> str:
    return f"""<div class="doc-head">
  <div class="doc-eyebrow">{_esc(doc.get('eyebrow'))}</div>
  <div class="doc-title">{_esc(doc.get('title_ar'))}</div>
  <div class="doc-sub">{_esc(doc.get('subtitle'))}</div>
  <div class="doc-rule"></div>
</div>"""


def _part_band(title: str) -> str:
    return f'<div class="part-band"><span class="sq"></span><span>{_esc(title)}</span></div>'


def _chapter_head(ch: dict) -> str:
    title = _esc(ch.get("title_ar"))
    return f'<div class="ch-head">{title}</div>'


def _block(blk: dict) -> str:
    kind = blk.get("type")
    if kind == "defs":
        return "".join(
            f'<div class="def"><span class="term">{_esc(item.get("term"))}:</span> '
            f'{_esc(blocks.strip_page_markers(item.get("text")))}</div>'
            for item in blk.get("items") or []
        )
    if kind == "para":
        return "".join(
            f"<p>{_esc(blocks.strip_page_markers(p))}</p>" for p in blk.get("paragraphs") or []
        )
    if kind == "note":
        return f'<p><b>ملاحظة:</b> {_esc(blk.get("text"))}</p>'
    if kind == "table":
        header = blk.get("header") or []
        head = "".join(f"<th>{_esc(h)}</th>" for h in header)
        rows = []
        for row in blk.get("rows") or []:
            cells = []
            for i, cell in enumerate(row):
                cls = ' class="axis"' if (i == 0 and blk.get("axis")) else ""
                cells.append(f"<td{cls}>{_esc(blocks.strip_page_markers(cell))}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        return f'<table class="cmp"><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    if kind == "list":
        lead = f'<b>{_esc(blk.get("lead"))}:</b> ' if blk.get("lead") else ""
        items = []
        for item in blk.get("items") or []:
            text = _esc(blocks.strip_page_markers(item.get("text")))
            sub = item.get("sub") or []
            subs = (
                "<ol class=\"sub\">" + "".join(f"<li>{_esc(s)}</li>" for s in sub) + "</ol>"
                if sub
                else ""
            )
            items.append(f"<li>{text}{subs}</li>")
        return f'<div>{lead}</div><ul class="bul">{"".join(items)}</ul>' if lead else (
            f'<ul class="bul">{"".join(items)}</ul>'
        )
    if kind == "figure":
        spec = blk.get("spec") or {}
        inner = (
            f'<img src="{_esc(spec["src"])}"/>' if spec.get("src") else
            f'<div style="height:34mm;background:#f8f9fb;border:.3pt dashed #cad4e0"></div>'
        )
        return f'<div class="fig">{inner}<div class="cap">{_esc(blk.get("caption"))}</div></div>'
    raise blocks.SchemaError([f"no renderer for block {kind!r}"])


def _ordinal(tp: dict) -> str:
    """The topic's number, unless the title already begins with one.

    «٢. ١-٢ الانحدار» is two numbers in a row and reads as noise; the book's own
    section number belongs in the title, and the ordinal then has nothing to add.
    """
    title = str(tp.get("title") or "")
    if re.match(r"^\s*[0-9\u0660-\u0669]+\s*[-–]", title):
        return ""
    return f"{tp.get('n')}."


def _title_html(title) -> str:
    """A title whose section number reads the way the book prints it.

    «١-٢» is digits and a hyphen; in a right-to-left line the bidi algorithm runs
    them the other way and it prints «٢-١», which is the wrong lesson. Isolate
    characters did not survive the layout engine, so the number run gets a span
    with its own direction.
    """
    from html import escape

    return escape(keep_number_order(arabic_digits(drawable(title))))


def _topic(tp: dict) -> str:
    if not tp.get("blocks"):
        # a heading with nothing under it printed a square and a line of air
        return ""
    body = "".join(_block(b) for b in tp.get("blocks") or [])
    return f"""<div class="topic">
  <div class="topic-h"><span class="sq"></span><span class="n">{_esc(_ordinal(tp))}</span>
    <span>{_title_html(tp.get('title'))}</span></div>
  <div class="topic-body">{body}</div>
</div>"""


def _questions(ch: dict) -> str:
    items = ch.get("questions") or []
    if not items:
        return ""
    rows = []
    for q in items:
        options = ""
        if q.get("options"):
            letters = "أبتثجحخدذرزسشصضطظعغفقكلمنهوي"
            options = " ".join(
                f'<span class="opt">({letters[i]}) {_esc(o)}</span>'
                for i, o in enumerate(q["options"])
                if i < len(letters)
            )
        rows.append(
            f'<div class="q-row"><span class="n">{_esc(q.get("n"))}.</span>'
            f'<span class="tag">[{_esc(q.get("tag"))}]</span>'
            f'{_esc(blocks.strip_page_markers(q.get("stem")))} {options}</div>'
        )
    count = blocks.arabic_count(len(items), ("سؤال", "سؤالان", "أسئلة", "سؤالاً"))
    # the document title belongs once, at the top: a section header carries the
    # chapter, the way his does
    label = ch.get("label") or "الفصل"
    head = f'<div class="q-head">بنك أسئلة {_esc(label)} ({_esc(count)})</div>'
    key = ""
    if ch.get("answer_key"):
        key = (
            f'<div class="answer-key"><span class="h">نموذج إجابة {_esc(label)}:</span>'
            f'{_esc(ch["answer_key"])}</div>'
        )
    return head + "".join(rows) + key


def html(doc: dict) -> str:
    blocks.require(doc)
    css = CSS.replace("FONTDIR", FONT_DIR)
    parts = []
    for p in doc["parts"]:
        parts.append(_part_band(p["title"]))
        for ch in p["chapters"]:
            parts.append(_chapter_head(ch))
            parts.append("".join(_topic(t) for t in ch["topics"]))
            parts.append(_questions(ch))
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>{_esc(doc.get('title_ar'))}</title>
<style>{css}
@page {{ @bottom-right {{ content: "{_esc(doc.get('footer_title'))}"; }} }}
</style></head><body>
{_doc_head(doc)}
{''.join(parts)}
</body></html>"""


def to_pdf(doc: dict, out_pdf: str) -> dict:
    """Render the document and say how full each page came out."""
    from weasyprint import HTML

    HTML(string=html(doc)).write_pdf(out_pdf)
    return {"engine": "weasyprint", "pages": page_count(out_pdf), "fills": measure_fill(out_pdf)}


def page_count(path: str) -> int:
    import pymupdf

    return pymupdf.open(path).page_count


def measure_fill(path: str) -> list[int]:
    """How much of the text block each page uses. An empty band is a defect."""
    import pymupdf

    doc = pymupdf.open(path)
    out = []
    for page in doc:
        rect = page.rect
        blocks_ = [b for b in page.get_text("blocks") if b[4].strip()]
        if not blocks_:
            out.append(0)
            continue
        top = min(b[1] for b in blocks_)
        bottom = max(b[3] for b in blocks_)
        usable = rect.height - 2 * 37
        out.append(max(0, min(100, round(100 * (bottom - top) / usable))))
    return out


def page_png(path: str, out_png: str, page: int = 1, dpi: int = 130) -> None:
    import pymupdf

    doc = pymupdf.open(path)
    doc[page - 1].get_pixmap(dpi=dpi).save(out_png)
