"""Digital PDF extraction: text layer, with layout, RTL columns, tables, figures."""
from __future__ import annotations

import re
import statistics

import pymupdf

import re as _re

from . import arabic as ar
from .model import PageOut, RawLine, Seg

_LATIN_RUN = _re.compile(r"[0-9A-Za-z][0-9A-Za-z.,%$€£/\-]*")


_LEAD_PUNCT = tuple(".,،؛:؟!»)…-")


def _prose_score(text: str) -> int:
    """How much a candidate reading looks like real Arabic prose.

    Used to choose between the span order and the rebuilt order, instead of
    trusting either blindly: articles at word starts are good, a line that opens
    with punctuation is bad, and a Latin run glued to Arabic letters is bad.
    """
    words = text.split()
    score = 2 * sum(1 for w in words if w.startswith("ال"))
    stripped = text.lstrip()
    if stripped[:1] in _LEAD_PUNCT:
        score -= 3
    score += len(_re.findall(r"\s[0-9A-Za-z][0-9A-Za-z.,%$€£/\-]*\s", text))
    score -= len(_re.findall(r"[\u0600-\u06FF][0-9A-Za-z]|[0-9A-Za-z][\u0600-\u06FF]", text))
    return score


def logical_from_visual(chars: list[tuple[str, float]]) -> str:
    """Rebuild a visual-order line into logical order.

    Some Arabic PDFs lay a line out right to left glyph by glyph, so extraction
    returns it left to right: punctuation ends up at the wrong end of the line and
    Latin runs come back reversed. Reading the glyphs right to left restores the
    logical order; Latin and digit runs then need flipping back, because they are
    left-to-right inside an RTL line.
    """
    ordered = "".join(ch for ch, _ in sorted(chars, key=lambda t: -t[1]))
    return _LATIN_RUN.sub(lambda m: m.group(0)[::-1], ordered)

HEADING_WORDS = re.compile(
    r"^(ال)?(فصل|باب|وحدة|درس|مبحث|ملحق|قسم|تمرين|تمارين|مثال|أمثلة|نشاط|تعريف|ملاحظة|"
    r"قانون|قاعدة|خلاصة|ملخص|مراجعة|أسئلة|إجابات|مقدمة|خاتمة|فهرس)\b"
)
CAPTION_RE = re.compile(r"^(شكل|جدول|صورة|مخطط|رسم|معادلة)\s*[\(\)\-–:]*\s*[0-9\u0660-\u0669]")
LIST_RE = re.compile(r"^\s*(?:[-•*–—]|[0-9\u0660-\u0669]{1,2}\s*[\).\-]|[أ-ي]\s*[\).])\s+")


_GLUED_LATIN = _re.compile(
    r"(?<=[\u0600-\u06FF])(?=[0-9A-Za-z])|(?<=[0-9A-Za-z])(?=[\u0600-\u06FF])")
_LEAD_RUN = _re.compile(r"^[.,،؛:؟!»)\-…]+")


def _fix_edges(text: str) -> str:
    """Two visible bidi defects left by every extraction order.

    1. A line that opens with a full stop or a comma: in an RTL line the character
       at the visual left edge is the logical end, so the punctuation belongs at the
       end of the line. The one exception is a list marker, which comes back as
       ".A" / ".4" and is really "A." / "4.".
    2. A Latin run glued to Arabic letters ("وWatson's"): Arabic and Latin do not
       join, so the missing space is restored on both sides.
    """
    t = text.strip()
    m = _re.match(r"^([.,،؛:؟!»)\-…]+)\s*([0-9A-Za-z]{1,3})(?=\s|$)", t)
    if m:
        t = m.group(2) + m.group(1) + t[m.end():]
    else:
        lead = _LEAD_RUN.match(t)
        if lead and t[:1] != "«":
            t = (t[lead.end():] + lead.group(0)).strip()
    return _GLUED_LATIN.sub(" ", t)


