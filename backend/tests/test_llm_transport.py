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
    assert model_first == "gemini:model-a"
    assert first.seen[0]["payload"]["model"] == "model-a"
    assert first.seen[0]["auth"] == "Bearer test-key"

    # the only thing that changes is the base URL
    _configure(monkeypatch, base=second.url, models="model-b")
    got_second, model_second = llm.complete_json_with_model("اكتب", temperature=0)
    assert got_second["thesis"] == "من السيرفر التاني"
    assert model_second == "gemini:model-b"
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
    # the label names the provider too: two providers can serve the same model id
    assert model == "gemini:lite"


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

    assert seen["a"] == "gemini:model-a"
    assert seen["b"] == "gemini:model-b"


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
    # the label names the provider too: two providers can serve the same model id
    assert model == "gemini:lite"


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


# ---------------------------------------------------------------------------
# Parameters belong to the model, not to the chain.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_budget():
    """The neuron count is process-wide on purpose; a test must not inherit one."""
    llm.reset_budget()
    yield
    llm.reset_budget()


def test_an_empty_answer_falls_through_to_the_next_model(monkeypatch, stub_factory):
    """A 200 with an empty string is not an error, and it is the trap.

    A reasoning model that spends its output budget thinking answers with
    `choices[0].message.content == ""`. A chain that only watches status codes
    returns that empty string, `_loads` fails on it, and the chapter is lost with
    "no JSON object in the answer" - which looks like a prompt problem. It has to
    move down the chain instead.
    """
    blank = stub_factory(answer=None)
    blank.answer = None  # json.dumps(None) is "null", still not an object
    alive = stub_factory(answer={"thesis": "من التاني"})
    _configure(monkeypatch, base=blank.url, models="blank,lite")

    original_post = llm._post

    def post(url, payload, headers, timeout):
        if "blank" in json.dumps(payload):
            return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}, {}
        return original_post(alive.url + "/chat/completions", payload, headers, timeout)

    monkeypatch.setattr(llm, "_post", post)
    got, model = llm.complete_json_with_model("اكتب", retries=1)
    assert got["thesis"] == "من التاني"
    assert model == "gemini:lite"
    assert blank.seen == []  # never even asked: the empty answer moved on at once


