"""One model call, any provider.

The booklet is written by a model, and the model must be swappable: there is no
credential yet, and the one that arrives may be Google AI Studio, OpenAI, or a
local server. So nothing in this package names a provider. It reads four
settings and speaks the shape those settings imply:

    FINAL_LLM_BASE_URL   the endpoint. That is the whole point of this file.
    FINAL_LLM_API_KEY    the key
    FINAL_LLM_MODELS     ordered chain, comma separated; wins over FINAL_LLM_MODEL
    FINAL_LLM_MODEL      single-model form, kept so nothing already written breaks
    FINAL_LLM_PROVIDER   only picks the default base URL when none is given
    FINAL_LLM_EXTRA      JSON object merged into the request body, per provider

`FINAL_LLM_EXTRA` exists because providers disagree about the knobs that decide
whether you get an answer at all: a reasoning model spends its output budget
thinking and returns an empty string unless you turn it down, and another ignores
that knob and needs a bigger budget. A generic body merge keeps those facts in
configuration instead of a branch per vendor, and a malformed value is an error
at startup rather than a request that quietly behaves as if it were not set.

One client, one shape: OpenAI's chat-completions. Every provider worth using
speaks it now, Gemini included, through its /v1beta/openai/ endpoint. So pointing
the booklet at a different brain is a base URL and a key, never a code change,
and the chain above it does not know or care who is behind the URL.

A free tier is not a model, it is a queue. The newest model is the one most
likely to answer 503 UNAVAILABLE, so the chain is configuration: the first model
that answers writes the chapter, and the one that did is recorded with the
chapter. Falling through is not free either - a bad key or a bad prompt fails on
every model - so only the retryable statuses move down the chain.

With no key, `configured()` is False and `complete()` raises LLMNotConfigured.
Callers turn that into a sentence a student can act on, never into a stack trace
and never into a booklet written by something else.

Stdlib only (urllib), so this adds no dependency to the API image.
"""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextvars import ContextVar
import urllib.error
import urllib.request

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4.1-mini",
    "openrouter": "google/gemini-2.5-flash",
    "groq": "llama-3.3-70b-versatile",
    "together": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
    "ollama": "qwen3:8b",
}

# The default base URL per provider, and every one of them is the same protocol.
# Gemini's own OpenAI-compatible surface means the default provider needs no
# special case in the code below.
DEFAULT_BASE = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "ollama": "http://127.0.0.1:11434/v1",
}


class LLMNotConfigured(RuntimeError):
    """No provider or no key: the pipeline cannot write anything yet."""


class LLMError(RuntimeError):
    """The provider answered with an error, or with something we cannot parse."""


class LLMHTTPError(LLMError):
    """A provider answered with a status. The status decides whether to retry.

    429 and 5xx are the free tier being busy: try the next model. 400, 401 and
    403 are this request or this key being wrong: trying the next model only
    fails a second time and burns a day's quota doing it.
    """

    def __init__(self, message: str, *, status: int, provider_status: str = ""):
        super().__init__(message)
        self.status = status
        self.provider_status = provider_status

    @property
    def retryable(self) -> bool:
        return self.status == 429 or 500 <= self.status <= 599


def _chain() -> list[str]:
    """The models to try, in order, from configuration."""
    provider = (os.environ.get("FINAL_LLM_PROVIDER") or "").strip().lower()
    raw = (os.environ.get("FINAL_LLM_MODELS") or "").strip()
    if raw:
        chain = [m.strip() for m in raw.split(",") if m.strip()]
        if chain:
            return chain
    single = (os.environ.get("FINAL_LLM_MODEL") or "").strip()
    return [single or DEFAULT_MODELS.get(provider, "")]


def _settings() -> tuple[str, str, str, str]:
    provider = (os.environ.get("FINAL_LLM_PROVIDER") or "").strip().lower()
    key = (os.environ.get("FINAL_LLM_API_KEY") or "").strip()
    model = _chain()[0]
    base = (os.environ.get("FINAL_LLM_BASE_URL") or "").strip() or DEFAULT_BASE.get(provider, "")
    return provider, key, model, base


