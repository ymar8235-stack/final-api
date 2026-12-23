"""Deployment entrypoint: the API, plus the demo page outside production only.

The demo page has no auth of its own and creates real accounts through
`/v1/auth/signup`, so it is not a production surface: mounted only when
`FINAL_ENV` is not `production`, with no flag that can turn it on there. On the
same origin the page's relative `/v1/...` calls need no CORS allowance, which is
why it lives here rather than behind a separate host.
"""

from pathlib import Path

from fastapi.responses import FileResponse

from app.core.config import get_settings
from app.main import create_app

ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = ROOT / "demo"
SAMPLE_PDF = ROOT / "tests" / "fixtures" / "arabic_notes.pdf"

app = create_app()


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


if get_settings().env != "production":

    @app.get("/demo", include_in_schema=False)
    def demo_page() -> FileResponse:
        page = DEMO_DIR / "index.html"
        if not page.exists():
            raise FileNotFoundError("demo page missing from image")
        return FileResponse(page, media_type="text/html; charset=utf-8")

    @app.get("/demo/sample.pdf", include_in_schema=False)
    def demo_sample() -> FileResponse:
        if not SAMPLE_PDF.exists():
            raise FileNotFoundError("sample pdf missing from image")
        return FileResponse(SAMPLE_PDF, media_type="application/pdf", filename="sample.pdf")
