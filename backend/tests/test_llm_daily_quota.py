"""A daily quota is not the weather.

One run spent 52 of its 68 calls on the same 429: Cloudflare's free 10,000 neurons
were gone for the day, and the chain asked again for every section, every question
and every repair. Four minutes of a five-minute job went on that.

The distinction these tests hold: a 429 that names the day is a fact about the
account until midnight UTC, and a 429 that names a minute is a queue you wait in.
Retiring the second one would throw away the only provider that recovers.
"""

from __future__ import annotations

import json

import pytest

from final_engine import llm


CLOUDFLARE_DAILY = (
    '429 from provider: {"errors":[{"message":"AiError: you have used up your daily '
    'free allocation of 10,000 neurons, please upgrade to Cloudflare\'s Workers Paid '
    'plan if you would like to continue usage.","code":4006}],"success":false}'
)
PER_MINUTE = '429 from provider: {"error":{"status":"RESOURCE_EXHAUSTED",' \
             '"message":"Rate limit reached. Retry in 12s."}}'


@pytest.fixture(autouse=True)
def _clean_budget():
    llm.reset_budget()
    llm.reset_retired()
    yield
    llm.reset_retired()
    llm.reset_budget()


def _configure(monkeypatch):
    monkeypatch.setenv("FINAL_LLM_MODELS", "cloudflare:glm-4.7-flash,cloudflare:qwen3.8-27b,gemini:lite")
    monkeypatch.setenv("FINAL_LLM_API_KEY", "test-key")
    monkeypatch.setenv("FINAL_LLM_ACCOUNT_CLOUDFLARE", "account")
    monkeypatch.setenv("FINAL_LLM_PROVIDER", "gemini")


def test_a_daily_quota_429_retires_the_provider_for_the_rest_of_the_day(monkeypatch):
    _configure(monkeypatch)
    seen: list[str] = []

    def post(url, payload, headers, timeout):
        seen.append(payload["model"])
        if "cloudflare" in url:
            raise llm.LLMHTTPError(CLOUDFLARE_DAILY, status=429)
        return {
            "choices": [{"message": {"content": json.dumps({"ok": 1})}, "finish_reason": "stop"}],
            "usage": {},
        }, {}

    monkeypatch.setattr(llm, "_post", post)
    assert llm.complete_json("اكتب", retries=1) == {"ok": 1}
    # one attempt on the first Cloudflare model, none on the second: the account's
    # allowance is gone, not that model's
    assert seen == ["glm-4.7-flash", "lite"]

    seen.clear()
    assert llm.complete_json("اكتب", retries=1) == {"ok": 1}
    assert seen == ["lite"]


def test_the_retirement_is_per_account_not_per_model(monkeypatch):
    _configure(monkeypatch)
    entries = {e.label: e for e in llm._entries()}
    exc = llm.LLMHTTPError(CLOUDFLARE_DAILY, status=429)
    assert llm.retire(entries["cloudflare:glm-4.7-flash"], exc) == "cloudflare"
    assert llm.is_retired(entries["cloudflare:qwen3.8-27b"])
    assert not llm.is_retired(entries["gemini:lite"])


def test_a_per_minute_429_keeps_its_place_in_the_chain(monkeypatch):
    _configure(monkeypatch)

    def post(url, payload, headers, timeout):
        raise llm.LLMHTTPError(PER_MINUTE, status=429)

    monkeypatch.setattr(llm, "_post", post)
    with pytest.raises(llm.LLMError):
        llm.complete_json("اكتب", retries=0)
    assert not any(llm.is_retired(e) for e in llm._entries())


def test_every_model_retired_reads_as_the_student_s_quota_sentence(monkeypatch):
    _configure(monkeypatch)
    for entry in llm._entries():
        llm.retire(entry, llm.LLMHTTPError(CLOUDFLARE_DAILY, status=429))
    with pytest.raises(llm.LLMBudgetExhausted) as caught:
        llm.complete_json("اكتب")
    # Which sentence the student reads depends on the clock: a bucket that comes
    # back on a later local day says «بكرة», and one that comes back today says how
    # long. The test used to pin «بكرة» and failed at two in the morning, when the
    # honest sentence was «بعد ٤٢٢ دقيقة». What must hold at any hour is that it is
    # one of the two sentences a student can read, and never a provider error.
    message = str(caught.value)
    assert "بكرة" in message or "دقيقة" in message, message
    assert "429" not in message and "AiError" not in message
    assert caught.value.reset_at is not None
