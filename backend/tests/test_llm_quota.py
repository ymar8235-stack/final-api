"""A free tier is a bucket, and the bucket is what runs out.

The failure these tests exist for is a real one: Cloudflare's daily allowance was
spent, both Cloudflare models stayed in the chain, and one chapter made
fifty-two calls to a door that had already said no. Every one of them was a
socket round trip inside a student's wall clock.

So the rules under test are:

  * a 429 that says the day is spent retires the *bucket* - the account or the
    project-and-model that owns the allowance - until that provider's own reset
    time, and no rung sharing it is asked again;
  * the reset times are not one moment: Cloudflare is 00:00 UTC, Gemini is
    midnight Pacific, and a provider with no daily reset gets an hour;
  * a 429 that says this minute is busy cools the bucket for the retry-after and
    does not write off the day;
  * a second key is a second allowance, so it is walked like a second provider;
  * and when everything is spent the caller gets one sentence a student can read
    and the hour it comes back, not a list of provider errors.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import pytest

from final_engine import llm


class _Server:
    """An OpenAI-shaped endpoint whose behaviour is a function of the request."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.seen: list[dict] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - http.server's name
                length = int(self.headers.get("content-length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                record = {
                    "payload": payload,
                    "auth": self.headers.get("authorization"),
                    "model": payload.get("model"),
                }
                server.seen.append(record)
                status, body, extra = server.behaviour(record)
                raw = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                for name, value in (extra or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):  # keep pytest output clean
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def answer(model: str = "x"):
    return {"thesis": model}


def ok(record):
    return 200, {"choices": [{"message": {"content": json.dumps({"thesis": "ok"})}}]}, {}


def daily_429(message: str = "Quota exceeded for quota metric 'requests per day'"):
    def behaviour(record):
        return 429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": message}}, {}
    return behaviour


def minute_429(retry_after: str = "20"):
    def behaviour(record):
        return 429, {"error": {"message": "rate limit reached: requests per minute"}}, {
            "retry-after": retry_after,
        }
    return behaviour


@pytest.fixture(autouse=True)
def clean_state():
    llm.reset_quota_state()
    llm.reset_budget()
    for name in (
        "FINAL_LLM_MODELS", "FINAL_LLM_PROVIDER", "FINAL_LLM_API_KEY", "FINAL_LLM_BASE_URL",
        "FINAL_LLM_API_KEY_GEMINI", "FINAL_LLM_API_KEYS_GEMINI", "FINAL_LLM_BASE_URL_GEMINI",
        "FINAL_LLM_API_KEY_CLOUDFLARE", "FINAL_LLM_API_KEYS_CLOUDFLARE",
        "FINAL_LLM_BASE_URL_CLOUDFLARE", "FINAL_LLM_DAILY_REQUESTS_GEMINI",
        "FINAL_LLM_DAILY_REQUESTS_CLOUDFLARE", "FINAL_LLM_STATE_PATH",
        "FINAL_LLM_DAILY_RESET_GEMINI", "FINAL_LLM_DAILY_RESET_CLOUDFLARE",
    ):
        import os
        os.environ.pop(name, None)
    yield
    llm.reset_quota_state()
    llm.reset_budget()


@pytest.fixture
def servers():
    made: list[_Server] = []

    def make(behaviour) -> _Server:
        server = _Server(behaviour)
        made.append(server)
        return server

    yield make
    for server in made:
        server.close()


def _two_providers(monkeypatch, cloudflare, gemini, *, models=None):
    monkeypatch.setenv(
        "FINAL_LLM_MODELS",
        models or "cloudflare:@cf/zai-org/glm-4.7-flash,gemini:gemini-3.5-flash-lite",
    )
    monkeypatch.setenv("FINAL_LLM_BASE_URL_CLOUDFLARE", cloudflare.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf-key")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_GEMINI", gemini.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_GEMINI", "g-key")


def test_the_bucket_is_the_account_for_cloudflare_and_the_model_for_gemini(monkeypatch):
    monkeypatch.setenv(
        "FINAL_LLM_MODELS",
        "cloudflare:@cf/zai-org/glm-4.7-flash,cloudflare:@cf/qwen/qwen3.8-27b,"
        "gemini:gemini-3.5-flash-lite,gemini:gemini-3.8-flash",
    )
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf")
    monkeypatch.setenv("FINAL_LLM_API_KEY_GEMINI", "g")
    entries = {e.label: e for e in llm._entries()}
    # one account pays for every Cloudflare model
    assert (entries["cloudflare:@cf/zai-org/glm-4.7-flash"].bucket
            == entries["cloudflare:@cf/qwen/qwen3.8-27b"].bucket)
    # Gemini counts per project per model, so one spent model is not the other
    assert (entries["gemini:gemini-3.5-flash-lite"].bucket
            != entries["gemini:gemini-3.8-flash"].bucket)


def test_a_daily_429_retires_the_bucket_and_the_next_call_does_not_ask_again(
    monkeypatch, servers
):
    cloudflare = servers(daily_429())
    gemini = servers(ok)
    _two_providers(monkeypatch, cloudflare, gemini)

    first, model = llm.complete_json_with_model("اكتب", retries=0)
    assert first["thesis"] == "ok"
    assert model == "gemini:gemini-3.5-flash-lite"
    assert len(cloudflare.seen) == 1

    # the second call must not spend another socket on the same closed door
    llm.complete_json("اكتب تاني", retries=0)
    assert len(cloudflare.seen) == 1
    assert len(gemini.seen) == 2


def test_two_models_on_one_cloudflare_account_go_quiet_together(monkeypatch, servers):
    cloudflare = servers(daily_429())
    gemini = servers(ok)
    _two_providers(
        monkeypatch, cloudflare, gemini,
        models=("cloudflare:@cf/zai-org/glm-4.7-flash,cloudflare:@cf/qwen/qwen3.8-27b,"
                "gemini:gemini-3.5-flash-lite"),
    )
    llm.complete_json("اكتب", retries=0)
    # the second Cloudflare model shares the account's bucket: one call, not two
    assert [s["model"] for s in cloudflare.seen] == ["@cf/zai-org/glm-4.7-flash"]


def test_cloudflare_comes_back_at_midnight_utc(monkeypatch, servers):
    cloudflare = servers(daily_429())
    gemini = servers(ok)
    _two_providers(monkeypatch, cloudflare, gemini)
    llm.complete_json("اكتب", retries=0)

    rows = {row["provider"]: row for row in llm.capacity()["buckets"]}
    retired = datetime.fromisoformat(rows["cloudflare"]["retired_until"])
    expected = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    assert abs((retired - expected).total_seconds()) < 5


def test_gemini_comes_back_at_midnight_pacific_not_utc(monkeypatch, servers):
    """08:00 UTC in December, 07:00 in summer: UTC midnight resumes eight hours early."""
    cloudflare = servers(ok)
    gemini = servers(daily_429())
    # Gemini first, so the bucket that runs out is the one under test
    _two_providers(
        monkeypatch, cloudflare, gemini,
        models="gemini:gemini-3.5-flash-lite,cloudflare:@cf/zai-org/glm-4.7-flash",
    )
    llm.complete_json("اكتب", retries=0)

    rows = {row["provider"]: row for row in llm.capacity()["buckets"]}
    retired = datetime.fromisoformat(rows["gemini"]["retired_until"])
    local = datetime.now(ZoneInfo("America/Los_Angeles"))
    expected = (local + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    assert abs((retired - expected).total_seconds()) < 5
    assert retired.hour in (7, 8)
    assert retired.hour != 0 or expected.hour == 0


def test_a_per_minute_429_cools_the_bucket_and_keeps_the_day(monkeypatch, servers):
    cloudflare = servers(minute_429("20"))
    gemini = servers(ok)
    _two_providers(monkeypatch, cloudflare, gemini)
    llm.complete_json("اكتب", retries=0)

    rows = {row["provider"]: row for row in llm.capacity()["buckets"]}
    until = datetime.fromisoformat(rows["cloudflare"]["retired_until"])
    wait = (until - datetime.now(timezone.utc)).total_seconds()
    # a burst, not a day: it comes back in about the retry-after
    assert 0 < wait <= 30


def test_a_header_saying_zero_requests_left_retires_before_the_429(monkeypatch, servers):
    def exhausted_but_200(record):
        return 200, {"choices": [{"message": {"content": json.dumps({"thesis": "ok"})}}]}, {
            "x-ratelimit-remaining-requests": "0",
        }

    cloudflare = servers(exhausted_but_200)
    gemini = servers(ok)
    _two_providers(monkeypatch, cloudflare, gemini)
    llm.complete_json("اكتب", retries=0)
    assert len(cloudflare.seen) == 1
    # the answer was good and still counted; the bucket is done for the day
    llm.complete_json("اكتب تاني", retries=0)
    assert len(cloudflare.seen) == 1


def test_a_second_key_is_a_second_allowance(monkeypatch, servers):
    def per_key(record):
        if record["auth"] == "Bearer first":
            return 429, {"error": {"message": "quota exceeded: requests per day"}}, {}
        return 200, {"choices": [{"message": {"content": json.dumps({"thesis": "second"})}}]}, {}

    stub = servers(per_key)
    monkeypatch.setenv("FINAL_LLM_MODELS", "gemini:gemini-3.5-flash-lite")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_GEMINI", stub.url)
    monkeypatch.setenv("FINAL_LLM_API_KEYS_GEMINI", "first, second")

    got, model = llm.complete_json_with_model("اكتب", retries=0)
    assert got["thesis"] == "second"
    # the label names which key answered without ever printing the key
    assert model == "gemini:gemini-3.5-flash-lite#2"
    assert [s["auth"] for s in stub.seen] == ["Bearer first", "Bearer second"]

    # and the first key's bucket stays shut on the next call
    llm.complete_json("اكتب تاني", retries=0)
    assert [s["auth"] for s in stub.seen] == [
        "Bearer first", "Bearer second", "Bearer second",
    ]


def test_the_measured_limit_stops_one_call_short_of_the_429(monkeypatch, servers):
    gemini = servers(ok)
    monkeypatch.setenv("FINAL_LLM_MODELS", "gemini:gemini-3.5-flash-lite")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_GEMINI", gemini.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_GEMINI", "g-key")
    monkeypatch.setenv("FINAL_LLM_DAILY_REQUESTS_GEMINI", "2")

    llm.complete_json("1", retries=0)
    llm.complete_json("2", retries=0)
    with pytest.raises(llm.LLMBudgetExhausted) as caught:
        llm.complete_json("3", retries=0)
    # the provider was never asked a third time: the console already said two
    assert len(gemini.seen) == 2
    assert caught.value.reset_at is not None


def test_everything_spent_is_one_sentence_and_a_time(monkeypatch, servers):
    cloudflare = servers(daily_429())
    gemini = servers(daily_429())
    _two_providers(monkeypatch, cloudflare, gemini)

    with pytest.raises(llm.LLMBudgetExhausted) as caught:
        llm.complete_json("اكتب", retries=0)
    message = str(caught.value)
    # the student's words, and when it comes back
    assert "دقيقة" in message or "بكرة" in message
    assert caught.value.reset_at is not None
    # one call per bucket, not one per rung and not fifty-two
    assert len(cloudflare.seen) == 1
    assert len(gemini.seen) == 1
    assert {row["provider"] for row in caught.value.buckets} == {"cloudflare", "gemini"}


def test_capacity_counts_only_buckets_whose_limit_was_recorded(monkeypatch, servers):
    cloudflare = servers(ok)
    gemini = servers(ok)
    _two_providers(monkeypatch, cloudflare, gemini)
    monkeypatch.setenv("FINAL_LLM_DAILY_REQUESTS_GEMINI", "100")

    report = llm.capacity(calls_per_booklet=25)
    assert report["buckets_without_limit"] == 1          # cloudflare, not written down
    assert report["calls_left_known"] == 100
    assert report["booklets_left_known"] == 4.0


def test_the_state_survives_a_restart_when_a_path_is_set(monkeypatch, servers, tmp_path):
    state = tmp_path / "quota.json"
    monkeypatch.setenv("FINAL_LLM_STATE_PATH", str(state))
    cloudflare = servers(daily_429())
    gemini = servers(ok)
    _two_providers(monkeypatch, cloudflare, gemini)
    llm.complete_json("اكتب", retries=0)
    assert state.exists()

    # a restart: the process forgets everything it held in memory
    monkeypatch.setattr(llm, "_BUCKETS", {})
    monkeypatch.setattr(llm, "_DEAD_KEYS", {})
    monkeypatch.setattr(llm, "_BUCKETS_LOADED", False)

    llm.complete_json("اكتب تاني", retries=0)
    assert len(cloudflare.seen) == 1


def test_a_dead_key_does_not_kill_the_run_when_another_provider_is_open(
    monkeypatch, servers
):
    cloudflare = servers(ok)
    gemini = servers(lambda record: (
        401, {"error": {"status": "API_KEY_INVALID"}}, {}))
    _two_providers(
        monkeypatch, cloudflare, gemini,
        models="gemini:gemini-3.5-flash-lite,cloudflare:@cf/zai-org/glm-4.7-flash",
    )
    got, model = llm.complete_json_with_model("اكتب", retries=0)
    assert got["thesis"] == "ok"
    assert model.startswith("cloudflare:")
    assert len(gemini.seen) == 1


def test_each_call_records_the_tokens_the_provider_charged(monkeypatch, servers):
    """The measurement the capacity question actually needs, per call.

    The free tiers bind on tokens per day, so the number that decides whether a
    class fits has to be the provider's own count, recorded with the call, not a
    guess made from characters later.
    """
    def with_usage(record):
        return 200, {
            "choices": [{"message": {"content": json.dumps({"thesis": "ok"})}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 300},
        }, {}

    stub = servers(with_usage)
    monkeypatch.setenv("FINAL_LLM_MODELS", "gemini:gemini-3.5-flash-lite")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_GEMINI", stub.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_GEMINI", "g-key")

    llm.start_calls()
    llm.complete_json("اكتب", retries=0)
    call = llm.calls()[0]
    assert call["prompt_tokens"] == 1200
    assert call["completion_tokens"] == 300
    assert call["total_tokens"] == 1500
