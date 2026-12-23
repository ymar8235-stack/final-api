"""DOCX and PPTX inputs.

DOCX has no pages of its own, and a citation without a page is useless, so the
default path converts the DOCX to PDF with LibreOffice (free, offline) and
extracts the resulting pagination. `--native` keeps the raw paragraph/table
structure instead and marks the document as unpaginated.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

from . import arabic as ar
from .model import PageOut, Seg

SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")


def convert_to_pdf(src: str, outdir: str | None = None) -> str | None:
    """Convert DOCX/PPTX to PDF with headless LibreOffice. Returns the PDF path."""
    if not SOFFICE:
        return None
    outdir = outdir or tempfile.mkdtemp(prefix="lo-")
    env = dict(os.environ, HOME="/tmp")
    cmd = [SOFFICE, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", outdir, src]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300, env=env)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    pdf = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ".pdf")
    return pdf if os.path.exists(pdf) else None


def _is_rtl_paragraph(par) -> bool:
    xml = par._p.xml
    return 'w:bidi' in xml or 'rtl="1"' in xml or 'w:rtl' in xml


def extract_docx_native(path: str) -> list[PageOut]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(path)
    segs: list[Seg] = []
    body = doc.element.body
    idx = 0
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            par = Paragraph(child, doc)
            text = ar.normalize(par.text)
            if not text:
                continue
            style = (par.style.name or "").lower()
            level = None
            if style.startswith("heading"):
                digits = "".join(c for c in style if c.isdigit())
                level = int(digits) if digits else 1
            elif style in {"title", "subtitle"}:
                level = 1
            kind = "heading" if level else ("list_item" if "list" in style else "paragraph")
            segs.append(Seg(kind, text, None, 1.0, level=level,
                            meta={"anchor": f"para:{idx}", "style": par.style.name,
                                  "rtl": _is_rtl_paragraph(par)}))
            idx += 1
        elif tag == "tbl":
            table = Table(child, doc)
            rows = [[ar.normalize(c.text.replace("\n", " ")) for c in row.cells] for row in table.rows]
            rows = [r for r in rows if any(c.strip() for c in r)]
            if not rows:
                continue
            text = "\n".join(" | ".join(r) for r in rows)
            segs.append(Seg("table", text, None, 0.95,
                            meta={"rows": len(rows), "cols": max(len(r) for r in rows),
                                  "cells": rows, "parsed": True, "anchor": f"table:{idx}"}))
            idx += 1
    return [PageOut(page=1, method="native", width=0, height=0, segs=segs, gaps=[],
                    meta={"pagination": "none",
                          "note": "DOCX has no pages; use the PDF conversion path for page numbers"})]


def extract_pptx(path: str) -> list[PageOut]:
    from pptx import Presentation

    prs = Presentation(path)
    pages: list[PageOut] = []
    for i, slide in enumerate(prs.slides, start=1):
        segs: list[Seg] = []
        for shape in slide.shapes:
            if getattr(shape, "has_table", False) and shape.has_table:
                rows = [[ar.normalize(c.text.replace("\n", " ")) for c in row.cells] for row in shape.table.rows]
                rows = [r for r in rows if any(c.strip() for c in r)]
                if rows:
                    text = "\n".join(" | ".join(r) for r in rows)
                    segs.append(Seg("table", text, None, 0.95,
                                    meta={"rows": len(rows), "cols": max(len(r) for r in rows),
                                          "cells": rows, "parsed": True}))
                continue
            if not getattr(shape, "has_text_frame", False):
                continue
            text = ar.normalize(shape.text_frame.text)
            if not text:
                continue
            ph = shape.placeholder_format.type if shape.is_placeholder else None
            ph_name = str(ph) if ph is not None else ""
            kind, level = "paragraph", None
            if "TITLE" in ph_name:
                kind, level = "heading", 1
            elif "SUBTITLE" in ph_name:
                kind, level = "heading", 2
            lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
            for ln in lines:
                k, lv = kind, level
                if ar.parse_page_label(ln) and len(ln) <= 4:
                    k, lv = "page_number", None
                elif k == "paragraph" and len(ln) < 80 and not ln.endswith((".", "،", ":")) and ln.count(" ") <= 6:
                    k, lv = "heading", 2 if level is None else level
                segs.append(Seg(k, ln, None, 1.0, level=lv,
                                meta={"slide": i, "shape": shape.shape_type and str(shape.shape_type)}))
        label = next((s.text for s in segs if s.kind == "page_number"), None)
        pages.append(PageOut(page=i, method="native", width=0, height=0,
                             segs=[s for s in segs if s.kind != "page_number"], gaps=[],
                             page_label=label,
                             meta={"pagination": "slide", "note": "page == slide number"}))
    return pages
