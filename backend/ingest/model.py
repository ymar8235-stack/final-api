"""Shared data structures for the extraction pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# kinds the rest of the platform understands
KINDS = {
    "title", "heading", "paragraph", "list_item", "definition", "equation",
    "table", "figure", "figure_caption", "footnote", "header", "footer",
    "page_number", "unreadable",
}


@dataclass
class RawLine:
    """One visual line before it becomes a segment."""
    text: str
    bbox: tuple[float, float, float, float]
    size: float = 0.0
    bold: bool = False
    conf: float = 1.0
    words: list[tuple[str, float, tuple[float, float, float, float]]] = field(default_factory=list)
    block: str | None = None      # engine-provided block id, when the engine has one

    @property
    def height(self) -> float:
        return max(1.0, self.bbox[3] - self.bbox[1])

    @property
    def width(self) -> float:
        return max(1.0, self.bbox[2] - self.bbox[0])

    @property
    def cx(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2


@dataclass
class Seg:
    kind: str
    text: str
    bbox: tuple[float, float, float, float] | None = None
    confidence: float = 1.0
    level: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)


@dataclass
class PageOut:
    page: int
    method: str                       # text | ocr | native
    width: float
    height: float
    segs: list[Seg] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)
    page_label: str | None = None
    width_px: int | None = None
    height_px: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)
