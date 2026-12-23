"""Proves row level security actually filters.

These tests exist because an RLS policy that is not bound to a session is
decorative: it compiles, it looks like protection, and it filters nothing. Each
test here fails if the session binding is removed.

The privileged session is exercised first, on purpose, so the hazard is
demonstrated rather than described.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.access import door
from app.core.db import student_session
from app.core.errors import NotFound
from tests.conftest import signup


def _two_students(client, db):
    """Two students, each with a profile and a subject."""
    out = {}
    for label, email in (("a", "student-a@example.com"), ("b", "student-b@example.com")):
        res = signup(client, email=email)
        assert res.status_code == 201, res.text
        user_id = res.json()["user"]["id"]
        token = res.json()["tokens"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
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
        subject = client.post(
            "/v1/me/subjects",
            json={"title_ar": f"مادة {label}", "credit_hours": 3},
            headers=headers,
        ).json()
        out[label] = {"user_id": user_id, "headers": headers, "subject": subject}
    return out


def _claims(user_id: str) -> dict:
    return {"sub": str(user_id), "role": "authenticated", "aud": "authenticated"}


def test_privileged_session_sees_everything(client, db):
    """The hazard, demonstrated: on the privileged session RLS does not apply.

    This is why student routes must never use get_db. It is a test of the
    danger, not of a feature.
    """
    _two_students(client, db)
    total = db.execute(text("SELECT count(*) FROM subjects")).scalar()
    assert total == 2


def test_student_session_filters_an_unscoped_query(client, db):
    """The same query, on a student-bound session, returns only that student's rows."""
    students = _two_students(client, db)

    with student_session(_claims(students["a"]["user_id"])) as s:
        rows = s.execute(text("SELECT title_ar FROM subjects")).scalars().all()
    assert rows == ["مادة a"]


def test_student_cannot_see_another_students_profile(client, db):
    students = _two_students(client, db)
    with student_session(_claims(students["a"]["user_id"])) as s:
        count = s.execute(text("SELECT count(*) FROM student_profiles")).scalar()
    assert count == 1


def test_student_cannot_read_another_students_document(client, db):
    """The URL-number attack: change the id, read someone else's textbook."""
    students = _two_students(client, db)
    b_profile = db.execute(
        text("SELECT id FROM student_profiles WHERE user_id = :u"),
        {"u": students["b"]["user_id"]},
    ).scalar()

    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('d', 64), 2048, 'application/pdf', 'b-secret.pdf') RETURNING id"
        )
    ).scalar()
    doc_id = db.execute(
        text(
            "INSERT INTO documents (student_profile_id, blob_id, title) "
            "VALUES (:p, :b, 'كتاب ب الخاص') RETURNING id"
        ),
        {"p": b_profile, "b": blob_id},
    ).scalar()
    db.commit()

    # B can reach it.
    with student_session(_claims(students["b"]["user_id"])) as s:
        assert s.execute(text("SELECT count(*) FROM documents WHERE id = :d"), {"d": doc_id}).scalar() == 1

    # A cannot, even asking by exact id with no other filter.
    with student_session(_claims(students["a"]["user_id"])) as s:
        assert s.execute(text("SELECT count(*) FROM documents WHERE id = :d"), {"d": doc_id}).scalar() == 0
        # Nor can A reach the file itself through the blob.
        assert (
            s.execute(text("SELECT count(*) FROM document_blobs WHERE id = :b"), {"b": blob_id}).scalar() == 0
        )


def test_door_reports_not_found_not_forbidden(client, db):
    """A row the caller may not see must look absent, not forbidden.

    Forbidden confirms the row exists, which is itself a leak.
    """
    students = _two_students(client, db)
    b_subject_id = uuid.UUID(students["b"]["subject"]["id"])

    with student_session(_claims(students["a"]["user_id"])) as s:
        with pytest.raises(NotFound):
            door.get_subject(s, b_subject_id)


def test_door_sees_own_rows(client, db):
    students = _two_students(client, db)
    own_id = uuid.UUID(students["a"]["subject"]["id"])
    with student_session(_claims(students["a"]["user_id"])) as s:
        assert door.get_subject(s, own_id).title_ar == "مادة a"
        assert [x.title_ar for x in door.list_subjects(s)] == ["مادة a"]


def test_refresh_tokens_are_denied_to_students(client, db):
    """Denied twice over: no grant, and RLS on with no policy.

    The grant is the first wall, so this raises rather than returning zero rows.
    Either outcome is a denial; the test asserts the stronger one, because a
    student holding a refresh token for another account could impersonate them.
    """
    from sqlalchemy.exc import ProgrammingError

    students = _two_students(client, db)
    with student_session(_claims(students["a"]["user_id"])) as s:
        with pytest.raises(ProgrammingError):
            s.execute(text("SELECT count(*) FROM refresh_tokens"))


def test_a_student_cannot_write_into_the_shared_content_tables(client, db):
    """Segments are shared across students, so students may read but never write."""
    students = _two_students(client, db)
    from sqlalchemy.exc import ProgrammingError

    with student_session(_claims(students["a"]["user_id"])) as s:
        with pytest.raises(ProgrammingError):
            s.execute(
                text(
                    "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
                    "VALUES (repeat('e', 64), 10, 'application/pdf', 'x')"
                )
            )


def test_student_cannot_insert_a_profile_for_someone_else(client, db):
    """WITH CHECK stops a student writing a row owned by another user."""
    students = _two_students(client, db)
    from sqlalchemy.exc import ProgrammingError

    with student_session(_claims(students["a"]["user_id"])) as s:
        with pytest.raises(ProgrammingError):
            s.execute(
                text(
                    "INSERT INTO student_profiles (user_id, current_level, current_term_index) "
                    "VALUES (:u, 1, 1)"
                ),
                {"u": students["b"]["user_id"]},
            )
