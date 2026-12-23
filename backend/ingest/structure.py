"""Assemble pages into the platform's JSON contract.

Output shape (stable, versioned):
  document  -> identity, format, method, engine, pagination model
  pages[]   -> physical page, printed page label, per-page quality and gaps
  segments[]-> flat, reading-ordered, page-anchored units with kind + confidence
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone

from . import arabic as ar
from .model import PageOut, Seg

SCHEMA_VERSION = "1.0"


TABLE_KINDS = {"table"}
# a table wider than this is almost certainly a layout the detector split badly;
# it is emitted as one flagged coarse segment rather than as confident rows
MAX_TABLE_COLS = 12


def _looks_like_header(row: list[str]) -> bool:
    if not row:
        return False
    return all(len(c) < 45 for c in row) and not any(re.search(r"[0-9\u0660-\u0669]", c) for c in row)


def _expand_tables(segs: list[Seg], page_no: int) -> list[Seg]:
    """A table becomes a container plus one segment per row, with the column
    headers attached to every row.

    Retrieval needs the row, not the table: "account 401 ... 12,400" should match
    a row that carries its own header names, not a fragment of a 40-line blob.
    """
    out: list[Seg] = []
    table_no = 0
    for s in segs:
        cells = s.meta.get("cells") if s.kind == "table" else None
        if not cells:
            out.append(s)
            continue
        table_no += 1
        table_id = f"p{page_no:04d}t{table_no}"
        cols = max(len(r) for r in cells)
        if cols > MAX_TABLE_COLS:
            out.append(Seg(
                "table", s.text, s.bbox, s.confidence,
                meta={"table_id": table_id, "rows": len(cells), "cols": cols, "cells": cells,
                      "header": None, "parsed": False, "coarse": True,
                      "note": f"column count {cols} exceeds {MAX_TABLE_COLS}: emitted as one "
                              f"coarse table, rows not trusted"},
                flags=["table_over_segmented"],
            ))
            continue
        header = cells[0] if _looks_like_header(cells[0]) else None
        body = cells[1:] if header else cells
        boxes = s.meta.get("row_boxes") or []
        out.append(Seg(
            "table",
            s.text,
            s.bbox,
            s.confidence,
            meta={"table_id": table_id, "rows": len(cells),
                  "cols": max(len(r) for r in cells), "cells": cells,
                  "header": header, "parsed": s.meta.get("parsed", False)},
        ))
        for i, row in enumerate(body):
            if not any(c.strip() for c in row):
                continue
            if header:
                pairs = [f"{h.strip()}: {v.strip()}" if h.strip() else v.strip()
                         for h, v in zip(header, row)]
            else:
                pairs = [c.strip() for c in row]
            text = " | ".join(p for p in pairs if p)
            bbox = boxes[i + (1 if header else 0)] if boxes and len(boxes) > i + (1 if header else 0) else s.bbox
            out.append(Seg(
                "table_row", text, bbox, s.confidence,
                meta={"table_id": table_id, "row": i + 1, "header": header,
                      "cells": [c.strip() for c in row], "parsed": s.meta.get("parsed", False)},
            ))
    return out


def _repair_reversed_page(po) -> None:
    """Last-resort net: if a page's Arabic is mostly letter-reversed, fix the whole page.

    The per-document and per-table decisions run in the extractors; this catches
    pages that disagree with their document (mixed-order PDFs) and any engine that
    hands back visual-order text. It needs a page's worth of words to be safe, so
    short pages are left alone rather than guessed at.
    """
    words = [w for s in po.segs for w in (s.text or "").split()]
    arabic = [w for w in words if w and "\u0600" <= w[0] <= "\u06ff"]
    if len(arabic) < 20:
        return
    joined = " ".join(s.text or "" for s in po.segs)
    if ar.reversed_ratio(joined) < 0.4:
        return
    for s in po.segs:
        if not s.text or s.kind == "figure":
            continue
        if s.kind == "table" and s.meta.get("cells"):
            s.meta["cells"] = [[ar.unreverse_words(c, force=True) if c else c for c in row]
                               for row in s.meta["cells"]]
            s.text = "\n".join(" | ".join(r) for r in s.meta["cells"])
        s.text = ar.normalize(ar.unreverse_words(s.text, force=True))
        if "text_reversed_repaired" not in s.flags:
            s.flags.append("text_reversed_repaired")
    po.meta["reversed_text_layer"] = True


def _gap(g: dict) -> dict:
    """Copy a page gap, normalising every bbox to a JSON array (schema requires arrays)."""
    out = dict(g)
    if out.get("bbox") is not None:
        out["bbox"] = [round(float(v), 1) for v in out["bbox"]]
    if out.get("items"):
        out["items"] = [{"text": it.get("text", ""),
                         "bbox": [round(float(v), 1) for v in it["bbox"]] if it.get("bbox") else None}
                        for it in out["items"]]
    return out


def _merge_paragraphs(segs: list[Seg]) -> list[Seg]:
    out: list[Seg] = []
    for s in segs:
        if (out and s.kind == "paragraph" and out[-1].kind == "paragraph"
                and s.bbox and out[-1].bbox):
            prev = out[-1]
            gap = s.bbox[1] - prev.bbox[3]
            height = max(1.0, prev.bbox[3] - prev.bbox[1])
            same_size = abs(s.meta.get("size", 0) - prev.meta.get("size", 0)) < 0.6
            same_block = s.meta.get("block") == prev.meta.get("block")
            if -height * 0.5 < gap < height * 0.9 and same_size and same_block:
                joiner = "" if prev.text.endswith(("-", "\u0640")) else " "
                prev.text = ar.normalize(prev.text + joiner + s.text)
                prev.bbox = (min(prev.bbox[0], s.bbox[0]), min(prev.bbox[1], s.bbox[1]),
                             max(prev.bbox[2], s.bbox[2]), max(prev.bbox[3], s.bbox[3]))
                prev.confidence = round(min(prev.confidence, s.confidence), 3)
                continue
        out.append(s)
    return out


def build_document(doc_id: str, meta: dict, pages: list[PageOut]) -> dict:
    segments = []
    page_meta = []
    chapter = section = None
    for po in pages:
        _repair_reversed_page(po)
        segs = _expand_tables(_merge_paragraphs(po.segs), po.page)
        for i, s in enumerate(segs, start=1):
            if s.kind == "heading":
                if s.level == 1:
                    chapter, section = s.text, None
                elif s.level == 2:
                    section = s.text
            if s.kind in {"header", "footer", "page_number"}:
                continue
            flags = list(s.flags)
            if s.confidence < 0.6:
                flags.append("low_confidence")
            if s.kind in {"paragraph", "heading", "list_item"} and ar.arabic_ratio(s.text) < 0.35:
                flags.append("mostly_non_arabic")
            seg = {
                "id": f"{doc_id}:p{po.page:04d}:s{i:03d}",
                "document_id": doc_id,
                "page": po.page,
                "page_label": po.page_label,
                "kind": s.kind,
                "text": s.text,
                "confidence": round(float(s.confidence), 3),
                "bbox": [round(float(v), 1) for v in s.bbox] if s.bbox else None,
                # the field a client cuts a crop from; same numbers, obvious name
                "crop_bbox": [round(float(v), 1) for v in s.bbox] if s.bbox else None,
                "reading_order": i,
                "block_id": (f"p{po.page:04d}b{s.meta['block']}" if s.meta.get("block") else None),
                "chapter": chapter,
                "section": section,
                "flags": sorted(set(flags)),
                "source": {"method": po.method, **{k: v for k, v in s.meta.items() if k != "cells"}},
            }
            if s.level:
                seg["heading_level"] = s.level
            if "cells" in s.meta:
                is_row = s.kind == "table_row"
                seg["table"] = {"table_id": s.meta.get("table_id"),
                                "rows": s.meta.get("rows") if not is_row else None,
                                "cols": s.meta.get("cols") if not is_row else None,
                                # a row carries its own flat list of cell values; the
                                # container carries the whole matrix
                                "cells": s.meta["cells"] if not is_row else list(s.meta["cells"]),
                                "parsed": s.meta.get("parsed", False),
                                "header": s.meta.get("header"),
                                "row": s.meta.get("row"),
                                "coarse": bool(s.meta.get("coarse"))}
            segments.append(seg)

        confs = [s.confidence for s in segs if s.kind not in {"figure"}]
        page_meta.append({
            "page": po.page,
            "page_label": po.page_label,
            "method": po.method,
            "width_pt": round(po.width, 1),
            "height_pt": round(po.height, 1),
            "width_px": po.width_px,
            "height_px": po.height_px,
            "segments": len(segs),
            "mean_confidence": round(sum(confs) / len(confs), 3) if confs else None,
            "gaps": [_gap(g) for g in po.gaps],
            **{k: v for k, v in po.meta.items() if k not in {"numeric_repairs"}},
        })

    kinds: dict[str, int] = {}
    for s in segments:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    confs = [s["confidence"] for s in segments if s["kind"] != "figure"]
    repairs = [r for p in pages for r in p.meta.get("numeric_repairs", [])]
    numbers_dropped = sum(p.meta.get("numbers_dropped", 0) for p in pages)
    uncertain_numbers = sum(p.meta.get("uncertain_numbers", 0) for p in pages)
    quality = {
        "segments": len(segments),
        "numbers_detected": sum(p.meta.get("numbers_detected", 0) for p in pages),
        "numbers_dropped": numbers_dropped,
        "uncertain_numbers": uncertain_numbers,
        "pages_with_dropped_numbers": sum(1 for p in pages if p.meta.get("numbers_dropped")),
        "kinds": kinds,
        "mean_confidence": round(sum(confs) / len(confs), 3) if confs else None,
        "low_confidence_segments": sum(1 for s in segments if "low_confidence" in s["flags"]),
        "unreadable_segments": kinds.get("unreadable", 0),
        "figures_not_read": kinds.get("figure", 0),
        "tables_parsed": sum(1 for s in segments if s["kind"] == "table" and s.get("table", {}).get("parsed")),
        "tables_unparsed": sum(1 for s in segments if s["kind"] == "table" and not s.get("table", {}).get("parsed")),
        "pages_with_gaps": sum(1 for p in page_meta if p["gaps"]),
        "pages_without_page_label": sum(1 for p in page_meta if not p["page_label"]),
        "numbers_dropped_warning": (
            "numbers were detected on the page but not placed in any segment; "
            "the text on those pages is not safe for numeric answers"
            if numbers_dropped else None),
        "uncertain_numbers_warning": (
            f"{uncertain_numbers} digit-bearing words were read with low confidence; "
            "treat numeric claims from this document as unverified"
            if uncertain_numbers else None),
        "numeric_repairs": len(repairs),
        "numeric_repair_sample": repairs[:12],
    }
    document = {
        "id": doc_id,
        "schema_version": SCHEMA_VERSION,
        "source_file": meta.get("source_file"),
        "format": meta.get("format"),
        "sha256": meta.get("sha256"),
        "bytes": meta.get("bytes"),
        "page_count": len(pages),
        "language": "ar",
        "direction": "rtl",
        "pagination": meta.get("pagination", "pdf_pages"),
        "extraction": meta.get("extraction", {}),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "warnings": meta.get("warnings", []),
    }
    return {"document": document, "pages": page_meta, "segments": segments, "quality": quality}


def file_id(path: str) -> tuple[str, str, int]:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    name = os.path.splitext(os.path.basename(path))[0]
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in name)[:40]
    return f"{safe}-{digest[:8]}", digest, os.path.getsize(path)
