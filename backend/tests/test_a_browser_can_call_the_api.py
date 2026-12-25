"""A browser is a different client from a shell, and it is the one that ships.

`allow_origins` was `["*"]` only when the environment was `local` and `[]`
everywhere else, so production answered every request with no CORS header at all.
curl never noticed - curl is not a browser - and the app's web build died on its
first request. These two tests are the detector that would have caught it: the
header has to be there whatever the environment, and a preflight has to be
answered.
"""

from __future__ import annotations

ORIGIN = "http://127.0.0.1:8731"


def test_a_cross_origin_request_comes_back_with_a_header_a_browser_accepts(client):
    res = client.get("/health", headers={"Origin": ORIGIN})

    assert res.status_code == 200
    assert res.headers.get("access-control-allow-origin") in ("*", ORIGIN)


def test_a_preflight_is_answered_and_does_not_claim_credentials(client):
    res = client.options(
        "/v1/auth/login",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert res.status_code in (200, 204), res.text
    assert res.headers.get("access-control-allow-origin") in ("*", ORIGIN)
    # `*` together with credentials is invalid and the browser rejects the
    # response, so the wildcard must never be paired with it
    assert res.headers.get("access-control-allow-credentials") in (None, "false")