def _model_override(model: str) -> None:
    """Point the next call at one model without touching the caller's signature."""
    global _CURRENT_MODEL
    _CURRENT_MODEL = model


_CURRENT_MODEL = ""


def models() -> list[str]:
    return _chain()


def extra_body() -> dict:
    """The configured body overrides. Empty when unset; an error when malformed."""
    raw = (os.environ.get("FINAL_LLM_EXTRA") or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError(f"FINAL_LLM_EXTRA is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("FINAL_LLM_EXTRA must be a JSON object, not a list or a string")
    return parsed


def validate_config() -> None:
    """Fail at startup, not on the first chapter. Called by the worker on boot."""
    extra_body()
    if not configured():
        raise LLMNotConfigured(
            "no LLM provider configured: set FINAL_LLM_PROVIDER and FINAL_LLM_API_KEY"
        )


def configured() -> bool:
    provider, key, model, _ = _settings()
    if not provider or not model:
        return False
    if provider == "ollama":
        return True
    return bool(key) and bool(_settings()[3])


def provider_label() -> str:
    provider, _, _, _ = _settings()
    return f"{provider or 'none'}:{'+'.join(_chain()) or '-'}"


def _post(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("content-type", "application/json")
    for name, value in headers.items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        raise LLMHTTPError(
            f"{exc.code} from provider: {detail}",
            status=exc.code,
            provider_status=_provider_status(detail),
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LLMHTTPError(f"provider unreachable: {exc}", status=0) from exc


def _provider_status(detail: str) -> str:
    """Google's own word for it: UNAVAILABLE, RESOURCE_EXHAUSTED, API_KEY_INVALID."""
    match = re.search(r'"status"\s*:\s*"([A-Z_]+)"', detail or "")
    return match.group(1) if match else ""


def _gemini_native(system: str, messages: list[dict], *, json_mode: bool, temperature: float,
            max_tokens: int, timeout: int) -> str:
    provider, key, model, base = _settings()
    model = _CURRENT_MODEL or model
    base = base or "https://generativelanguage.googleapis.com/v1beta"
    url = f"{base}/models/{model}:generateContent?key={key}"
    contents = [
        {"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
        for m in messages
    ]
    payload: dict = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
            **({"responseMimeType": "application/json"} if json_mode else {}),
        },
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    data = _post(url, payload, {}, timeout)
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise LLMError(f"unexpected provider shape: {json.dumps(data)[:400]}") from exc


def _openai_compatible(system: str, messages: list[dict], *, json_mode: bool, temperature: float,
                       max_tokens: int, timeout: int) -> str:
    _, key, model, base = _settings()
    model = _CURRENT_MODEL or model
    url = f"{base.rstrip('/')}/chat/completions"
    payload: dict = {
        "model": model,
        "messages": ([{"role": "system", "content": system}] if system else []) + messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    # provider knobs last, so they can override anything above
    payload.update(extra_body())
    headers = {"authorization": f"Bearer {key}"} if key else {}
    data = _post(url, payload, headers, timeout)
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as exc:
        raise LLMError(f"unexpected provider shape: {json.dumps(data)[:400]}") from exc


def _anthropic(system: str, messages: list[dict], *, json_mode: bool, temperature: float,
               max_tokens: int, timeout: int) -> str:
    _, key, model, base = _settings()
    model = _CURRENT_MODEL or model
    url = f"{(base or 'https://api.anthropic.com/v1').rstrip('/')}/messages"
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "system": system,
        "messages": messages,
    }
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    data = _post(url, payload, headers, timeout)
    try:
        return data["content"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise LLMError(f"unexpected provider shape: {json.dumps(data)[:400]}") from exc


# A chapter that has not answered in a few minutes is not going to. The deadline
# is wall clock for the whole job, not per call, because three models times two
# retries times a long timeout is eighteen minutes of a student watching a
# spinner. Whoever runs a job calls `start_deadline()` first.
# Per context, not per process. A module global is shared by every job in the
# worker, so one job finishing wipes another job's deadline and the second one
# runs unbounded. That race only shows up when two jobs overlap, which is exactly
# when a stuck job is being watched.
_DEADLINE: ContextVar[float | None] = ContextVar("booklet_deadline", default=None)
_DEADLINE_SECONDS: ContextVar[int] = ContextVar("booklet_deadline_seconds", default=0)


def start_deadline(seconds: int = 240) -> None:
    """Bound the whole chain, not just each request."""
    _DEADLINE.set(time.time() + max(30, int(seconds)))
    _DEADLINE_SECONDS.set(int(seconds))


def clear_deadline() -> None:
    _DEADLINE.set(None)
    _DEADLINE_SECONDS.set(0)


def remaining() -> float | None:
    deadline = _DEADLINE.get()
    return None if deadline is None else deadline - time.time()


def complete(
    prompt: str,
    *,
    system: str = "",
    json_mode: bool = True,
    temperature: float = 0.2,
    max_tokens: int = 8192,
    timeout: int = 60,
    retries: int = 1,
) -> str:
    """One completion, down the configured chain.

    A retryable failure (429, 5xx, no answer) moves to the next model. A fault in
    the request or the key stops the chain, because every later model would fail
    the same way. The error that comes out names every attempt, so a 503 reads as
    "gemini-3.8-flash 503 UNAVAILABLE" and not as a broken prompt.
    """
    if not configured():
        raise LLMNotConfigured(
            "no LLM provider configured: set FINAL_LLM_PROVIDER and FINAL_LLM_API_KEY"
        )
    messages = [{"role": "user", "content": prompt}]
    # One transport. A provider that does not speak this shape is not one we
    # support, and a native client per vendor is how a chain stops being
    # swappable.
    call = _openai_compatible
    attempts: list[str] = []
    last: Exception | None = None
    for model in _chain():
        left = remaining()
        if left is not None and left <= 5:
            break
        _model_override(model)
        for attempt in range(retries + 1):
            left = remaining()
            if left is not None and left <= 5:
                break
            per_call = timeout if left is None else int(min(timeout, max(10, left)))
            try:
                # A socket timeout is per read, not per call: a provider that
                # drips bytes resets it and a job sits in `writing` forever. The
                # call runs in a thread we stop waiting for, so the deadline is a
                # wall and not a hope.
                pool = ThreadPoolExecutor(max_workers=1)
                future = pool.submit(
                    call,
                    system,
                    messages,
                    json_mode=json_mode,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=per_call,
                )
                try:
                    answer = future.result(timeout=per_call + 5)
                except FutureTimeout as exc:
                    # Do not wait for it: the point of the deadline is that the
                    # job stops waiting. One abandoned thread is cheaper than a
                    # student watching a spinner.
                    pool.shutdown(wait=False)
                    raise LLMHTTPError(f"{model} did not answer in {per_call}s", status=0) from exc
                pool.shutdown(wait=False)
                return answer
            except LLMHTTPError as exc:
                last = exc
                label = f"{model} {exc.status} {exc.provider_status}".strip()
                if label not in attempts:
                    attempts.append(label)
                if not exc.retryable:
                    raise LLMHTTPError(
                        "؛ ".join(attempts) + f" | {exc}",
                        status=exc.status,
                        provider_status=exc.provider_status,
                    ) from exc
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
            except LLMError as exc:
                last = exc
                attempts.append(f"{model} {exc}")
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
    _model_override("")
    spent = _DEADLINE_SECONDS.get()
    used = f"{spent}s" if spent else "no deadline"
    raise LLMError(f"every model in the chain failed ({used}): " + "؛ ".join(attempts)) from last


def used_model() -> str:
    """The model that answered the last call in this process."""
    return _CURRENT_MODEL


def _loads(text: str) -> dict:
    """Parse JSON even when the model wrapped it in prose or a code fence."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1]
        if raw.startswith("json"):
            raw = raw[4:]
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise LLMError(f"no JSON object in the answer: {text[:300]}")
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"invalid JSON from the model: {exc}: {text[start:start + 300]}") from exc


def complete_json(prompt: str, **kwargs) -> dict:
    return _loads(complete(prompt, **kwargs))


def complete_json_with_model(prompt: str, **kwargs) -> tuple[dict, str]:
    """The answer and the model that gave it, so a chapter records its author."""
    text = complete(prompt, **kwargs)
    return _loads(text), used_model()
