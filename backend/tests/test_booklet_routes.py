"""Route-level wiring, because the service being right is not enough.

The status route shipped without the `chapter` parameter: the handler called
`booklet_service.get(db, document_id)` while its two siblings passed the chapter.
Every service test passed and the deployed endpoint answered 404 for a job that
existed. These tests call the handlers and assert what they passed down.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.modules.library import booklet_service, router


class Job:
    id = uuid.uuid4()
    document_id = uuid.uuid4()
    chapter_n = 1
    status = "done"
    stage = "done"
    progress_pct = 100
    pages = 3
    pdf_byte_size = 100
    pdf_storage_key = "key"
    error = None
    attempts = 0
    max_attempts = 2
    claimed_at = None
    created_at = datetime.now(timezone.utc)
    updated_at = datetime.now(timezone.utc)
    result = {
        "chapter": {
            "n": 1, "title_ar": "فصل", "page_start": 1, "page_end": 2, "intro": "مقدمة",
            "sections": [{"title": "قسم", "page": 1, "explanation": ["شرح"]}],
            "points": [], "definitions": [], "questions": [], "model": "m",
        }
    }


@pytest.fixture
def captured(monkeypatch):
    seen: dict = {}

    def fake_get(db, document_id, chapter=None):
        seen["document_id"] = document_id
        seen["chapter"] = chapter
        return Job()

    monkeypatch.setattr(booklet_service, "get", fake_get)
    monkeypatch.setattr(router.door, "get_document", lambda db, document_id: None)
    return seen


def test_the_status_route_passes_the_chapter(captured):
    document_id = uuid.uuid4()
    router.get_booklet(document_id, 3, db=None)
    assert captured["chapter"] == 3


def test_the_status_route_asks_for_the_whole_book_when_no_chapter_is_given(captured):
    router.get_booklet(uuid.uuid4(), None, db=None)
    assert captured["chapter"] is None


def test_the_chapter_route_passes_the_chapter(captured):
    router.get_booklet_chapter(uuid.uuid4(), 3, db=None)
    assert captured["chapter"] == 3


def test_the_pdf_route_passes_the_chapter(captured, monkeypatch):
    monkeypatch.setattr(booklet_service, "download_path", lambda job: "/x.pdf")
    from app.modules.library import storage

    monkeypatch.setattr(storage, "materialize", lambda key: __import__("pathlib").Path("/tmp/x.pdf"))
    with pytest.raises(Exception):
        # a missing file is fine here: the assertion is about what was asked for
        router.download_booklet(uuid.uuid4(), 3, db=None)
    assert captured["chapter"] == 3


def test_every_booklet_handler_takes_a_chapter_parameter():
    import inspect

    for handler in (router.get_booklet, router.get_booklet_chapter, router.download_booklet):
        assert "chapter" in inspect.signature(handler).parameters, handler.__name__


def test_the_library_row_says_what_is_ready():
    """One field pair on the document, not one request per book on the shelf."""
    from app.modules.library import schemas

    row = schemas.DocumentOut(
        id=uuid.uuid4(), blob_id=uuid.uuid4(), subject_id=None, title="كتاب",
        author=None, kind="textbook", language="ar", status="ready",
        chapters_ready=3, has_booklet=True, created_at=datetime.now(timezone.utc),
    )
    assert row.chapters_ready == 3
    assert row.has_booklet is True


def test_a_whole_book_with_no_chapters_reads_zero_and_true():
    """The transient state while a book job runs: the PDF exists, no chapter yet.

    A row is (document, chapter, status, code, pages, updated_at, planned,
    budget, chapters written into result) because the statement behind it serves
    a whole shelf in one query.
    """
    from app.modules.library import booklet_service

    document_id = uuid.uuid4()

    class FakeResult:
        def all(self):
            return [(document_id, None, "done", None, 40, None, None, None, 0)]

    class FakeDB:
        def execute(self, query):
            return FakeResult()

    assert booklet_service.ready_for(FakeDB(), document_id) == (0, True)


def test_chapters_are_counted_and_the_book_flag_is_separate():
    from app.modules.library import booklet_service

    document_id = uuid.uuid4()

    class FakeResult:
        def all(self):
            return [
                (document_id, 1, "done", None, 2, None, None, None, 0),
                (document_id, 2, "done", None, 2, None, None, None, 0),
                (document_id, None, "done", None, 40, None, None, None, 0),
            ]

    class FakeDB:
        def execute(self, query):
            return FakeResult()

    assert booklet_service.ready_for(FakeDB(), document_id) == (2, True)


def test_a_shelf_of_books_gets_its_own_numbers_back():
    """Two documents in one query: neither inherits the other's chapters."""
    from app.modules.library import booklet_service

    first, second = uuid.uuid4(), uuid.uuid4()

    class FakeResult:
        def all(self):
            return [
                (first, 1, "done", None, 2, None, None, None, 0),
                (first, 2, "done", None, 2, None, None, None, 0),
                (second, None, "done", None, 30, None, None, None, 0),
            ]

    class FakeDB:
        def execute(self, query):
            return FakeResult()

    got = booklet_service.ready_for_many(FakeDB(), [first, second])
    assert got[first] == (2, False)
    assert got[second] == (0, True)


