"""The worker must not hold a connection while a model thinks.

A model call takes a minute. A database connection held for a minute is a
connection the pooler has already closed, and the commit after it then waits for
TCP to give up: minutes of silence with nothing printed. That is what the log
showed, and these tests hold the shape that fixes it: read, close, think, write.

The second half is the diagnostics. Two stalls tonight printed nothing, and the
missing line was the whole cost of finding them, so every failure path here is
required to say something on stdout before it touches the database.
"""

from __future__ import annotations

import uuid

import pytest

from app.jobs import booklet_worker as worker


class _Session:
    """Just enough session to be opened, used and closed, and to be counted."""

    def __init__(self, opened: dict):
        self._opened = opened

    def __enter__(self):
        self._opened["now"] += 1
        self._opened["peak"] = max(self._opened["peak"], self._opened["now"])
        return self

    def __exit__(self, *exc):
        self._opened["now"] -= 1
        return False

    def execute(self, *args, **kwargs):
        return self

    def scalar(self, *args, **kwargs):
        return None

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def opened(monkeypatch):
    state = {"now": 0, "peak": 0}
    monkeypatch.setattr(worker, "_session", lambda: _Session(state))
    return state


def _plan(chapter_n: int | None = 1) -> worker._Plan:
    return worker._Plan(
        job_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        chapter_n=chapter_n,
        title="مذكرة",
        page_count=12,
        student="أحمد",
        segments=[{"page": 1, "text": "نص", "kind": "paragraph"}],
        brief={},
        chapters_en={},
    )


def _stub_engine(monkeypatch, *, opened, answer=None, raise_exc=None):
    from final_engine import booklet_agent, booklet_render, llm

    monkeypatch.setattr(worker, "_progress", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_finish", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_keep_chapters", lambda *a, **k: None)
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "provider_label", lambda: "cloudflare:@cf/qwen/qwen3.8-27b")
    monkeypatch.setattr(llm, "budget_guard", lambda: None)
    monkeypatch.setattr(llm, "start_deadline", lambda seconds=240: None)
    monkeypatch.setattr(llm, "clear_deadline", lambda: None)
    monkeypatch.setattr(llm, "neurons_spent", lambda: 0)
    monkeypatch.setattr(booklet_render, "to_pdf_balanced",
                        lambda model, path, **kw: _write_fake_pdf(path))
    monkeypatch.setattr(worker.storage, "sha256_of", lambda data: "sha")
    monkeypatch.setattr(worker.storage, "save_bytes", lambda data, sha, ext: "key")
    monkeypatch.setattr(worker, "_pdf_pages", lambda data: 3)

    seen = {}

    def build(*args, **kwargs):
        seen["sessions_open_during_the_model"] = opened["now"]
        if raise_exc is not None:
            raise raise_exc
        return answer or {"chapters": [], "totals": {}}

    monkeypatch.setattr(booklet_agent, "build_booklet", build)
    return seen


def _write_fake_pdf(path: str) -> None:
    with open(path, "wb") as fh:
        fh.write(b"%PDF-1.4\n%fake\n")


def test_the_model_runs_with_no_database_session_open(monkeypatch, opened):
    """The whole point: the session is closed before the first model call."""
    plan = _plan()
    monkeypatch.setattr(worker, "_load", lambda job_id: plan)
    seen = _stub_engine(monkeypatch, opened=opened)

    worker._build(plan.job_id)

    assert seen["sessions_open_during_the_model"] == 0
    # the render and the store happen outside a session too
    assert opened["now"] == 0


def test_run_one_never_raises_on_a_broken_job(monkeypatch, capsys):
    """One bad book must not kill the loop, and it must leave a line behind."""
    row = type("Row", (), {"id": uuid.uuid4(), "chapter_n": 1, "attempts": 1})()
    monkeypatch.setattr(worker, "reap_stale", lambda *a, **k: 0)
    monkeypatch.setattr(worker, "claim", lambda: row)

    def explode(job_id):
        raise RuntimeError("the pooler closed the connection")

    monkeypatch.setattr(worker, "_build", explode)
    requeued = {}
    monkeypatch.setattr(worker, "_fail_or_requeue",
                        lambda job_id, exc: requeued.update(job_id=job_id, exc=exc))

    assert worker.run_one() is True
    out = capsys.readouterr().out
    assert "crashed" in out and "the pooler closed the connection" in out
    assert requeued["job_id"] == row.id


def test_a_failure_prints_the_line_before_the_write(monkeypatch, capsys):
    """The line printed immediately before `_fail` is the diagnostic that was missing."""

    class Dead:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *a, **k):
            raise RuntimeError("connection already closed")

        def commit(self):
            raise RuntimeError("connection already closed")

        def close(self):
            pass

    monkeypatch.setattr(worker, "_session", lambda: Dead())
    with pytest.raises(RuntimeError):
        worker._fail(uuid.uuid4(), worker.BOOKLET_FAILED, "detail")
    # the line reached stdout even though the write behind it died
    assert "FAILED" in capsys.readouterr().out


def test_a_progress_tick_cannot_fail_the_job(monkeypatch):
    """A spinner that stops moving is a courtesy lost, not a chapter lost."""

    class Dead:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *a, **k):
            raise RuntimeError("gone")

        def commit(self):
            raise RuntimeError("gone")

    monkeypatch.setattr(worker, "_session", lambda: Dead())
    worker._progress(uuid.uuid4(), stage="building", pct=20)  # must not raise


def test_the_failed_row_keeps_the_chapters_it_already_paid_for(monkeypatch):
    """`_fail` merges, it does not replace: a retry must not rewrite chapter one."""
    seen = {}

    class S:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, statement, params=None):
            seen["sql"] = str(statement)
            seen["params"] = params
            return self

        def commit(self):
            pass

    monkeypatch.setattr(worker, "_session", lambda: S())
    worker._fail(uuid.uuid4(), worker.BOOKLET_FAILED, "why")
    assert "||" in seen["sql"]  # jsonb merge, not assignment
    assert "chapters" not in seen["params"]["result"]


def test_a_dead_attempt_goes_back_in_the_queue_until_max_attempts(monkeypatch):
    calls = {}

    class S:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, statement, params=None):
            return self

        def first(self):
            return (1, 3)  # attempts, max_attempts

        def commit(self):
            pass

    monkeypatch.setattr(worker, "_session", lambda: S())
    monkeypatch.setattr(worker, "_requeue", lambda job_id: calls.update(requeued=job_id))
    monkeypatch.setattr(worker, "_fail", lambda *a, **k: calls.update(failed=True))

    worker._fail_or_requeue(uuid.uuid4(), RuntimeError("x"))
    assert "requeued" in calls and "failed" not in calls


def test_the_reapers_grace_is_derived_from_the_deadline(monkeypatch):
    """One constant, one derivation: the grace can never cross the deadline.

    Tonight's reaper was `deadline + 60` written in two places. The moment the
    deadline moved, one of them was wrong and a live job would have been reaped
    out from under its own worker.
    """
    from app.core.config import get_settings

    settings = get_settings()
    for deadline in (60, 240, 420, 900):
        monkeypatch.setattr(settings, "booklet_deadline_seconds", deadline)
        assert worker.deadline_seconds() == deadline
        assert worker.reap_grace_seconds() > deadline
        assert worker.reap_grace_seconds() == deadline + 60
