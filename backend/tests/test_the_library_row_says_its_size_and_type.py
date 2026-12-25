"""The row under the file name: a size and a type the server actually knows.

A student's file name is never stored - the blob is content-addressed - so the app
cannot read an extension off it. The size is the blob's `byte_size` and the type is
derived from the stored mime type, which means the badge is a fact rather than a
guess the client makes from a name it does not have.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text


def test_the_document_row_carries_size_and_type(client, db):
    from tests.conftest import signup

    res = signup(client, email="row-size@example.com")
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
    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('9', 64), 1234567, 'application/pdf', 'row.pdf') RETURNING id"
        )
    ).scalar()
    db.execute(
        text(
            "INSERT INTO documents (student_profile_id, blob_id, title) "
            "VALUES (:p, :b, 'كتاب')"
        ),
        {"p": profile_id, "b": blob_id},
    )
    db.commit()

    rows = client.get("/v1/library/documents", headers=headers).json()

    assert len(rows) == 1
    assert rows[0]["size_bytes"] == 1234567
    assert rows[0]["file_type"] == "PDF"


def test_a_presentation_and_a_word_file_get_their_own_badges(client, db):
    from app.modules.library.router import _file_type

    assert _file_type("application/vnd.openxmlformats-officedocument.presentationml.presentation") == "PPT"
    assert _file_type("application/msword") == "DOC"
    assert _file_type("application/vnd.openxmlformats-officedocument.wordprocessingml.document") == "DOC"
    assert _file_type("application/pdf") == "PDF"
    assert _file_type(None) is None
    assert _file_type("application/octet-stream") == "FILE"
