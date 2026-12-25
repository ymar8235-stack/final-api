"""`/version` says which signing key this process is using, without saying the key.

A token that works and then stops working, with no deploy and no expiry, is a
question about the key: is every instance signing with the same one? The answer
has to be readable from outside without anyone reading a secret, so `/version`
carries the first eight hex characters of sha256 over it. One value means one
key; two values mean a session minted on one instance is refused by the other,
which from the outside looks exactly like an expired token.
"""

from __future__ import annotations

import hashlib

from app.core.config import get_settings


def test_version_reports_a_key_fingerprint_and_not_the_key(client):
    res = client.get("/version")

    assert res.status_code == 200
    body = res.json()
    fingerprint = body["jwt_key"]
    assert len(fingerprint) == 8
    assert fingerprint == hashlib.sha256(get_settings().jwt_secret.encode()).hexdigest()[:8]
    assert get_settings().jwt_secret not in res.text