# Section titles are detected from typography, and how wide that net is changes
# both what a citation can show and how often it shows a label instead of a subject.
# Strict (the default): a title must be larger than the body, so on a book whose
# headings are bold at body size we find almost none - which is the truthful answer.
# Middle ground: also accept a bold-at-body-size line that is short, does not end a
# sentence and stands off from the text above it.
# Measured on 151 pages of each book, package 0.1.10:
#   strict        accounting 30 titles / statistics 5
#   middle ground accounting 195 titles / statistics 134, and a student then reads
#                 «فكر مليًا» or «اسئلة وتمارين غير محلولة» as the section a quote
#                 came from. Coverage bought with density.
BOLD_AT_BODY_HEADINGS = False


_LATIN_WORD = _re.compile(r"[A-Za-z][A-Za-z'\u2019\-]{3,}")


def latin_font_health(doc, sample: int = 3) -> dict:
    """Per font: does this font's Latin text layer match what is printed?

    Some subset fonts carry a broken glyph-to-character map, so their Latin comes
    back as nonsense ("lCoC" for "Coll") while the Arabic on the same page is fine.
    That is not an ordering problem and reversing it makes it worse, so the check is
    against the page image: crop the span, read it with the Latin model, compare.
    Decided per font, because a book mixes good fonts with broken ones.
    """
    import difflib
    import subprocess
    import tempfile

    scores: dict[str, list[float]] = {}
    tried: dict[str, int] = {}
    for page in doc:
        try:
            d = page.get_text("rawdict")
        except Exception:
            continue
        for b in d["blocks"]:
            if b.get("type") != 0:
                continue
            for l in b.get("lines", []):
                for sp in l.get("spans", []):
                    txt = sp.get("text") or "".join(c.get("c", "") for c in sp.get("chars", []))
                    if not _LATIN_WORD.search(txt or ""):
                        continue
                    font = sp.get("font", "") or "?"
                    if tried.get(font, 0) >= sample:
                        continue
                    tried[font] = tried.get(font, 0) + 1
                    try:
                        clip = pymupdf.Rect(sp["bbox"][0] - 2, sp["bbox"][1] - 2,
                                            sp["bbox"][2] + 2, sp["bbox"][3] + 2)
                        pix = page.get_pixmap(clip=clip, dpi=250)
                        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
                            path = fh.name
                        pix.save(path)
                        out = subprocess.run(["tesseract", path, "-", "-l", "eng", "--psm", "7"],
                                             capture_output=True, text=True).stdout
                        ocr = " ".join(_LATIN_WORD.findall(out))
                        ext = " ".join(_LATIN_WORD.findall(txt))
                        if ocr and ext:
                            scores.setdefault(font, []).append(
                                difflib.SequenceMatcher(None, ext.lower(), ocr.lower()).ratio())
                    except Exception:
                        continue
    return {f: sum(v) / len(v) for f, v in scores.items() if v}


def _reread_latin(page, bbox, text: str) -> str:
    """Replace the Latin runs of one line with what the page image says."""
    import subprocess
    import tempfile
    try:
        clip = pymupdf.Rect(bbox[0] - 2, bbox[1] - 2, bbox[2] + 2, bbox[3] + 2)
        pix = page.get_pixmap(clip=clip, dpi=250)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            path = fh.name
        pix.save(path)
        out = subprocess.run(["tesseract", path, "-", "-l", "eng", "--psm", "7"],
                             capture_output=True, text=True).stdout
        words = _LATIN_WORD.findall(out)
        if not words:
            return text
        it = iter(words)
        replaced = _LATIN_WORD.sub(lambda m: next(it, m.group(0)), text)
        return replaced
    except Exception:
        return text


