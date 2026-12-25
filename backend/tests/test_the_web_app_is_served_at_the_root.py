"""The Flutter bundle is served at the root, after every API route.

Its `index.html` carries `<base href="/">`, so it loads `/main.dart.js`,
`/assets/...` and `/canvaskit/...` from the root. Mounted under a prefix, every one
of those 404s and the app is a white page.

Two rules that matter more than the mount itself:
- **the API wins**: the mount is added last, so `/v1`, `/health` and `/version`
  keep their handlers;
- **a missing bundle file is a loud 404**, not `index.html` the browser then tries
  to parse as JavaScript.
"""

from __future__ import annotations

import os


def _root() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "web")


def test_the_app_opens_and_its_routes_fall_back_to_index(client):
    index = open(os.path.join(_root(), "index.html"), encoding="utf-8").read()

    opened = client.get("/")
    routed = client.get("/library")

    assert opened.status_code == 200, opened.text
    assert routed.status_code == 200, routed.text
    assert opened.text == index
    assert routed.text == index


def test_the_entry_point_is_javascript_and_a_missing_file_is_a_404(client):
    entry = client.get("/main.dart.js")
    assert entry.status_code == 200
    assert "javascript" in entry.headers["content-type"]

    # a file that is not there must not come back as index.html: the browser would
    # try to parse the app's markup as JavaScript and fail with no useful error
    for path in ("/assets/nope.json", "/canvaskit/nope.js"):
        res = client.get(path)
        assert res.status_code == 404, f"{path} -> {res.status_code}"


def test_the_api_is_not_shadowed_by_the_bundle(client):
    assert client.get("/version").status_code == 200
    assert client.get("/health").status_code == 200
    assert client.get("/v1/me/stats").status_code in (401, 403)
