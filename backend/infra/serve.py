"""Deployment entrypoint: the API plus the demo page on one origin.

`app.main` mounts the demo only outside production. In production the page is
still the only surface a person can use without curl, so it is added here
instead of by changing application code. Same origin means the page's relative
`/v1/...` calls need no CORS allowance, and production keeps an empty
allow-list.
"""

from pathlib import Path

from fastapi.responses import FileResponse

from app.main import create_app

ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = ROOT / "demo"
SAMPLE_PDF = ROOT / "tests" / "fixtures" / "arabic_notes.pdf"

app = create_app()


@app.get("/demo", include_in_schema=False)
def demo_page() -> FileResponse:
    page = DEMO_DIR / "index.html"
    if not page.exists():
        raise FileNotFoundError("demo page missing from image")
    return FileResponse(page, media_type="text/html; charset=utf-8")


@app.get("/prove-render.png", include_in_schema=False)
def prove_render() -> FileResponse:
    """The Arabic render proof from infra/prove_render.py, for a human to look at.

    Only exists after a boot with FINAL_PROVE_RENDER=1, and only until the next
    restart. It is a diagnostic, not a product surface.
    """
    shot = Path("/tmp/prove-render.png")
    if not shot.exists():
        raise FileNotFoundError("no render proof on this instance")
    return FileResponse(shot, media_type="image/png")


@app.get("/demo/sample.pdf", include_in_schema=False)
def demo_sample() -> FileResponse:
    if not SAMPLE_PDF.exists():
        raise FileNotFoundError("sample pdf missing from image")
    return FileResponse(SAMPLE_PDF, media_type="application/pdf", filename="sample.pdf")
