"""The library shelf costs a fixed number of queries, not a query per book.

Opening the library is the first screen after sign-in and every statement in it
is paid on a phone. The shape of the row is not what this file tests; the cost of
asking for it is, and the numbers on the row still have to be the right ones.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import event, text

from app.core.db import get_engine
from tests.conftest import signup

FIXTURE = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"


def _student_with_profile(client, email="shelf@example.com"):
    res = signup(client, email=email)
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    res = client.put(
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
    assert res.status_code in (200, 201), res.text
    return headers


def _upload(client, headers, title):
    # Distinct bytes per upload: identical bytes are deduplicated by design, and
    # this test is about how many books are on the shelf, not about dedupe.
    body = FIXTURE.read_bytes() + b"\n% " + title.encode("utf-8")
    res = client.post(
        "/v1/library/documents",
        files={"file": (f"{title}.pdf", body, "application/pdf")},
        data={"kind": "textbook", "title": title},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    return res.json()["document_id"]


def _count_statements(client, headers):
    """How many statements one GET of the shelf costs, and what it returned."""
    engine = get_engine()
    seen: list[str] = []

    def before(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", before)
    try:
        res = client.get("/v1/library/documents", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", before)
    assert res.status_code == 200, res.text
    return len(seen), res.json()


def test_the_shelf_does_not_cost_a_query_per_book(client):
    headers = _student_with_profile(client)
    _upload(client, headers, "كتاب واحد")

    one_book, body_one = _count_statements(client, headers)
    assert len(body_one) == 1

    for n in range(4):
        _upload(client, headers, f"كتاب {n + 2}")
    five_books, body_five = _count_statements(client, headers)

    assert len(body_five) == 5
    assert five_books == one_book, (
        f"{one_book} statements for one book and {five_books} for five: "
        "the list is still reading per book"
    )


def test_every_row_still_carries_the_booklet_state(client, db):
    headers = _student_with_profile(client, email="shelf-state@example.com")
    first = _upload(client, headers, "كتاب عليه مذكرة")
    second = _upload(client, headers, "كتاب من غير مذكرة")

    profile_id = db.execute(
        text("SELECT student_profile_id FROM documents WHERE id = :d"), {"d": first}
    ).scalar_one()
    for chapter_n in (1, 2):
        db.execute(
            text(
                "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id,"
                " status, stage, progress_pct) VALUES (:d, :n, :p, 'done', 'done', 100)"
            ),
            {"d": first, "n": chapter_n, "p": profile_id},
        )
    db.execute(
        text(
            "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id,"
            " status, stage, progress_pct) VALUES (:d, NULL, :p, 'done', 'done', 100)"
        ),
        {"d": first, "p": profile_id},
    )
    db.commit()

    rows = {row["id"]: row for row in client.get("/v1/library/documents", headers=headers).json()}
    assert rows[first]["chapters_ready"] == 2
    assert rows[first]["has_booklet"] is True
    assert rows[second]["chapters_ready"] == 0
    assert rows[second]["has_booklet"] is False


def test_a_booklet_half_written_shows_the_chapters_it_already_has(client, db):
    """A whole-book job that died at chapter three of nine is not an empty shelf.

    The chapters are checkpoints on the whole-book row until the job finishes and
    writes their own rows, so a projection that reads rows alone reports zero and
    the student sees a booklet that never started.
    """
    headers = _student_with_profile(client, email="shelf-partial@example.com")
    document_id = _upload(client, headers, "كتاب نصفه جاهز")
    profile_id = db.execute(
        text("SELECT student_profile_id FROM documents WHERE id = :d"), {"d": document_id}
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id, status,"
            " stage, progress_pct, chapters_planned, page_budget, result)"
            " VALUES (:d, NULL, :p, 'running', 'building', 40, 9, 4,"
            " CAST(:result AS jsonb))"
        ),
        {
            "d": document_id,
            "p": profile_id,
            "result": '{"chapters": [{"n": 1}, {"n": 2}, {"n": 3}]}',
        },
    )
    db.commit()

    row = client.get("/v1/library/documents", headers=headers).json()[0]
    assert row["chapters_ready"] == 3, row
    assert row["has_booklet"] is False
    assert [c["n"] for c in row["chapters"]] == [1, 2, 3]
    assert row["chapters_planned"] == 9
    assert row["page_budget"] == 4


def test_a_failed_chapter_stores_its_code_and_the_plan_stores_its_numbers(client, db):
    """The three new columns are written by the two functions that own them.

    `_fail` writes the code next to the message, and `record_plan` writes the
    planned chapter count and the page budget on the whole-book row. Both are
    checked on the row rather than on the call, because the row is what the
    library reads.
    """
    from app.jobs import booklet_worker

    headers = _student_with_profile(client, email="shelf-code@example.com")
    document_id = _upload(client, headers, "كتاب فشل فصله")
    profile_id = db.execute(
        text("SELECT student_profile_id FROM documents WHERE id = :d"), {"d": document_id}
    ).scalar_one()
    whole = db.execute(
        text(
            "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id, status,"
            " stage, progress_pct) VALUES (:d, NULL, :p, 'running', 'building', 10)"
            " RETURNING id"
        ),
        {"d": document_id, "p": profile_id},
    ).scalar_one()
    chapter = db.execute(
        text(
            "INSERT INTO booklet_jobs (document_id, chapter_n, student_profile_id, status,"
            " stage, progress_pct) VALUES (:d, 1, :p, 'running', 'building', 10)"
            " RETURNING id"
        ),
        {"d": document_id, "p": profile_id},
    ).scalar_one()
    db.commit()

    booklet_worker.record_plan(whole, chapters_planned=9, page_budget=4)
    booklet_worker._fail(chapter, "اليوم خلص", "daily neuron budget spent", code="quota")

    planned, budget = db.execute(
        text("SELECT chapters_planned, page_budget FROM booklet_jobs WHERE id = :i"),
        {"i": whole},
    ).one()
    assert (planned, budget) == (9, 4)

    code, status = db.execute(
        text("SELECT code, status FROM booklet_jobs WHERE id = :i"), {"i": chapter}
    ).one()
    assert (code, status) == ("quota", "failed")

    row = client.get("/v1/library/documents", headers=headers).json()[0]
    chapter_row = [c for c in row["chapters"] if c["n"] == 1][0]
    assert chapter_row["code"] == "quota"
    assert chapter_row["retryable"] is True
    assert row["chapters_planned"] == 9
    assert row["page_budget"] == 4
