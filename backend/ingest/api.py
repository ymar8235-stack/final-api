"""Single entry point for the ingest module.

    from ingest import ingest_file
    contract = ingest_file("/path/to/book.pdf", document_id="doc_123")

Nothing here reads environment variables or module-level state: every knob is a
keyword argument with an explicit default, so the API layer owns configuration.
"""
from __future__ import annotations

import os
from typing import Iterable

from . import detect, office, pdf_text, structure
from .structure import SCHEMA_VERSION

__all__ = ["ingest_file", "IngestError", "SCHEMA_VERSION"]

ENGINES = ("tesseract", "paddle", "auto")


class IngestError(RuntimeError):
    """Raised when the input cannot be read at all (unsupported format, bad PDF)."""


def _engine_impl(name: str, *, dpi: int, tessdata_dir: str | None, ocr_lang: str,
                 psm: int, numeric_repair: bool):
    if name == "auto":
        try:
            import paddleocr  # noqa: F401
            name = "paddle"
        except Exception:
            name = "tesseract"
    if name == "paddle":
        from .ocr_paddle import PaddleEngine
        return PaddleEngine(lang=ocr_lang, dpi=dpi)
    from .ocr import TesseractEngine
    return TesseractEngine(tessdata=tessdata_dir, lang=ocr_lang, dpi=dpi,
                           psm=psm, numeric_repair=numeric_repair)


def ingest_file(
    path: str,
    document_id: str,
    *,
    pages: Iterable[int] | None = None,
    dpi: int = 300,
    engine: str = "tesseract",
    tessdata_dir: str | None = None,
    ocr_lang: str = "ara",
    psm: int = 3,
    numeric_repair: bool = True,
    native_docx: bool = False,
) -> dict:
    """Extract one document into the platform contract.

    Args:
        path: file on disk. Format is sniffed from bytes, not the extension.
        document_id: caller's stable id; used as `document.id` and as the prefix
            of every segment id (`<document_id>:p0007:s003`).
        pages: 1-based page list for a partial read; None means the whole file.
        dpi: render resolution for OCR. 300 is the measured default for scans.
        engine: "tesseract" (light, always installable), "paddle" (better Arabic,
            heavy) or "auto" (paddle when importable).
        tessdata_dir: directory holding `ara.traineddata` for Tesseract.
        ocr_lang: Tesseract/Paddle language code, default "ara".
        psm: Tesseract page segmentation mode, default 3.
        numeric_repair: Tesseract path only; re-read digit tokens with the Latin
            model and log every repair.
        native_docx: keep DOCX paragraphs instead of converting to PDF. Faster,
            but the document then has no page numbers.

    Returns:
        dict with keys: document, pages, segments, quality.

    Raises:
        IngestError: unsupported or unreadable input.
        ValueError: bad arguments (empty document_id, engine name, dpi).
    """
    if not document_id or not isinstance(document_id, str):
        raise ValueError("document_id must be a non-empty string")
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {ENGINES}, got {engine!r}")
    if not (72 <= dpi <= 600):
        raise ValueError("dpi must be between 72 and 600")
    if not os.path.exists(path):
        raise IngestError(f"file not found: {path}")

    page_list = [int(p) for p in pages] if pages else None
    fmt = detect.sniff(path)
    _, digest, size = structure.file_id(path)
    warnings: list[str] = []

    if fmt == "pdf":
        prof = detect.pdf_profile(path)
        if page_list:
            page_list = [p for p in page_list if 1 <= p <= prof["page_count"]] or None
        if prof["method"] == "text":
            page_outs = pdf_text.extract_pdf_text(path, page_list)
            extraction = {"method": "text_layer", "engine": "pymupdf", "dpi": None}
            if any(p.meta.get("reversed_text_layer") for p in page_outs):
                warnings.append("visual-order Arabic text layer detected and repaired line by line")
        else:
            impl = _engine_impl(engine, dpi=dpi, tessdata_dir=tessdata_dir,
                                ocr_lang=ocr_lang, psm=psm, numeric_repair=numeric_repair)
            page_outs = [impl.page(pdf_page) for pdf_page in _open_pdf(path, page_list)]
            extraction = {"method": "ocr", "engine": impl.name if hasattr(impl, "name") else "tesseract",
                          "model": ocr_lang, "dpi": dpi}
            if prof["method"] == "hybrid":
                warnings.append("some pages had a text layer; all pages were OCR'd for consistency")
        meta = {"source_file": os.path.basename(path), "format": "pdf", "sha256": digest,
                "bytes": size, "pagination": "pdf_pages",
                "extraction": extraction, "warnings": warnings}

    elif fmt == "image":
        impl = _engine_impl(engine, dpi=dpi, tessdata_dir=tessdata_dir,
                            ocr_lang=ocr_lang, psm=psm, numeric_repair=numeric_repair)
        page_outs = [impl.image(path)]
        meta = {"source_file": os.path.basename(path), "format": "image", "sha256": digest,
                "bytes": size, "pagination": "single_page",
                "extraction": {"method": "ocr", "engine": "tesseract", "model": ocr_lang},
                "warnings": warnings}

    elif fmt == "pptx":
        page_outs = office.extract_pptx(path)
        meta = {"source_file": os.path.basename(path), "format": "pptx", "sha256": digest,
                "bytes": size, "pagination": "slides",
                "extraction": {"method": "native", "engine": "python-pptx"},
                "warnings": warnings + ["page == slide number"]}

    elif fmt == "docx":
        if native_docx:
            page_outs = office.extract_docx_native(path)
            meta = {"source_file": os.path.basename(path), "format": "docx", "sha256": digest,
                    "bytes": size, "pagination": "none",
                    "extraction": {"method": "native", "engine": "python-docx"},
                    "warnings": warnings + ["DOCX has no page numbers: citations need the PDF path"]}
        else:
            pdf_path = office.convert_to_pdf(path)
            if not pdf_path:
                raise IngestError("LibreOffice conversion failed; pass native_docx=True or install libreoffice")
            page_outs = pdf_text.extract_pdf_text(pdf_path, page_list)
            meta = {"source_file": os.path.basename(path), "format": "docx", "sha256": digest,
                    "bytes": size, "pagination": "pdf_pages (via LibreOffice)",
                    "extraction": {"method": "libreoffice->pdf text layer", "engine": "libreoffice + pymupdf"},
                    "warnings": warnings + ["page numbers come from LibreOffice pagination"]}
    else:
        raise IngestError(f"unsupported input format: {fmt}")

    return structure.build_document(document_id, meta, page_outs)


def _open_pdf(path: str, pages: list[int] | None):
    import pymupdf
    doc = pymupdf.open(path)
    todo = pages or range(1, doc.page_count + 1)
    return [doc[p - 1] for p in todo]
