"""Format sniffing and the digital-vs-scanned decision for PDFs."""
from __future__ import annotations

import os
import statistics

import pymupdf

MAGIC = {
    b"%PDF": "pdf",
    b"PK\x03\x04": "zip",
}


def sniff(path: str) -> str:
    with open(path, "rb") as fh:
        head = fh.read(8)
    for magic, fmt in MAGIC.items():
        if head.startswith(magic):
            if fmt == "zip":
                import zipfile
                with zipfile.ZipFile(path) as z:
                    names = z.namelist()
                if any(n.startswith("word/") for n in names):
                    return "docx"
                if any(n.startswith("ppt/") for n in names):
                    return "pptx"
                return "zip"
            return fmt
    ext = os.path.splitext(path)[1].lower()
    if ext in {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".heic"}:
        return "image"
    if ext in {".docx", ".pptx"}:
        return ext[1:]
    return "unknown"


def pdf_profile(path: str, sample: int = 12) -> dict:
    """Measure the text layer so we can route a PDF to text or OCR extraction."""
    doc = pymupdf.open(path)
    n = doc.page_count
    idx = sorted(set([0, n - 1] + [int(i * (n - 1) / max(1, sample - 1)) for i in range(sample)]))
    chars, images, sizes = [], [], []
    for i in idx:
        page = doc[i]
        chars.append(len(page.get_text("text").strip()))
        images.append(len(page.get_image_info()))
        sizes.append((round(page.rect.width, 1), round(page.rect.height, 1)))
    med_chars = statistics.median(chars) if chars else 0
    med_images = statistics.median(images) if images else 0
    has_text_pages = sum(1 for c in chars if c > 120)
    # a short page with a text layer and no images is still a text page (tables,
    # cover pages, one-page handouts); char count alone misroutes those to OCR
    if med_chars > 200 or (med_chars > 20 and med_images == 0):
        method = "text"
    elif has_text_pages and has_text_pages < len(chars):
        method = "hybrid"
    else:
        method = "ocr"
    return {
        "page_count": n,
        "sampled_pages": [i + 1 for i in idx],
        "median_chars_per_page": med_chars,
        "median_images_per_page": med_images,
        "page_size_pt": sizes[0] if sizes else None,
        "method": method,
        "producer": (doc.metadata or {}).get("producer") or "",
        "creator": (doc.metadata or {}).get("creator") or "",
        "title": (doc.metadata or {}).get("title") or "",
    }
