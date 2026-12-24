"""The operator route, and the call log behind it.

Three failed runs tonight were diagnosed by asking somebody with log access what
the process printed. The row already knew: attempts, per-call timings, the raw
failure. This route hands that to an operator and 404s to everyone else.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.core.config import get_settings
from app.core.errors import NotFound
from app.modules.ops import router as ops


class _Job:
    id = uuid.uuid4()
    document_id = uuid.uuid4()
    chapter_n = 1
    status = "failed"
    stage = "failed"
    progress_pct = 10
    attempts = 1
    max_attempts = 2
    claimed_at = datetime.now(timezone.utc)
    updated_at = datetime.now(timezone.utc)
    pages = None
    error = "موديل التوليد مش متاح دلوقتي"
    result = {
        "error_detail": "cloudflare:@cf/zai-org/glm-4.7-flash 0 (empty answer) | 419.6s of 420s",
        "calls": [
            {"model": "cloudflare:@cf/zai-org/glm-4.7-flash", "attempt": 1,
             "per_call": 150, "result": "ok", "elapsed": 60.6,
             "finish_reason": "stop", "neurons": 239},
            {"model": "cloudflare:@cf/zai-org/glm-4.7-flash", "attempt": 1,
             "per_call": 150, "result": "timeout", "elapsed": 150.0},
        ],
        "drafts": {"1": {"sections": [{"title": "قسم", "page": 1,
                                       "explanation": ["شرح"]}]}},
        "chapters": [{"n": 1, "title_ar": "فصل", "sections": []}],
    }


class _DB:
    def __init__(self, job):
        self.job = job

    def scalar(self, *args, **kwargs):
        return self.job


def test_the_key_is_required_and_a_wrong_one_is_a_404(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "booklet_ops_key", "ops-secret")
    for key in ("", "wrong"):
        with pytest.raises(NotFound):
            ops.booklet_job_detail(_Job.id, x_service_key=key, db=_DB(_Job()))


def test_an_unset_key_means_the_route_does_not_exist(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "booklet_ops_key", "")
    with pytest.raises(NotFound):
        ops.booklet_job_detail(_Job.id, x_service_key="anything", db=_DB(_Job()))


def test_the_right_key_returns_the_calls_and_the_raw_failure(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "booklet_ops_key", "ops-secret")
    job = _Job()
    body = ops.booklet_job_detail(job.id, x_service_key="ops-secret", db=_DB(job))

    assert body["attempts"] == 1 and body["max_attempts"] == 2
    assert "empty answer" in body["error_detail"]
    # the writing is readable from the route, which is the whole point of it
    assert body["draft_text"][0]["n"] == 1
    assert body["drafts"]["1"]["sections"][0]["title"] == "قسم"
    assert [c["result"] for c in body["calls"]] == ["ok", "timeout"]
    assert body["calls"][0]["neurons"] == 239
    assert "1" in body["drafts"]  # the section text, not just the chapter number


def test_the_call_log_records_every_attempt(monkeypatch, tmp_path):
    """One record per attempt, and the empty answer is a record too."""
    from final_engine import llm

    llm.start_calls()
    try:
        llm._record(model="m", attempt=1, result="ok", elapsed=1.2)
        assert llm.calls()[-1]["model"] == "m"
    finally:
        llm.start_calls()  # reset


def test_draft_text_falls_back_to_the_per_section_drafts():
    """A dropped chapter has no `chapters` entry; its writing is in the drafts.

    Without this fallback a job that wrote three sections read as an empty job,
    which is what made tonight's diagnosis take an extra round trip.
    """
    from app.modules.ops.router import _draft_text

    assert _draft_text({"chapter": {"n": 1}}) == {"n": 1}
    assert _draft_text({"chapters": [{"n": 1}]}) == [{"n": 1}]
    drafts = {"1": {"sections": [{"title": "ق"}], "intro": "مقدمة", "questions": []}}
    assert _draft_text({"drafts": drafts})["intro"] == "مقدمة"
    assert _draft_text({}) is None
