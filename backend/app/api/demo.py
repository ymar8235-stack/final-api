"""A single served page so a person can try the product themselves.

Not a product surface: it is excluded from the OpenAPI schema, it is mounted
only outside production, and it has no auth of its own. It drives the real
endpoints from the browser, which is the point: what you click is what the API
actually does, not a mock.

The sample PDF is the same Arabic fixture the tests use, so the demo cannot
drift away from what is proven.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter(tags=["demo"], include_in_schema=False)

DEMO_DIR = Path(__file__).resolve().parent.parent.parent / "demo"
SAMPLE_PDF = Path(__file__).resolve().parent.parent.parent / "tests" / "fixtures" / "arabic_notes.pdf"


@router.get("/demo")
def demo_page() -> FileResponse:
    page = DEMO_DIR / "index.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="demo page not found")
    return FileResponse(page, media_type="text/html; charset=utf-8")


@router.get("/demo/sample.pdf")
def demo_sample() -> FileResponse:
    if not SAMPLE_PDF.exists():
        raise HTTPException(status_code=404, detail="sample not found")
    return FileResponse(SAMPLE_PDF, media_type="application/pdf", filename="sample.pdf")