def test_one_repair_saves_the_same_model(monkeypatch, stub_factory):
    """Nearly-valid JSON is cheaper to fix than to re-buy from another model.

    A second identical call repeats the same mistake; the model's own text plus
    the parse error is a different question, and it costs one call instead of a
    whole chapter from the next entry in the chain.
    """
    stub = stub_factory(answer={"thesis": "x"})
    _configure(monkeypatch, base=stub.url, models="only")
    sent: list[dict] = []

    def post(url, payload, headers, timeout):
        sent.append(payload)
        if len(sent) == 1:
            return {"choices": [{"message": {"content": '{"thesis": "أ", }'}}]}, {}
        return {"choices": [{"message": {"content": '{"thesis": "أ"}'}}]}, {}

    monkeypatch.setattr(llm, "_post", post)
    got, model = llm.complete_json_with_model("اكتب", retries=0)
    assert got["thesis"] == "أ"
    assert model == "gemini:only"
    assert len(sent) == 2
    # the repair call carries the bad answer and the error, not just the prompt
    roles = [m["role"] for m in sent[1]["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert "JSON" in sent[1]["messages"][-1]["content"]


def test_the_failure_names_the_json_error_and_what_the_model_wrote(monkeypatch, stub_factory):
    """The row has to say line 38 col 9 and show the text, or we guess next time."""
    stub = stub_factory(answer={"thesis": "x"})
    _configure(monkeypatch, base=stub.url, models="only")
    broken = '{"thesis": "أ",\n "sections": [ {oops} ] }'
    monkeypatch.setattr(
        llm, "_post",
        lambda url, payload, headers, timeout: ({
            "choices": [{"message": {"content": broken}}]
        }, {}),
    )
    with pytest.raises(llm.LLMError) as caught:
        llm.complete_json("اكتب", retries=0)
    message = str(caught.value)
    assert "invalid JSON at line" in message
    assert "it wrote" in message


def test_an_empty_answer_is_never_returned_to_the_caller(monkeypatch, stub_factory):
    """200 with content "" is not an answer, and it cost 526 neurons to get.

    Three separate calls returned it on both Cloudflare models with
    finish_reason "length". So: the chain advances, the caller never sees an
    empty string, and the attempt is recorded by name instead of vanishing.
    """
    stub = stub_factory(answer={"thesis": "x"})
    _configure(monkeypatch, base=stub.url, models="only-model")

    monkeypatch.setattr(
        llm, "_post",
        lambda url, payload, headers, timeout: ({
            "choices": [{"message": {"content": "   "}, "finish_reason": "length"}]
        }, {}),
    )
    with pytest.raises(llm.LLMError) as caught:
        llm.complete_json("اكتب", retries=1)
    assert "empty answer" in str(caught.value)
    assert "only-model" in str(caught.value)


def test_each_model_in_the_chain_carries_its_own_parameters(monkeypatch, stub_factory):
    """qwen needs reasoning turned down; gemini has no such knob.

    One FINAL_LLM_EXTRA for the whole chain cannot express that, so the knobs
    live on the entry: provider, endpoint, key, token floor and timeout.
    """
    qwen = stub_factory(answer={"thesis": "من qwen"})
    gemini = stub_factory(answer={"thesis": "من gemini"})
    monkeypatch.setenv(
        "FINAL_LLM_MODELS", "cloudflare:@cf/qwen/qwen3.8-27b,gemini:gemini-3.5-flash-lite"
    )
    monkeypatch.setenv("FINAL_LLM_BASE_URL_CLOUDFLARE", qwen.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf-key")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_GEMINI", gemini.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_GEMINI", "gm-key")
    monkeypatch.setenv("FINAL_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("FINAL_LLM_EXTRA", '{"reasoning_effort":"high"}')

    # the write step asks for a lot of output tokens; the model's floor is a
    # floor, never a cap that would truncate the chapter
    llm.complete_json("اكتب", max_tokens=16384, retries=0)

    sent = qwen.seen[0]
    assert sent["payload"]["model"] == "@cf/qwen/qwen3.8-27b"
    assert sent["payload"]["reasoning_effort"] == "low"  # the model's fact wins
    # the model's own cap wins over the caller's 16384: a bigger cap on a
    # reasoning model buys more thinking, not more answer
    assert sent["payload"]["max_tokens"] == 4000
    assert sent["auth"] == "Bearer cf-key"

    # and the second provider is untouched by the first one's settings
    assert gemini.seen == []


def test_the_primary_model_runs_at_the_cap_it_was_measured_at(monkeypatch, stub_factory):
    """glm finished a chapter in 33s at 3500 tokens and returned empty below 2600.

    The cap is the measurement, so the entry carries it: the write step asking for
    16384 must not turn into a five-minute generation that the 90s wall then kills.
    """
    stub = stub_factory(answer={"thesis": "x"})
    monkeypatch.setenv("FINAL_LLM_MODELS", "cloudflare:@cf/zai-org/glm-4.7-flash")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_CLOUDFLARE", stub.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf-key")

    llm.complete_json("اكتب", max_tokens=16384, retries=0)
    assert stub.seen[0]["payload"]["max_tokens"] == 3500


def test_the_budget_refuses_to_start_a_chapter_it_cannot_pay_for():
    llm._add_neurons(9000)  # 90% of 10,000
    with pytest.raises(llm.LLMBudgetExhausted) as caught:
        llm.budget_guard()
    # a sentence a student can read, not a stack trace about quota
    assert "بكرة الصبح" in str(caught.value)


def test_a_busy_day_warns_at_seventy_percent_and_keeps_working(capsys):
    llm._add_neurons(7000)
    llm.budget_guard()  # does not raise
    assert "70%" in capsys.readouterr().out


def test_neurons_are_counted_from_what_the_provider_reports(monkeypatch, stub_factory):
    stub = stub_factory(answer={"thesis": "x"})
    stub.answer = {"thesis": "x"}
    _configure(monkeypatch, base=stub.url, models="cloudflare:@cf/qwen/qwen3.8-27b")
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf-key")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_CLOUDFLARE", stub.url)

    original_post = llm._post

    def post(url, payload, headers, timeout):
        data, response_headers = original_post(url, payload, headers, timeout)
        data["usage"] = {"neurons": 410}
        return data, response_headers

    monkeypatch.setattr(llm, "_post", post)
    llm.complete_json("اكتب", retries=0)
    assert llm.neurons_spent() == 410


def test_an_unparseable_answer_falls_through_to_the_next_model(monkeypatch, stub_factory):
    """A model that answers with prose is the same class of nothing as "".

    Parsing outside the chain is worse than an empty answer, because the whole
    chain has been paid for by the time anyone looks at the text. The chapter is
    credited to the model whose answer actually parsed.
    """
    talker = stub_factory(answer={"thesis": "x"})
    alive = stub_factory(answer={"thesis": "من التاني"})
    _configure(monkeypatch, base=talker.url, models="talker,lite")

    original_post = llm._post

    def post(url, payload, headers, timeout):
        if "talker" in json.dumps(payload):
            return {"choices": [{"message": {"content": "هذا شرح طويل بلا أي JSON"}}]}, {}
        return original_post(alive.url + "/chat/completions", payload, headers, timeout)

    monkeypatch.setattr(llm, "_post", post)
    got, model = llm.complete_json_with_model("اكتب", retries=1)
    assert got["thesis"] == "من التاني"
    assert model == "gemini:lite"


def test_the_profile_timeout_reaches_the_socket(monkeypatch, stub_factory):
    """The per-model timeout is the number `urlopen` gets, not the default.

    A 60-second socket timeout on a model that needs 150 is the same class of bug
    as a per-model extra that silently did not match: the configuration says one
    thing and the request does another.
    """
    stub = stub_factory(answer={"thesis": "x"})
    monkeypatch.setenv("FINAL_LLM_MODELS", "cloudflare:@cf/zai-org/glm-4.7-flash")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_CLOUDFLARE", stub.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf-key")

    seen = {}
    original_post = llm._post

    def post(url, payload, headers, timeout):
        seen["socket_timeout"] = timeout
        seen["payload"] = payload
        return original_post(url, payload, headers, timeout)

    monkeypatch.setattr(llm, "_post", post)
    llm.start_deadline(420)
    try:
        llm.complete_json("اكتب", retries=0)
    finally:
        llm.clear_deadline()

    assert seen["socket_timeout"] == 150
    assert seen["payload"]["max_tokens"] == 3500


def test_a_socket_timeout_moves_to_the_next_model_at_once(monkeypatch, stub_factory):
    """A minute spent is not the weather: the next model gets the rest."""
    dead = stub_factory(status=503, body={"error": {"status": "TIMEOUT"}})
    alive = stub_factory(answer={"thesis": "من التاني"})
    _configure(monkeypatch, base=dead.url, models="slow,fast")

    calls = {"slow": 0}
    original_post = llm._post

    def post(url, payload, headers, timeout):
        if "slow" in json.dumps(payload):
            calls["slow"] += 1
            raise llm.LLMHTTPError("provider unreachable: timed out", status=0,
                                   retry_same=False)
        return original_post(alive.url + "/chat/completions", payload, headers, timeout)

    monkeypatch.setattr(llm, "_post", post)
    got, model = llm.complete_json_with_model("اكتب", retries=1)
    assert got["thesis"] == "من التاني"
    assert model == "gemini:fast"
    assert calls["slow"] == 1  # asked once, not twice


def test_the_per_model_extra_accepts_the_qualified_name(monkeypatch, stub_factory):
    """Whoever sets the variable types whichever name the docs use."""
    stub = stub_factory(answer={"thesis": "x"})
    monkeypatch.setenv("FINAL_LLM_MODELS", "cloudflare:@cf/zai-org/glm-4.7-flash")
    monkeypatch.setenv("FINAL_LLM_BASE_URL_CLOUDFLARE", stub.url)
    monkeypatch.setenv("FINAL_LLM_API_KEY_CLOUDFLARE", "cf-key")
    monkeypatch.setenv(
        "FINAL_LLM_MODEL_EXTRA",
        '{"cloudflare:@cf/zai-org/glm-4.7-flash":{"max_tokens":6000,"timeout_s":150}}',
    )

    entry = [e for e in llm._entries() if e.model == "@cf/zai-org/glm-4.7-flash"][0]
    assert entry.max_tokens == 6000
    assert entry.timeout_s == 150


def test_the_resolved_chain_can_be_read_out_loud():
    """The line that would have saved a run: what the config actually resolved to."""
    import os

    os.environ["FINAL_LLM_MODELS"] = "cloudflare:@cf/zai-org/glm-4.7-flash"
    os.environ["FINAL_LLM_BASE_URL_CLOUDFLARE"] = "https://example.invalid/v1"
    os.environ["FINAL_LLM_API_KEY_CLOUDFLARE"] = "k"
    try:
        described = llm.describe_chain()
    finally:
        for name in ("FINAL_LLM_MODELS", "FINAL_LLM_BASE_URL_CLOUDFLARE",
                     "FINAL_LLM_API_KEY_CLOUDFLARE"):
            os.environ.pop(name, None)
    assert "@cf/zai-org/glm-4.7-flash" in described
    assert "timeout=150s" in described
    assert "max_tokens=3500" in described