def _line_from_spans(spans, bbox) -> RawLine | None:
    spans = [s for s in spans if s.get("text", "").strip() or s.get("chars")]
    if not spans:
        return None
    # rawdict spans normally carry "text", but a PDF written by some generators
    # (and by pymupdf's own writer) returns chars only: rebuild rather than lose the line
    text = "".join(s.get("text") or "".join(c.get("c", "") for c in s.get("chars", []))
                   for s in spans)
    size = max(float(s["size"]) for s in spans)
    bold = any((int(s["flags"]) & 16) or "bold" in s["font"].lower() for s in spans)
    fonts: dict[str, int] = {}
    for sp in spans:
        name = sp.get("font") or "?"
        fonts[name] = fonts.get(name, 0) + len(sp.get("text") or sp.get("chars") or []) or 1
    font = max(fonts, key=fonts.get) if fonts else "?"
    chars = [(c["c"], c["bbox"][0]) for s in spans for c in s.get("chars", []) if c.get("c")]
    rebuilt = False
    if chars:
        candidate = logical_from_visual(chars)
        if candidate != text and _prose_score(candidate) > _prose_score(text):
            text = candidate
            rebuilt = True
    rl = RawLine(text=ar.normalize(_fix_edges(text)), bbox=tuple(bbox), size=size, bold=bold)
    rl.rebuilt = rebuilt
    rl.font = font
    return rl


def _column_order(lines: list[RawLine], page_width: float) -> list[RawLine]:
    """Order lines into columns (RTL: rightmost column first), then top-down."""
    if len(lines) < 4:
        return sorted(lines, key=lambda l: (round(l.bbox[1], 1), -l.bbox[0]))
    # x-projection: count how many lines cover each x bucket
    step = max(1.0, page_width / 200.0)
    buckets = int(page_width / step) + 1
    cover = [0] * buckets
    for l in lines:
        a = int(l.bbox[0] / step)
        b = min(buckets - 1, int(l.bbox[2] / step))
        for i in range(max(0, a), b + 1):
            cover[i] += 1
    # gutters: runs of empty buckets at least 2.5% of the width, not at the edges
    gutters = []
    i = 0
    while i < buckets:
        if cover[i] == 0:
            j = i
            while j < buckets and cover[j] == 0:
                j += 1
            if i > 2 and j < buckets - 2 and (j - i) * step > page_width * 0.025:
                gutters.append((i * step, j * step))
            i = j
        else:
            i += 1
    if not gutters:
        return sorted(lines, key=lambda l: (round(l.bbox[1] / 3.0), -l.bbox[0]))
    edges = [0.0] + [(a + b) / 2 for a, b in gutters] + [page_width + 1]
    cols: list[list[RawLine]] = [[] for _ in range(len(edges) - 1)]
    for l in lines:
        cx = l.cx
        for k in range(len(edges) - 1):
            if edges[k] <= cx < edges[k + 1]:
                cols[k].append(l)
                break
    out: list[RawLine] = []
    for col in reversed(cols):  # RTL page: right column is read first
        out.extend(sorted(col, key=lambda l: (round(l.bbox[1], 1), -l.bbox[0])))
    return out


