"""Read the printed page number off the page itself.

Egyptian school books print the number inside a coloured badge at the bottom
centre of the page, not in a header or footer line, and the PDF page index
drifts from it by a dozen pages. The badge is found by colour, its digits are
cropped, inverted and OCR'd with a digit whitelist.
"""
from __future__ import annotations

import re

import numpy as np
import pymupdf
import pytesseract
from PIL import Image, ImageOps
from scipy import ndimage

DIGITS = "٠١٢٣٤٥٦٧٨٩0123456789"


def _digit_read(img: Image.Image) -> str | None:
    """OCR a small crop that should contain only digits."""
    best = None
    for psm in (7, 8, 10, 13):
        try:
            t = pytesseract.image_to_string(
                img, lang="ara+eng",
                config=f"--psm {psm} -c tessedit_char_whitelist={DIGITS}").strip()
        except pytesseract.TesseractError:
            continue
        t = t.replace("\n", " ").strip()
        m = re.search(r"[0-9\u0660-\u0669]{1,3}", t)
        if m:
            score = len(m.group(0))
            if best is None or score > best[0]:
                best = (score, m.group(0))
    return best[1] if best else None


def _badge_candidates(img: Image.Image, dpi: int) -> list[tuple[int, int, int, int]]:
    """Locate the printed page number by its dark digits in the footer band.

    The badge itself is the same orange as the band it sits on, so colour cannot
    isolate it; the digits are dark on orange, and they are the thing we want.
    Small dark components near the horizontal centre are grouped into a number.
    """
    arr = np.asarray(img).astype(int)
    h, w, _ = arr.shape
    top = int(h * 0.78)
    band = arr[top:h, :, :]
    dark = band.max(axis=2) < 120
    lab, n = ndimage.label(dark)
    blobs = []
    for i in range(1, n + 1):
        ys, xs = np.where(lab == i)
        if not (60 < len(ys) < 6000):
            continue
        bw, bh = xs.max() - xs.min(), ys.max() - ys.min()
        if not (4 < bw < 70 and 18 < bh < 90):
            continue
        cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
        if abs(cx - w / 2) > w * 0.16:
            continue
        blobs.append((cx, cy, int(xs.min()), int(ys.min()) + top, int(xs.max()), int(ys.max()) + top))
    # group blobs that sit on the same line and near each other (the digits)
    groups = []
    for b in sorted(blobs, key=lambda b: b[0]):
        for g in groups:
            if abs(b[1] - g[-1][1]) < 40 and abs(b[0] - g[-1][0]) < 90:
                g.append(b)
                break
        else:
            groups.append([b])
    out = []
    for g in groups:
        x0 = min(b[2] for b in g); y0 = min(b[3] for b in g)
        x1 = max(b[4] for b in g); y1 = max(b[5] for b in g)
        if (x1 - x0) < 8 or (y1 - y0) < 20:
            continue
        out.append((x0, y0, x1, y1))
    return out


def badge_label(page: pymupdf.Page, dpi: int = 300, tess_cfg: str = "") -> str | None:
    pix = page.get_pixmap(dpi=dpi)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    for x0, y0, x1, y1 in _badge_candidates(img, dpi):
        bw, bh = x1 - x0, y1 - y0
        inset_x, inset_y = int(bw * 0.10) + 2, int(bh * 0.10) + 2
        crop = img.crop((x0 + inset_x, y0 + inset_y, x1 - inset_x, y1 - inset_y)).convert("L")
        crop = ImageOps.autocontrast(crop).resize((crop.width * 5, crop.height * 5), Image.LANCZOS)
        # digits are dark on orange: threshold dark pixels and invert
        dark = crop.point(lambda v: 0 if v < 110 else 255)
        reads = {}
        for psm in (7, 8, 13):
            got = _digit_read(ImageOps.invert(dark))
            if got:
                reads[psm] = got
        # two independent segmentations must agree before we trust the number
        vals = list(reads.values())
        if vals and all(v == vals[0] for v in vals) and len(vals) >= 1:
            return vals[0]
    return None


def strip_label(page: pymupdf.Page, dpi: int = 300) -> str | None:
    """Fallback for books that do print the number in a header/footer line."""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    h = img.height
    from . import arabic as ar
    for box in ((0, 0, img.width, int(h * 0.08)), (0, int(h * 0.92), img.width, h)):
        strip = ImageOps.autocontrast(img.crop(box))
        try:
            txt = pytesseract.image_to_string(strip, lang="ara+eng", config="--psm 6").strip()
        except pytesseract.TesseractError:
            continue
        for line in txt.splitlines():
            label = ar.parse_page_label(line)
            if label:
                return label
    return None


def page_label(page: pymupdf.Page, dpi: int = 300) -> str | None:
    """Printed page number, or None.

    The badge reader is disabled on purpose: on the ministry book it returns a
    digit that agrees between two reads but is still wrong (page 30 prints ٤٢,
    it says 7). A null label is a known gap; a wrong one poisons every citation,
    so only the header/footer reader is trusted for now.
    """
    return strip_label(page, dpi)
