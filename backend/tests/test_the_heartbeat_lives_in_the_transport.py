"""The heartbeat belongs where the minutes are, not where somebody remembered.

A beat per stage is a list somebody has to extend, and the stage nobody remembered
(reading, before the work looks like work) is the one that got its job killed by a
watchdog that was right to kill it. The beat lives in the model transport now: every
call and every attempt through the provider ladder fires it, so a stage that never
thought about heartbeats inherits one anyway.

The chain is configured from the environment the way the transport tests do it, and
only the HTTP call is stubbed, so what is exercised is the real retry loop.
"""

from __future__ import annotations

from final_engine import llm


def _chain(monkeypatch):
    monkeypatch.setenv("FINAL_LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("FINAL_LLM_API_KEY", "stub-key")
    monkeypatch.setenv("FINAL_LLM_MODELS", "stub-a,stub-b")
    monkeypatch.setenv("FINAL_LLM_PROVIDER", "gemini")


def test_every_attempt_through_the_chain_touches_the_row(monkeypatch):
    _chain(monkeypatch)
    beats = {"n": 0}
    attempts = {"n": 0}

    def failing_post(url, payload, headers, timeout):
        attempts["n"] += 1
        raise llm.LLMHTTPError("503 busy", status=503)

    monkeypatch.setattr(llm, "_post", failing_post)
    llm.set_heartbeat(lambda: beats.__setitem__("n", beats["n"] + 1))
    try:
        try:
            llm.complete_json("نص", system="نظام", max_tokens=10, retries=1)
        except llm.LLMError:
            pass
    finally:
        llm.clear_heartbeat()

    # one beat per attempt, and the chain tried more than once
    assert attempts["n"] >= 2, attempts
    assert beats["n"] >= attempts["n"], (beats, attempts)


def test_a_heartbeat_that_raises_never_costs_the_call(monkeypatch):
    _chain(monkeypatch)

    def broken():
        raise RuntimeError("the row is gone")

    answer = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
    monkeypatch.setattr(llm, "_post", lambda *a, **k: (answer, {}))
    llm.set_heartbeat(broken)
    try:
        # must not raise the heartbeat's error
        assert llm.complete_json("نص", system="نظام", max_tokens=10) is not None
    finally:
        llm.clear_heartbeat()