def _classify(lines: list[RawLine], page: pymupdf.Page, body_size: float) -> list[Seg]:
    segs: list[Seg] = []
    width, height = page.rect.width, page.rect.height
    sizes = sorted({round(l.size, 1) for l in lines if l.size > 0}, reverse=True)
    heading_sizes = [s for s in sizes if s >= body_size * 1.10][:3]
    for l in lines:
        text = l.text
        if not text:
            continue
        top_band = l.bbox[1] < height * 0.075
        bottom_band = l.bbox[3] > height * 0.925
        label = ar.parse_page_label(text) if (top_band or bottom_band) else None
        if label:
            segs.append(Seg("page_number", text, l.bbox, 1.0, meta={"page_label": label}))
            continue
        if top_band or bottom_band:
            segs.append(Seg("header" if top_band else "footer", text, l.bbox, 0.95))
            continue
        if re.search(r"\.{4,}\s*[0-9\u0660-\u0669]*\s*$", text) or re.search(r"\.{4,}", text):
            segs.append(Seg("paragraph", text, l.bbox, 1.0, meta={"toc": True}))
            continue
        if CAPTION_RE.match(text):
            segs.append(Seg("figure_caption", text, l.bbox, 0.95, meta={"block": l.block}))
            continue
        if l.size < body_size * 0.86 and l.bbox[1] > height * 0.80:
            segs.append(Seg("footnote", text, l.bbox, 0.9, meta={"block": l.block}))
            continue
        math = ar.math_ratio(text)
        if math > 0.55 and ar.arabic_ratio(text) < 0.45 and len(text) > 3:
            segs.append(Seg("equation", text, l.bbox, 0.85, meta={"block": l.block}))
            continue
        level = None
        centered = abs(l.cx - width / 2) < width * 0.12
        numbered = bool(re.match(r"^[0-9\u0660-\u0669]+([.\-][0-9]+)*\s+\S", text))
        if l.size in heading_sizes and len(text) <= 110 and (l.bold or centered or l.size >= body_size * 1.3):
            level = heading_sizes.index(l.size) + 1
        elif l.bold and len(text) <= 60 and not text.endswith((".", ",", ":")):
            if HEADING_WORDS.match(text) or (numbered and l.size >= body_size) or (centered and l.size >= body_size * 1.02):
                level = 3
        if level or (l.size >= body_size * 1.35 and len(text) <= 110):
            segs.append(Seg("heading", text, l.bbox, 0.95, level=level or 1,
                            meta={"block": l.block, "size": round(l.size, 1),
                                  "bold": bool(l.bold),
                                  **({"latin_reread": True} if getattr(l, "latin_reread", False) else {})}))
            continue
        if HEADING_WORDS.match(text) and len(text) < 60:
            segs.append(Seg("heading", text, l.bbox, 0.8, level=3,
                            meta={"block": l.block, "size": round(l.size, 1),
                                  "bold": bool(l.bold),
                                  **({"latin_reread": True} if getattr(l, "latin_reread", False) else {})}))
            continue
        if LIST_RE.match(text):
            segs.append(Seg("list_item", LIST_RE.sub("", text), l.bbox, 0.95,
                            meta={"block": l.block, "size": round(l.size, 1),
                                  "bold": bool(l.bold),
                                  **({"latin_reread": True} if getattr(l, "latin_reread", False) else {})}))
            continue
        segs.append(Seg("paragraph", text, l.bbox, 1.0,
                        meta={"size": round(l.size, 1), "bold": bool(l.bold),
                              "block": l.block}))
    _mark_title_candidates(segs, body_size)
    return segs


# A short bold label is a label, not a section subject. These are the words the
# accounting book uses for its boxes and exercises; the list is a filter on labels,
# not a list of the titles we hope to find.
LABEL_RE = re.compile(
    r"^(ال)?(مثال|أمثلة|تعريف|القانون|المطلوب|ملاحظة|نشاط|تمرين|تمارين|سؤال|أسئلة|"
    r"حل|إجابة|تذكير|خلاصة|ملخص|مراجعة|هدف|أهداف|مقدمة)\b")


