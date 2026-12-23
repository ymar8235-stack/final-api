"""Rendering a page, or part of one, to a raster.

A citation in this product is a rectangle on a page, not a paraphrase. The client
has to draw that rectangle over something, and the something has to come from the
page itself: a scanned page has no text to draw, and an unverified number is shown
as a crop of the page rather than as our reading of it.

Rendering happens on demand from the stored PDF. Nothing is pre-rendered, because
the useful rectangle is not known until a citation exists, and a full-page raster
for every page of every book is a lot of bytes to keep for one that may never be
opened.

Cost, measured on the fixtures: opening the PDF and rendering one page at 150dpi
takes tens of milliseconds, and the output for a text page is well under 200KB as
JPEG. A crop is much smaller than a page, which is why the crop form exists: it is
both cheaper and sharper than sending the page and letting the client cut it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pymupdf

# A phone at 150dpi on A4 is roughly 1240x1754. Beyond 300dpi the file grows much
# faster than the legibility does.
MIN_DPI = 72
MAX_DPI = 300
DEFAULT_DPI = 150

# Refuse to build a raster larger than this many pixels, whatever was asked for.
# A whole page at 300dpi is about 8.7M pixels, so this only catches abuse.
MAX_PIXELS = 12_000_000


class RenderError(ValueError):
    """The request cannot be rendered, and the reason is the client's to fix."""


@dataclass(frozen=True)
class RenderedImage:
    """The bytes, and the rectangle they actually cover.

    `clipped` is true when the requested box reached outside the page and was cut
    to fit. The client is told, because a crop that had to be clipped is a crop of
    part of what was asked for, and this product's claim is that a citation is the
    exact place on the page. Silently returning a plausible crop of the wrong
    region is the one failure mode worth spending a header on.
    """

    data: bytes
    clip: tuple[float, float, float, float]
    clipped: bool


def render_page(
    path: Path,
    page_number: int,
    *,
    dpi: int = DEFAULT_DPI,
    box: list[float] | None = None,
    image_format: str = "jpeg",
) -> RenderedImage:
    """Render one page, or one rectangle of it, as JPEG or PNG bytes.

    `box` is in PDF points, origin top-left, the same space as every crop
    rectangle in the contract. It is clipped to the page rather than rejected if
    it overhangs, because a segment's rectangle can sit a fraction outside the
    page box and a hard failure there would be a broken citation.
    """
    if not MIN_DPI <= dpi <= MAX_DPI:
        raise RenderError(f"dpi must be between {MIN_DPI} and {MAX_DPI}")
    if image_format not in ("jpeg", "png"):
        raise RenderError("format must be jpeg or png")

    with pymupdf.open(path) as doc:
        if page_number < 1 or page_number > doc.page_count:
            raise RenderError(f"page {page_number} is outside this document")
        page = doc[page_number - 1]
        clip = page.rect
        clipped = False
        if box is not None:
            if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1]:
                raise RenderError("box must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0")
            requested = pymupdf.Rect(*box)
            clip = requested & page.rect
            if clip.is_empty:
                raise RenderError("box does not overlap the page")
            clipped = (
                abs(clip.x0 - requested.x0) > 0.5
                or abs(clip.y0 - requested.y0) > 0.5
                or abs(clip.x1 - requested.x1) > 0.5
                or abs(clip.y1 - requested.y1) > 0.5
            )

        zoom = dpi / 72
        pixels = (clip.width * zoom) * (clip.height * zoom)
        if pixels > MAX_PIXELS:
            raise RenderError("the requested region is too large at this dpi")

        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
        data = pixmap.tobytes("png") if image_format == "png" else pixmap.tobytes("jpeg", jpg_quality=85)
        return RenderedImage(
            data=data,
            clip=(
                round(float(clip.x0), 2),
                round(float(clip.y0), 2),
                round(float(clip.x1), 2),
                round(float(clip.y1), 2),
            ),
            clipped=clipped,
        )


def page_geometry(path: Path, page_number: int) -> tuple[float, float]:
    """Width and height of a page in PDF points, from the file itself.

    Used to fill in geometry the extractor did not report, so a client always has
    a frame of reference for a crop rectangle.
    """
    with pymupdf.open(path) as doc:
        if page_number < 1 or page_number > doc.page_count:
            raise RenderError(f"page {page_number} is outside this document")
        rect = doc[page_number - 1].rect
        return float(rect.width), float(rect.height)
