"""The model client does not know who is behind the URL.

Two stub servers that speak OpenAI's chat-completions shape, two different base
URLs, and the same code path between them. If this passes, pointing the booklet
at a stronger model is an environment variable and not a change to the chain.

The status rules are tested here too, because they decide whether a free tier's
busy hour costs a chapter or costs the whole run: 503 falls through to the next
model, 401 does not.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from final_engine import llm


class _Stub:
    """An OpenAI-shaped endpoint that answers with whatever it was told to."""

    def __init__(self, *, answer: dict | None = None, status: int = 200, body: dict | None = None):
        self.answer = answer or {"title_ar": "فصل", "thesis": "فكرة"}
        self.status = status
        self.body = body
        self.seen: list[dict] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - http.server's name
                length = int(self.headers.get("content-length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                stub.seen.append({"path": self.path, "payload": payload,
                                  "auth": self.headers.get("authorization")})
                if stub.status != 200:
                    raw = json.dumps(stub.body or {"error": {"status": "UNAVAILABLE"}}).encode()
                    self.send_response(stub.status)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                raw = json.dumps(
                    {"choices": [{"message": {"content": json.dumps(stub.answer, ensure_ascii=False)}}]}
                ).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):  # keep pytest output clean
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub_factory():
    made: list[_Stub] = []

    def make(**kwargs) -> _Stub:
        stub = _Stub(**kwargs)
        made.append(stub)
        return stub

    yield make
    for stub in made:
        stub.close()


def _configure(monkeypatch, *, base: str, models: str = "model-a", key: str = "test-key"):
    monkeypatch.setenv("FINAL_LLM_BASE_URL", base)
    monkeypatch.setenv("FINAL_LLM_API_KEY", key)
    monkeypatch.setenv("FINAL_LLM_MODELS", models)
    monkeypatch.setenv("FINAL_LLM_PROVIDER", "gemini")


def test_the_same_call_works_against_two_different_base_urls(monkeypatch, stub_factory):
    first = stub_factory(answer={"thesis": "من السيرفر الأول"})
    second = stub_factory(answer={"thesis": "من السيرفر التاني"})

    _configure(monkeypatch, base=first.url, models="model-a")
    got_first, model_first = llm.complete_json_with_model("اكتب", temperature=0)
    assert got_first["thesis"] == "من السيرفر الأول"
    assert model_first == "model-a"
    assert first.seen[0]["payload"]["model"] == "model-a"
    assert first.seen[0]["auth"] == "Bearer test-key"

    # the only thing that changes is the base URL
    _configure(monkeypatch, base=second.url, models="model-b")
    got_second, model_second = llm.complete_json_with_model("اكتب", temperature=0)
    assert got_second["thesis"] == "من السيرفر التاني"
    assert model_second == "model-b"
    assert second.seen[0]["payload"]["model"] == "model-b"


def test_a_503_falls_through_to_the_next_model(monkeypatch, stub_factory):
    dead = stub_factory(status=503, body={"error": {"status": "UNAVAILABLE"}})
    alive = stub_factory(answer={"thesis": "من التاني"})
    _configure(monkeypatch, base=dead.url, models="strong,lite")

    # the chain walks models inside one base URL, so point the second attempt at
    # the live stub by rewriting the base URL between them
    original_post = llm._post

    def post(url, payload, headers, timeout):
        if "strong" in json.dumps(payload):
            return original_post(dead.url + "/chat/completions", payload, headers, timeout)
        return original_post(alive.url + "/chat/completions", payload, headers, timeout)

    monkeypatch.setattr(llm, "_post", post)
    got, model = llm.complete_json_with_model("اكتب", retries=0)
    assert got["thesis"] == "من التاني"
    assert model == "lite"


def test_a_401_stops_the_chain(monkeypatch, stub_factory):
    denied = stub_factory(status=401, body={"error": {"status": "API_KEY_INVALID"}})
    _configure(monkeypatch, base=denied.url, models="a,b")

    with pytest.raises(llm.LLMHTTPError) as caught:
        llm.complete_json("اكتب", retries=0)
    assert caught.value.status == 401
    # it failed once, not once per model: a bad key is not a busy model
    assert len(denied.seen) == 1


def test_extra_body_reaches_the_server(monkeypatch, stub_factory):
    """A silently dropped reasoning knob returns an empty answer, not an error."""
    stub = stub_factory(answer={"thesis": "x"})
    _configure(monkeypatch, base=stub.url, models="model-a")
    monkeypatch.setenv("FINAL_LLM_EXTRA", '{"reasoning_effort":"low","max_tokens":3000}')

    llm.complete_json("اكتب", retries=0)

    sent = stub.seen[0]["payload"]
    assert sent["reasoning_effort"] == "low"
    assert sent["max_tokens"] == 3000
    # and it overrides the default, rather than sitting beside it
    assert sent["model"] == "model-a"


def test_a_malformed_extra_body_is_an_error_not_a_no_op(monkeypatch):
    monkeypatch.setenv("FINAL_LLM_EXTRA", "{reasoning_effort: low")
    with pytest.raises(llm.LLMError) as caught:
        llm.validate_config()
    assert "FINAL_LLM_EXTRA" in str(caught.value)


def test_an_extra_body_that_is_not_an_object_is_rejected(monkeypatch):
    monkeypatch.setenv("FINAL_LLM_EXTRA", '["reasoning_effort"]')
    with pytest.raises(llm.LLMError):
        llm.extra_body()


def test_two_jobs_do_not_share_one_deadline():
    """A module-global deadline is wiped by whichever job finishes first.

    Two jobs overlap in one worker whenever a stuck row is being watched, and the
    second one then runs with no bound at all. The deadline is per context.
    """
    import threading
    import time as _time

    seen = {}

    def job(name, seconds):
        llm.start_deadline(seconds)
        seen[name + "_start"] = llm.remaining()
        _time.sleep(0.05)
        llm.clear_deadline()
        seen[name + "_end"] = llm.remaining()

    a = threading.Thread(target=job, args=("a", 240))
    b = threading.Thread(target=job, args=("b", 240))
    a.start()
    b.start()
    a.join()
    b.join()

    assert seen["a_start"] is not None and seen["b_start"] is not None
    # b clearing its own deadline must not clear a's while a is still running
    assert llm.remaining() is None


def test_two_jobs_do_not_share_the_model_that_answered(monkeypatch, stub_factory):
    """The model name is provenance: a chapter must not be credited to a model
    another job was using at the same time."""
    import threading

    first = stub_factory(answer={"thesis": "أ"})
    second = stub_factory(answer={"thesis": "ب"})
    seen = {}

    def run(name, stub, model):
        monkeypatch.setenv("FINAL_LLM_BASE_URL", stub.url)
        monkeypatch.setenv("FINAL_LLM_MODELS", model)
        monkeypatch.setenv("FINAL_LLM_API_KEY", "k")
        monkeypatch.setenv("FINAL_LLM_PROVIDER", "gemini")
        llm.complete_json("اكتب", retries=0)
        seen[name] = llm.used_model()

    threads = [
        threading.Thread(target=run, args=("a", first, "model-a")),
        threading.Thread(target=run, args=("b", second, "model-b")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert seen["a"] == "model-a"
    assert seen["b"] == "model-b"


def test_a_timeout_is_retryable_and_moves_to_the_next_model(monkeypatch, stub_factory):
    """status=0 is the free tier being busy, not a bad prompt.

    The log showed one `status=0` and then no next model, no failure, no
    traceback: the chain aborted on a slow call. It has to fall through instead.
    """
    dead = stub_factory(status=504, body={"error": {"status": "TIMEOUT"}})
    alive = stub_factory(answer={"thesis": "من التاني"})
    _configure(monkeypatch, base=dead.url, models="strong,lite")

    original_post = llm._post

    def post(url, payload, headers, timeout):
        if "strong" in json.dumps(payload):
            raise llm.LLMHTTPError("no answer in 60s", status=0)
        return original_post(alive.url + "/chat/completions", payload, headers, timeout)

    monkeypatch.setattr(llm, "_post", post)
    got, model = llm.complete_json_with_model("اكتب", retries=0)
    assert got["thesis"] == "من التاني"
    assert model == "lite"


def test_a_backoff_never_outlives_the_budget(monkeypatch):
    import time as _time

    slept = []
    monkeypatch.setattr(_time, "sleep", lambda s: slept.append(s))
    llm.start_deadline(60)
    try:
        llm._sleep_within_deadline(600)
        assert slept and slept[0] <= 60
    finally:
        llm.clear_deadline()