def _mark_title_candidates(segs: list[Seg], body_size: float) -> None:
    """Mark the segments that look like section titles from typography alone.

    A section title is set above the body (larger, or bold at body size), is short,
    is not a label, does not end a sentence, and has body text under it on the same
    page. Everything else is left unmarked, and an unmarked region simply has no
    section rather than borrowing the chapter.
    """
    def level_for(size: float, bold: bool) -> int | None:
        if not size:
            return None
        ratio = size / (body_size or size)
        # absolute margin as well as a ratio: a document-level body-size estimate
        # that is 2 pt off must not switch the whole feature off
        if ratio >= 1.55 and size >= (body_size or 0) + 1.0:
            return 1
        if ratio >= 1.28 and size >= (body_size or 0) + 1.0:
            return 2
        if ratio >= 1.2 and size >= (body_size or 0) + 1.0:
            return 3
        # bold at body size is how many textbooks set their headings; it is also
        # how they set their labels and bold phrases inside a sentence, so this
        # level is granted only to a short line that does not end a sentence, is
        # set off from the text above it (checked below) and is joined to its
        # neighbours. It is the widest net in this function and it is level 3.
        if BOLD_AT_BODY_HEADINGS and bold and ratio >= 0.98:
            return 3
        return None

    for i, s in enumerate(segs):
        if s.kind in {"header", "footer", "page_number", "figure", "table",
                      "equation", "figure_caption"}:
            continue
        text = (s.text or "").strip()
        if not text:
            continue
        lvl = level_for(float(s.meta.get("size") or 0), bool(s.meta.get("bold")))
        if not lvl:
            continue
        words = text.split()
        # a title is a phrase: longer than this is a sentence that happens to be
        # set a little larger, which is how marginal notes and pull-quotes arrive
        if not (1 <= len(words) <= 9):
            continue
        if text.endswith((":", ".", "،", "؛", "!", "?")):
            continue
        if LABEL_RE.match(text) and len(words) <= 3:
            continue
        if ar.arabic_ratio(text) < 0.5:
            continue
        # density: a title is a phrase, not a word, and a chapter heading is set
        # well above the body. Without this the bold marginal labels win by count.
        # density: a title is a phrase, not a word, and a chapter heading is set
        # well above the body. Without this the bold marginal labels win by count.
        ratio = float(s.meta.get("size") or 0) / (body_size or 1.0)
        if len(words) < 4 and ratio < 1.55:
            continue
        if BOLD_AT_BODY_HEADINGS and ratio < 1.2:
            # a bold line at body size is often a bold phrase inside a sentence: it
            # must stand off from the line above it, the way a heading does
            above = [x for x in segs[:i] if x.bbox]
            gap = (s.bbox[1] - above[-1].bbox[3]) if above else 999.0
            if gap < 0.45 * float(s.meta.get("size") or 10):
                continue
        if not any(x.kind in {"paragraph", "list_item"}
                   and len((x.text or "").strip()) >= 40 for x in segs[i + 1:]):
            continue
        s.meta["title_candidate"] = True
        s.meta["title_level"] = lvl
        s.meta["title_text"] = text

    # a title that wraps onto a second line is one title, not two: join a run of
    # candidates set at the same size whose lines sit directly under each other
    prev = None
    for s in segs:
        if s.meta.get("title_candidate"):
            if (prev is not None and s.meta.get("size") == prev.meta.get("size")
                    and (s.bbox[1] - prev.bbox[3]) < 0.8 * float(s.meta.get("size") or 10)):
                prev.meta["title_text"] = prev.meta["title_text"] + " " + (s.text or "").strip()
                s.meta["title_candidate"] = False
                s.meta["title_continuation"] = True
                continue
            prev = s
        else:
            prev = None
    return None


