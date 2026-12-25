"""The entitlement is a `documents` row, and granting one is one row.

Row-level security decides what a student reads, so a brand-new account sees an
empty library and every chapter is a 404 until it uploads a book of its own.
There is no separate entitlement table. This route copies an existing document
row onto another account so an end-to-end run does not re-ingest a book that is
already in the store.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.core.config import get_settings


def _account(client, db, email):
    from tests.conftest import signup

    res = signup(client, email=email)
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=headers,
    )
    profile_id = db.execute(
        text("SELECT id FROM student_profiles WHERE user_id = :u"),
        {"u": res.json()["user"]["id"]},
    ).scalar()
    return res.json()["user"]["id"], profile_id


def _book(db, profile_id):
    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('d', 64), 2048, 'application/pdf', 'grant.pdf') RETURNING id"
        )
    ).scalar()
    document_id = db.execute(
        text(
            "INSERT INTO documents (student_profile_id, blob_id, title) "
            "VALUES (:p, :b, 'كتاب') RETURNING id"
        ),
        {"p": profile_id, "b": blob_id},
    ).scalar()
    db.commit()
    return document_id, blob_id


def test_a_granted_book_is_a_second_documents_row_on_the_same_blob(client, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "booklet_ops_key", "ops-secret")
    owner_user, owner_profile = _account(client, db, "grant-owner@example.com")
    other_user, other_profile = _account(client, db, "grant-other@example.com")
    document_id, blob_id = _book(db, owner_profile)
    key = "ops-secret"

    res = client.post(
        f"/v1/ops/books/{document_id}/grant?user_id={other_user}",
        headers={"x-service-key": key},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["created"] is True
    granted_blob = db.execute(
        text("SELECT blob_id FROM documents WHERE id = :d"), {"d": body["document_id"]}
    ).scalar()
    assert granted_blob == blob_id

    again = client.post(
        f"/v1/ops/books/{document_id}/grant?user_id={other_user}",
        headers={"x-service-key": key},
    )
    assert again.status_code == 200
    assert again.json()["created"] is False
    assert again.json()["document_id"] == body["document_id"]


def test_without_the_key_the_route_refuses_with_401(client, db, monkeypatch):
    """401, and it now arrives before the query string is looked at.

    This route used to answer 404 for a caller with no key, on the theory that a
    404 does not advertise the route. What it advertised instead was the request
    itself: with the gate inside the handler, a missing `user_id` came back as a
    422 naming the field - validation answering ahead of the credential check, on
    the route that grants a book. The gate is now a router-level dependency, so
    the key is compared before any parameter is validated, and a caller with no
    key gets the same answer on every ops route.
    """
    monkeypatch.setattr(get_settings(), "booklet_ops_key", "ops-secret")
    _, owner_profile = _account(client, db, "grant-nokey@example.com")
    document_id, _ = _book(db, owner_profile)

    res = client.post(f"/v1/ops/books/{document_id}/grant?user_id={uuid.uuid4()}")

    assert res.status_code == 401
    # and the field is not named for a caller who never presented a key
    assert "user_id" not in res.text
