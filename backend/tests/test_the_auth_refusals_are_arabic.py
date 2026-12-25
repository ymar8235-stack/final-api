"""Every refusal a student can meet in the first minute is in their language.

Signing up with an email that exists, mistyping a password, opening the app with a
dead session: these are the strings a new student sees before anything works, and
they were the last English ones left on the surface.
"""

from __future__ import annotations


def _has_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def test_signing_up_twice_is_refused_in_arabic(client):
    body = {"email": "arabic-signup@example.com", "password": "correct-horse", "display_name": "أحمد", "locale": "ar"}
    first = client.post("/v1/auth/signup", json=body)
    second = client.post("/v1/auth/signup", json=body)

    assert first.status_code == 201, first.text
    assert second.status_code == 409, second.text
    assert _has_arabic(second.json()["error"]["message"])


def test_a_wrong_password_is_refused_in_arabic(client):
    client.post(
        "/v1/auth/signup",
        json={"email": "arabic-login@example.com", "password": "correct-horse", "display_name": "أحمد", "locale": "ar"},
    )

    res = client.post("/v1/auth/login", json={"email": "arabic-login@example.com", "password": "wrong-one"})

    assert res.status_code == 401
    assert _has_arabic(res.json()["error"]["message"])


def test_no_token_is_refused_in_arabic(client):
    res = client.get("/v1/me/stats")

    assert res.status_code == 401
    assert _has_arabic(res.json()["error"]["message"])