def _tables(page: pymupdf.Page) -> list[Seg]:
    out: list[Seg] = []
    try:
        found = page.find_tables()
    except Exception:
        return out
    for t in getattr(found, "tables", []):
        try:
            rows = t.extract()
        except Exception:
            continue
        # Table cells come out of the PDF in visual order even when the body text does
        # not. Normalise first (presentation forms score zero on the reversal test),
        # then decide once for the whole table: a short cell like "أساسي" carries no
        # signal on its own, but the joined table does.
        rows = [[ar.normalize((c or "").replace("\n", " ")) for c in row] for row in rows]
        joined = " ".join(c for r in rows for c in r if c)
        # majority vote over the cells as well as the joined text: a table of long
        # prose cells dilutes the joined ratio even when every cell is reversed
        arabic_cells = [c for r in rows for c in r
                        if c and len(c.split()) >= 3 and ar.arabic_ratio(c) > 0.5]
        votes = sum(1 for c in arabic_cells if ar.reversed_ratio(c) >= 0.4)
        by_cells = bool(arabic_cells) and votes / len(arabic_cells) >= 0.5
        force_unreverse = ar.reversed_ratio(joined) >= 0.4 or by_cells
        if force_unreverse:
            rows = [[ar.unreverse_words(c, force=True) for c in row] for row in rows]
        rows = [r for r in rows if any(c.strip() for c in r)]
        if len(rows) < 2:
            continue
        text = "\n".join(" | ".join(r) for r in rows)
        row_boxes = []
        try:
            for row in t.rows:
                xs0 = [c[0] for c in row.cells if c]
                ys0 = [c[1] for c in row.cells if c]
                xs1 = [c[2] for c in row.cells if c]
                ys1 = [c[3] for c in row.cells if c]
                row_boxes.append((min(xs0), min(ys0), max(xs1), max(ys1)) if xs0 else None)
        except Exception:
            row_boxes = []
        out.append(
            Seg(
                "table",
                text,
                tuple(t.bbox),
                0.9,
                meta={"rows": len(rows), "cols": max(len(r) for r in rows), "cells": rows,
                      "row_boxes": row_boxes, "parsed": True,
                      "cells_reversed_repaired": force_unreverse},
            )
        )
    return out


def _figures(page: pymupdf.Page) -> list[Seg]:
    out: list[Seg] = []
    for info in page.get_image_info():
        bbox = tuple(info["bbox"])
        if bbox[2] - bbox[0] < 40 or bbox[3] - bbox[1] < 40:
            continue
        out.append(
            Seg(
                "figure",
                "",
                bbox,
                0.6,
                meta={"note": "raster image region; pixels only, no text extracted"},
                flags=["not_read"],
            )
        )
    return out


def body_size_for(doc: "pymupdf.Document", sample: int = 15) -> float:
    """Most common font size in the document, weighted by characters."""
    weight: dict[float, int] = {}
    n = doc.page_count
    idx = sorted(set([0, n - 1] + [int(i * (n - 1) / max(1, sample - 1)) for i in range(sample)]))
    for i in idx:
        for b in doc[i].get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for l in b.get("lines", []):
                for sp in l.get("spans", []):
                    if sp["text"].strip():
                        weight[round(float(sp["size"]), 1)] = weight.get(round(float(sp["size"]), 1), 0) + len(sp["text"])
    return max(weight, key=weight.get) if weight else 10.0