def test_a_chapter_that_failed_says_why():
    """The code travels with the chapter, so the app can decide what to offer."""
    from app.modules.library import booklet_service

    document_id = uuid.uuid4()

    class FakeResult:
        def all(self):
            return [
                (document_id, 1, "done", None, 2, None, None, None, 0),
                (document_id, 2, "failed", "quota", None, None, None, None, 0),
                # the plan and the budget live on the whole-book row, once
                (document_id, None, "running", None, None, None, 9, 4, 0),
            ]

    class FakeDB:
        def execute(self, query):
            return FakeResult()

    progress = booklet_service.shelf_progress(FakeDB(), [document_id])[document_id]
    assert progress.chapters_ready == 1
    assert [c["status"] for c in progress.chapters] == ["done", "failed"]
    assert progress.chapters[1]["code"] == "quota"
    assert progress.chapters_planned == 9
    assert progress.page_budget == 4
    # Only a spent quota is safe for the phone to retry on its own.
    assert progress.chapters[1]["retryable"] is True
    assert progress.chapters[0]["retryable"] is False


def test_only_a_spent_quota_is_marked_safe_to_retry():
    """The four codes are four different next actions, and only one is a retry.

    `no_text` needs a better upload, `blocked` is usually our bug, `model` needs a
    different strategy. Marking any of those retryable would have the app spend a
    student's quota on an outcome that cannot change.
    """
    from app.modules.library import booklet_service

    document_id = uuid.uuid4()
    codes = ["no_text", "blocked", "model", "quota"]

    class FakeResult:
        def all(self):
            return [
                (document_id, n + 1, "failed", code, None, None, None, None, 0)
                for n, code in enumerate(codes)
            ]

    class FakeDB:
        def execute(self, query):
            return FakeResult()

    progress = booklet_service.shelf_progress(FakeDB(), [document_id])[document_id]
    retryable = {c["code"]: c["retryable"] for c in progress.chapters}
    assert retryable == {"no_text": False, "blocked": False, "model": False, "quota": True}


def test_a_job_orphaned_by_a_restart_becomes_retryable():
    """A dead worker leaves `running` with no thread, and the row is unique.

    Without a reaper the student can never retry: every request finds that row
    and is told it is running. This asserts the reaper targets exactly those
    rows and puts them back in the queue.
    """
    from app.jobs import booklet_worker

    sql = booklet_worker._stale_sql()
    assert "status = 'running'" in sql
    assert "claimed_at" in sql and "make_interval" in sql
    assert "'queued'" in sql and "'failed'" in sql
    assert "max_attempts" in sql


def test_the_reaper_returns_how_many_it_freed_and_commits():
    from app.jobs import booklet_worker

    class Result:
        def all(self):
            return [(uuid.uuid4(),), (uuid.uuid4(),)]

    class FakeSession:
        def __init__(self):
            self.params = None
            self.committed = False

        def execute(self, query, params):
            self.params = params
            return Result()

        def commit(self):
            self.committed = True

        def close(self):
            pass

    session = FakeSession()
    freed = booklet_worker.reap_stale(session, grace_seconds=300)
    assert freed == 2
    assert session.committed is True
    assert session.params["secs"] == 300
    assert session.params["msg"]


class FakeSession:
    def __init__(self, scalar_values=()):
        self._values = list(scalar_values)
        self.added = []
        self.commits = 0

    def scalar(self, query):
        return self._values.pop(0) if self._values else None

    def add(self, row):
        self.added.append(row)

    def commit(self):
        self.commits += 1

    def refresh(self, row):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def test_a_failed_job_can_be_requeued_without_the_student_role(monkeypatch):
    """The student role has SELECT and INSERT only, by design.

    `0010` refuses UPDATE to `authenticated` so a client cannot claim its booklet
    is finished. The requeue therefore happens on the privileged session, and
    this asserts the service takes that path instead of writing the row itself.
    """
    from final_engine import llm
    from app.modules.library import booklet_service

    monkeypatch.setattr(llm, "configured", lambda: True)
    called = {}
    monkeypatch.setattr(booklet_service, "_requeue_privileged",
                        lambda job_id: called.setdefault("id", job_id))

    class Blob:
        extraction_state = "extracted"

    document = type("Doc", (), {})()
    document.id = uuid.uuid4()
    document.student_profile_id = uuid.uuid4()
    document.blob_id = uuid.uuid4()

    failed = Job()
    failed.status = "failed"
    failed.error = "old"

    session = FakeSession(scalar_values=[Blob(), failed])
    job, fresh = booklet_service.request(session, document, chapter=1)

    assert fresh is True
    assert called["id"] == failed.id
    assert job is failed


def test_the_job_payload_shows_how_hard_it_tried():
    """A stuck job should be diagnosable from the API, not from a database shell."""
    job = Job()
    job.attempts = 2
    job.max_attempts = 2
    job.claimed_at = datetime.now(timezone.utc)
    out = router._booklet_out(job)
    assert out.attempts == 2
    assert out.max_attempts == 2
    assert out.claimed_at is not None


def test_the_chapter_route_has_a_response_model_the_app_can_build_against():
    """An empty 200 schema means the app was verified against a stub, not the server."""
    from app.modules.library import router, schemas

    route = next(r for r in router.router.routes if getattr(r, "path", "").endswith("/booklet/chapter"))
    assert route.response_model is schemas.BookletChapterOut


def test_the_payload_validates_against_the_declared_model():
    from app.modules.library import booklet_service, schemas

    job = Job()
    job.chapter_n = 1
    payload = booklet_service.chapter_payload(job, uuid.uuid4())
    out = schemas.BookletChapterOut.model_validate(payload)

    assert out.document_id == payload["document_id"]
    assert out.sections[0].page == 1
    assert isinstance(out.sections[0].page, int)
    assert out.source.document_id == payload["document_id"]
