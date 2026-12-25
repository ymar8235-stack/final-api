"""The three numbers on the home screen, each with what it is made of.

There is no activity log and no task table yet, so a streak counts days on which
the student created something and the weekly figure counts those days out of
seven. Both are honest counts of real rows, and both are labelled in `basis` so
the screen does not have to guess what it is showing.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text


def _student(client, email):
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
    return headers, res.json()["user"]["id"]


def test_a_new_student_reads_zero_and_the_basis_says_why(client):
    headers, _ = _student(client, "stats-empty@example.com")

    res = client.get("/v1/me/stats", headers=headers)

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["points"] == 0
    assert body["streak_days"] == 0
    assert body["weekly_completion_pct"] == 0
    assert set(body["basis"]) == {"points", "streak_days", "weekly_completion_pct"}
    assert "documents" in body["basis"]["points"]


def test_a_document_and_a_subject_move_the_numbers(client, db):
    headers, user_id = _student(client, "stats-some@example.com")
    client.post("/v1/me/subjects", json={"title_ar": "محاسبة", "credit_hours": 3}, headers=headers)
    profile_id = db.execute(
        text("SELECT id FROM student_profiles WHERE user_id = :u"), {"u": user_id}
    ).scalar()
    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('7', 64), 2048, 'application/pdf', 'stats.pdf') RETURNING id"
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

    body = client.get("/v1/me/stats", headers=headers).json()

    # 10 for the document, 2 for the subject
    assert body["points"] == 12
    assert body["counts"] == {"documents": 1, "subjects": 1, "artifacts": 0}
    # the row was created today, so today counts
    assert body["streak_days"] >= 1
    assert body["weekly_completion_pct"] >= 14