def extract_page(page: pymupdf.Page, body_size: float | None = None,
                 broken_latin_fonts: set[str] | None = None) -> PageOut:
    d = page.get_text("rawdict")
    lines: list[RawLine] = []
    rebuilt = 0
    for b in d["blocks"]:
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            rl = _line_from_spans(l.get("spans", []), l.get("bbox", (0, 0, 0, 0)))
            if rl:
                rl.block = str(b.get("number"))
                rebuilt += int(getattr(rl, "rebuilt", False))
                lines.append(rl)
    # body font size: most characters are set at the body size
    weight: dict[float, int] = {}
    for l in lines:
        weight[round(l.size, 1)] = weight.get(round(l.size, 1), 0) + len(l.text)
    page_body = max(weight, key=weight.get) if weight else 10.0
    body_size = body_size or page_body

    if broken_latin_fonts:
        # a font whose Latin layer maps glyphs to the wrong characters: the page
        # image is the only source for those words, so read them from it
        for l in lines:
            if getattr(l, "font", "") in broken_latin_fonts and _LATIN_WORD.search(l.text or ""):
                fixed = _reread_latin(page, l.bbox, l.text)
                if fixed != l.text:
                    l.text = ar.normalize(fixed)
                    l.latin_reread = True
    lines = _column_order(lines, page.rect.width)
    segs = _classify(lines, page, body_size)

    # tables and figures first, then drop text lines that fall inside a table bbox
    table_segs = _tables(page)
    figure_segs = _figures(page)
    table_boxes = [s.bbox for s in table_segs]

    def inside_table(seg: Seg) -> bool:
        if not seg.bbox or seg.kind == "table":
            return False
        cx = (seg.bbox[0] + seg.bbox[2]) / 2
        cy = (seg.bbox[1] + seg.bbox[3]) / 2
        return any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in table_boxes)

    kept = [s for s in segs if not inside_table(s)]
    all_segs = kept + table_segs + figure_segs
    all_segs.sort(key=lambda s: (round((s.bbox or (0, 0, 0, 0))[1], 1), -(s.bbox or (0, 0, 0, 0))[0]))

    label = next((s.meta["page_label"] for s in all_segs if s.kind == "page_number"), None)
    gaps = [
        {"type": "figure", "bbox": s.bbox, "note": "image region: no text layer inside it"}
        for s in figure_segs
    ]
    # vector drawings are invisible to the raster figure detector: charts, diagrams
    # and boxed tables drawn with paths. A page that has many and no figure segment
    # is a page we may not have read, so say so instead of passing it.
    drawings = 0
    try:
        drawings = len(page.get_drawings())
    except Exception:
        drawings = 0
    if drawings >= 40 and not figure_segs:
        gaps.append({
            "type": "possible_unread_figure",
            "count": drawings,
            "note": f"{drawings} vector drawing operations on this page and no figure segment: "
                    f"it may contain a chart, diagram or drawn table we did not read",
        })
    gaps += [
        {"type": "table", "bbox": s.bbox, "note": "detected as table but had no extractable cells"}
        for s in table_segs
        if not s.meta.get("parsed")
    ]
    # a page with nothing on it is not a page we read: it is a page we have no
    # evidence for. Say so instead of returning an empty list that looks clean.
    if not all_segs:
        gaps.append({"type": "empty_page",
                     "note": "no text layer, no image and no recognised table on this page"})
    return PageOut(
        page=page.number + 1,
        method="text",
        width=page.rect.width,
        height=page.rect.height,
        segs=all_segs,
        gaps=gaps,
        page_label=label,
        meta={"body_size": body_size, "lines": len(lines),
              "lines_rebuilt_from_visual": rebuilt, "vector_drawings": drawings},
    )


def extract_pdf_text(path: str, pages: list[int] | None = None) -> list[PageOut]:
    doc = pymupdf.open(path)
    body = body_size_for(doc)
    todo = list(pages or range(1, doc.page_count + 1))
    # some Arabic PDFs store glyphs in visual order: detect once per document
    sample = " ".join(doc[p - 1].get_text("text") for p in todo[:6])
    reversed_doc = ar.looks_reversed(sample)
    # some subset fonts map Latin glyphs to the wrong characters; decided per font
    health = latin_font_health(doc)
    broken = {f for f, score in health.items() if score < 0.5}
    out = []
    for p in todo:
        po = extract_page(doc[p - 1], body, broken)
        # decide per page as well as per document: a book can mix both orders, and a
        # page carries enough words for the signal to be reliable
        page_text = doc[p - 1].get_text("text")
        page_reversed = (ar.reversed_ratio(page_text) >= 0.4
                         and not po.meta.get("lines_rebuilt_from_visual"))
        if reversed_doc or page_reversed:
            # force: the decision was made on the page, so every line on it is
            # transformed, including lines too short to score on their own
            for seg in po.segs:
                if seg.kind in {"figure"} or not seg.text:
                    continue
                if seg.kind == "table":
                    # tables decide their own order from their own cells: PyMuPDF
                    # returns cells logically even when the page text is visual, and
                    # reversing them again is how cells end up backwards
                    continue
                seg.text = ar.normalize(ar.unreverse_words(seg.text, force=True))
                seg.flags.append("text_reversed_repaired")
                seg.meta["reversal_repaired"] = True
            po.meta["reversed_text_layer"] = True
        out.append(po)
    return out
