"""The row a finished job leaves behind has to be true about that job.

Two ways it was not: a done job kept the previous attempt's `error_detail` (so its
ops row still named a blocking duplicate from the run before), and a detail cut at
8,000 characters is half a JSON object, which nothing can read back.
"""

from __future__ import annotations

import json
import types
import uuid

from app.jobs import booklet_worker as worker


class _Job:
    def __init__(self):
        self.result = {
            "error_detail": json.dumps({"dropped": [{"n": 1, "reason": "failed verification"}]}),
            "drafts": {"1": {"sections": []}},
        }
        self.status = "running"
        self.stage = "building"


class _Session:
    def __init__(self, job):
        self.job = job

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def scalar(self, *_args, **_kwargs):
        return self.job

    def execute(self, *_args, **_kwargs):
        return None

    def commit(self):
        return None


def test_a_done_job_does_not_keep_the_previous_attempt_s_failure(monkeypatch):
    job = _Job()
    monkeypatch.setattr(worker, "_session", lambda: _Session(job))
    monkeypatch.setattr(worker, "_pdf_pages", lambda data: 6)
    plan = types.SimpleNamespace(job_id=uuid.uuid4(), document_id=uuid.uuid4(), chapter_n=1)
    model = {
        "chapters": [{"n": 1, "model": "gemini:lite"}],
        "verification": {"ok": True, "chapters": 1},
        "totals": {},
    }

    worker._finish(plan, model, b"%PDF-1.4", "sha", "key", {"engine": "weasyprint"}, [])

    assert job.status == "done"
    assert job.result["error_detail"] is None
    assert job.result["chapter"]["n"] == 1
    # the checkpoints written while the build ran are still there
    assert job.result["drafts"] == {"1": {"sections": []}}


def test_a_long_detail_is_cut_by_content_and_stays_json():
    payload = {
        "dropped": [{"n": 1, "reason": "failed verification"}],
        "calls": [
            {"model": "cloudflare:glm-4.7-flash", "result": "error", "error": "429 " + "x" * 400}
            for _ in range(60)
        ],
    }
    text = worker._detail_json(payload, limit=8000)
    assert len(text) <= 8000
    parsed = json.loads(text)  # the point: half an object is not a detail
    assert parsed["dropped"][0]["n"] == 1
    assert len(parsed["calls"]) < 60
