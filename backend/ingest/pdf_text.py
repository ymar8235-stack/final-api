"""Digital PDF extraction: text layer, with layout, RTL columns, tables, figures."""
from __future__ import annotations

import re
import statistics

import pymupdf

from . import arabic as ar
from .model import PageOut, RawLine, Seg

HEADING_WORDS = re.compile(
    r"^(ال)?(فصل|باب|وحدة|درس|مبحث|ملحق|قسم|تمرين|تمارين|مثال|أمثلة|نشاط|تعريف|ملاحظة|"
    r"قانون|قاعدة|خلاصة|ملخص|مراجعة|أسئلة|إجابات|مقدمة|خاتمة|فهرس)\b"
)
CAPTION_RE = re.compile(r"^(شكل|جدول|صورة|مخطط|رسم|معادلة)\s*[\(\)\-–:]*\s*[0-9\u0660-\u0669]")
LIST_RE = re.compile(r"^\s*(?:[-•*–—]|[0-9\u0660-\u0669]{1,2}\s*[\).\-]|[أ-ي]\s*[\).])\s+")


def _line_from_spans(spans, bbox) -> RawLine | None:
    spans = [s for s in spans if s["text"].strip()]
    if not spans:
        return None
    text = "".join(s["text"] for s in spans)
    size = max(float(s["size"]) for s in spans)
    bold = any((int(s["flags"]) & 16) or "bold" in s["font"].lower() for s in spans)
    return RawLine(text=ar.normalize(text), bbox=tuple(bbox), size=size, bold=bold)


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
                            meta={"block": l.block}))
            continue
        if HEADING_WORDS.match(text) and len(text) < 60:
            segs.append(Seg("heading", text, l.bbox, 0.8, level=3, meta={"block": l.block}))
            continue
        if LIST_RE.match(text):
            segs.append(Seg("list_item", LIST_RE.sub("", text), l.bbox, 0.95,
                            meta={"block": l.block}))
            continue
        segs.append(Seg("paragraph", text, l.bbox, 1.0,
                        meta={"size": round(l.size, 1), "block": l.block}))
    return segs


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
        force_unreverse = ar.reversed_ratio(joined) >= 0.4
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


def extract_page(page: pymupdf.Page, body_size: float | None = None) -> PageOut:
    d = page.get_text("dict")
    lines: list[RawLine] = []
    for b in d["blocks"]:
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            rl = _line_from_spans(l.get("spans", []), l.get("bbox", (0, 0, 0, 0)))
            if rl:
                rl.block = str(b.get("number"))
                lines.append(rl)
    # body font size: most characters are set at the body size
    weight: dict[float, int] = {}
    for l in lines:
        weight[round(l.size, 1)] = weight.get(round(l.size, 1), 0) + len(l.text)
    page_body = max(weight, key=weight.get) if weight else 10.0
    body_size = body_size or page_body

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
    gaps += [
        {"type": "table", "bbox": s.bbox, "note": "detected as table but had no extractable cells"}
        for s in table_segs
        if not s.meta.get("parsed")
    ]
    return PageOut(
        page=page.number + 1,
        method="text",
        width=page.rect.width,
        height=page.rect.height,
        segs=all_segs,
        gaps=gaps,
        page_label=label,
        meta={"body_size": body_size, "lines": len(lines)},
    )


def extract_pdf_text(path: str, pages: list[int] | None = None) -> list[PageOut]:
    doc = pymupdf.open(path)
    body = body_size_for(doc)
    todo = list(pages or range(1, doc.page_count + 1))
    # some Arabic PDFs store glyphs in visual order: detect once per document
    sample = " ".join(doc[p - 1].get_text("text") for p in todo[:6])
    reversed_doc = ar.looks_reversed(sample)
    out = []
    for p in todo:
        po = extract_page(doc[p - 1], body)
        # decide per page as well as per document: a book can mix both orders, and a
        # page carries enough words for the signal to be reliable
        page_text = doc[p - 1].get_text("text")
        page_reversed = ar.reversed_ratio(page_text) >= 0.4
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
