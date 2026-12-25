"""A chapter a student can read is a chapter the app can quiz on.

The PDF route has always served from the store. The JSON route was keyed to the
booklet job, so on every chapter the fill wrote - which is most of them - it
answered 404 while the PDF beside it opened perfectly well. The app reads this
route for `question_count`, so the quiz gate hid the quiz on readable chapters.

The fallback is the one `stored()` already uses: the exact thing if it is usable,
otherwise the real chapter for `(blob, chapter, tier)`, and the payload carries
the same fields either way.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from app.modules.library import booklet_service
from app.modules.library.models import BookletChapter
from final_engine import booklet_store
from tests.test_booklet_store import BRIEF, _chapter


def _owner(client, db):
    from tests.conftest import signup

    res = signup(client, email="chapter-fallback@example.com")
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
    assert profile_id is not None
    return headers, profile_id


def _book(db, profile_id) -> tuple[uuid.UUID, uuid.UUID]:
    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('c', 64), 2048, 'application/pdf', 'fallback.pdf') RETURNING id"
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


def _stored(db, blob_id):
    row = booklet_store.entry(
        _chapter(),
        blob_id=blob_id,
        chapter_n=1,
        quality_tier="standard",
        prompt_version="fallbackv",
        brief=BRIEF,
        render={"ok": True, "problems": []},
    )
    row.pop("key", None)
    db.add(BookletChapter(**row))
    db.commit()


def _failed_job(db, document_id, profile_id):
    db.execute(
        text(
            "INSERT INTO booklet_jobs "
            "(document_id, student_profile_id, chapter_n, status, error, progress_pct) "
            "VALUES (:d, :p, 1, 'failed', 'boom', 0)"
        ),
        {"d": document_id, "p": profile_id},
    )
    db.commit()


def test_a_failed_job_does_not_hide_a_chapter_the_student_can_read(client, db):
    headers, profile_id = _owner(client, db)
    document_id, blob_id = _book(db, profile_id)
    _stored(db, blob_id)
    _failed_job(db, document_id, profile_id)

    res = client.get(
        f"/v1/library/documents/{document_id}/booklet/chapter?chapter=1", headers=headers
    )

    assert res.status_code == 200, res.text
    body = res.json()
    # the number the quiz gate reads, from the chapter that was actually written
    assert body["question_count"] == len(_chapter()["questions"])
    assert body["questions"], "the questions the count describes travel with it"
    assert body["chapter"] == 1
    assert body["sections"]


def test_the_payload_is_the_same_shape_when_it_comes_from_the_store(client, db):
    headers, profile_id = _owner(client, db)
    document_id, blob_id = _book(db, profile_id)
    _stored(db, blob_id)

    payload = booklet_service.chapter_for(db, document_id, 1)

    assert payload is not None
    assert set(payload) >= {"document_id", "chapter", "question_count", "questions", "sections"}


def test_no_job_and_no_row_is_still_a_sentence_not_a_crash(client, db):
    headers, profile_id = _owner(client, db)
    document_id, _ = _book(db, profile_id)

    res = client.get(
        f"/v1/library/documents/{document_id}/booklet/chapter?chapter=1", headers=headers
    )

    assert res.status_code == 404
    assert "no booklet has been asked for" in res.text
