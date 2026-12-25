"""The Flutter web build is served by the API at /app, and /v1 is untouched.

Flutter's router owns the paths under /app: `/app/library` is a screen, not a
file. A plain static mount answers 404 for it, which is the difference between an
app that opens and a blank page. The fallback hands back index.html for anything
that is not a file, and the mount sits under a prefix so no API route is shadowed.
"""

from __future__ import annotations

import os


def test_the_app_opens_and_its_routes_fall_back_to_index(client):
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "web")
    index = open(os.path.join(root, "index.html"), encoding="utf-8").read()

    opened = client.get("/app/")
    routed = client.get("/app/library")

    assert opened.status_code == 200, opened.text
    assert routed.status_code == 200, routed.text
    assert opened.text == index
    assert routed.text == index


def test_the_api_still_answers_under_its_own_prefix(client):
    assert client.get("/version").status_code == 200
    assert client.get("/health").status_code == 200
    # a student route still refuses an anonymous caller rather than being shadowed
    assert client.get("/v1/me/stats").status_code in (401, 403)
