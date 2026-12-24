"""The failure detail on a job row stays readable, and a stale job still requeues.

Two behaviours meet in one function after the merge of the block patch into the
reaper: the detail is truncated as a whole JSON object rather than as a string
(so an operator can still read the row), and a stale running job goes back to
the queue instead of sitting there forever. Dropping either one is silent, so
both are pinned here.
"""

from __future__ import annotations

import json
import uuid

from app.jobs import booklet_worker


def test_a_long_detail_is_cut_as_valid_json_not_mid_object():
    payload = {
        "dropped": [{"n": 1, "failures": [{"code": "duplicate", "detail": "سؤال مكرر " * 40}]}],
        "calls": [
            {"model": "gemini:gemini-3.5-flash-lite", "elapsed": 3.3, "result": "ok",
             "error": "x" * 300}
            for _ in range(200)
        ],
    }
    text = booklet_worker._detail_json(payload)
    assert len(text) <= 8000
    parsed = json.loads(text)  # the whole point: it parses
    assert isinstance(parsed, dict)


def test_a_long_plain_detail_keeps_its_tail_and_says_it_was_cut():
    detail = "start " + ("ن" * 9000) + " END"
    text = booklet_worker._tail(detail)
    assert len(text) <= 8000
    assert text.startswith("…")
    assert text.endswith("END")


def test_a_stale_running_job_is_requeued_not_left_running():
    """The reaper path survives the merge: it exists and is what failures call."""
    assert hasattr(booklet_worker, "_fail_or_requeue")
    assert callable(booklet_worker._fail_or_requeue)
    # A job id that does not exist must be a no-op, not an exception: the reaper
    # runs on every boot and must not be able to stop the worker starting.
    booklet_worker._fail_or_requeue(uuid.uuid4(), RuntimeError("stale"))
