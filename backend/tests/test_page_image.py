"""The page as pixels, because a citation is a rectangle on a page.

A scanned page has no text to draw, and for a number we will not state ourselves
the product shows the crop instead of the number. Both need a raster of the page
from the page itself.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

from tests.test_upload import _drain_worker, _student_with_profile, _upload

SAMPLE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _ready(client, headers, path=SAMPLE, name="sample_ar.pdf"):
    upload = _upload(client, headers, path=path, filename=name).json()
    assert _drain_worker() >= 1
    return upload


def test_page_geometry_is_served(client):
    """A client cannot place a crop rectangle without the page's own size."""
    headers, _ = _student_with_profile(client, email="geom@example.com")
    upload = _ready(client, headers)

    page = client.get(f"/v1/library/documents/{upload['document_id']}/pages/1", headers=headers).json()
    with pymupdf.open(SAMPLE) as doc:
        rect = doc[0].rect
    assert page["width_pt"] == float(round(rect.width, 2))
    assert page["height_pt"] == float(round(rect.height, 2))


def test_full_page_image(client):
    headers, _ = _student_with_profile(client, email="img@example.com")
    upload = _ready(client, headers)

    res = client.get(f"/v1/library/documents/{upload['document_id']}/pages/1/image", headers=headers)
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"].startswith("private")
    assert res.content[:2] == b"\xff\xd8", "not a JPEG"
    assert len(res.content) > 5_000


def test_a_crop_is_smaller_than_the_page(client):
    """The crop form is the one a citation uses, and it has to be cheaper."""
    headers, _ = _student_with_profile(client, email="crop@example.com")
    upload = _ready(client, headers)

    base = f"/v1/library/documents/{upload['document_id']}/pages/1/image"
    full = client.get(base, headers=headers)
    crop = client.get(f"{base}?box=60,80,300,140", headers=headers)
    assert crop.status_code == 200, crop.text
    assert crop.content[:2] == b"\xff\xd8"
    assert len(crop.content) < len(full.content)


def test_the_same_crop_is_cacheable(client):
    headers, _ = _student_with_profile(client, email="etag@example.com")
    upload = _ready(client, headers)
    url = f"/v1/library/documents/{upload['document_id']}/pages/1/image?box=60,80,300,140"

    first = client.get(url, headers=headers)
    second = client.get(url, headers=headers)
    assert first.headers["etag"] == second.headers["etag"]
    assert first.content == second.content


def test_bad_requests_are_rejected_with_a_reason(client):
    headers, _ = _student_with_profile(client, email="badimg@example.com")
    upload = _ready(client, headers)
    base = f"/v1/library/documents/{upload['document_id']}/pages/1/image"

    assert client.get(f"{base}?dpi=10", headers=headers).status_code == 422
    assert client.get(f"{base}?box=1,2,3", headers=headers).status_code == 422
    assert client.get(f"{base}?box=300,300,100,100", headers=headers).status_code == 422
    assert (
        client.get(
            f"/v1/library/documents/{upload['document_id']}/pages/99/image", headers=headers
        ).status_code
        == 422
    )


def test_another_student_cannot_read_the_page(client):
    owner_headers, _ = _student_with_profile(client, email="owner@example.com")
    upload = _ready(client, owner_headers)

    other_headers, _ = _student_with_profile(client, email="other@example.com")
    res = client.get(f"/v1/library/documents/{upload['document_id']}/pages/1/image", headers=other_headers)
    assert res.status_code in (403, 404), res.status_code


def test_a_clipped_crop_says_so(client):
    """A crop that had to be cut must not look like the region that was asked for.

    The whole product claim is that a citation is the exact place on the page, so
    a client has to be able to tell "this is the region" from "this is part of the
    region I asked for".
    """
    headers, _ = _student_with_profile(client, email="clip@example.com")
    upload = _ready(client, headers)
    base = f"/v1/library/documents/{upload['document_id']}/pages/1/image"

    inside = client.get(f"{base}?box=60,80,300,140", headers=headers)
    assert inside.status_code == 200
    assert inside.headers["x-crop-clipped"] == "false"
    assert inside.headers["x-crop-box"] == "60.0,80.0,300.0,140.0"

    # Reaches past the right edge of an A4 page (595pt wide).
    outside = client.get(f"{base}?box=500,80,700,140", headers=headers)
    assert outside.status_code == 200
    assert outside.headers["x-crop-clipped"] == "true"
    x0, y0, x1, y1 = (float(v) for v in outside.headers["x-crop-box"].split(","))
    assert x1 < 700, "the reported box is the clipped one, not the requested one"
    assert x0 == 500.0
