"""One model call, any provider.

The booklet is written by a model, and the model must be swappable: the free
tiers change, the best model changes, and a chain that names one vendor in code
is a chain that has to be edited on the night the quota runs out. So nothing in
this package is written against a vendor's SDK. It reads settings and speaks the
one shape they all speak:

    FINAL_LLM_MODELS           ordered chain: `provider:model,provider:model,...`
    FINAL_LLM_API_KEY_<PROV>   the key for one provider
    FINAL_LLM_API_KEY          the key for everything else
    FINAL_LLM_BASE_URL_<PROV>  the endpoint for one provider
    FINAL_LLM_BASE_URL         the endpoint, when the chain is one provider
    FINAL_LLM_PROVIDER         the provider of an entry written without a prefix
    FINAL_LLM_EXTRA            JSON object merged into every request body
    FINAL_LLM_MODEL_EXTRA      JSON object of per-model overrides, keyed by model

One client, one shape: OpenAI's chat-completions. Gemini, Cloudflare Workers AI,
OpenRouter, Groq and a local server all speak it, so pointing the booklet at a
different brain is configuration and never a code change.

**Parameters belong to the model, not to the chain.** The facts that decide
whether a model answers at all are per-model and measured: a reasoning model
spends its output budget thinking and returns an empty string unless you turn it
down, and another ignores that knob and returns an empty string under 2600 output
tokens. `MODEL_PROFILES` below carries those facts, the chain entry carries the
rest, and a generic body merge keeps anything new in configuration instead of a
branch per vendor.

A free tier is not a model, it is a queue. The newest model is the one most
likely to answer 503 UNAVAILABLE, so the chain is configuration: the first model
that answers writes the chapter, and the one that did is recorded with the
chapter. Falling through is not free either - a bad key or a bad prompt fails on
every model - so only the retryable failures move down the chain, and an empty
answer counts as one of them, because a chain that only watches status codes
will happily ship a blank chapter.

Neurons are money. Cloudflare bills the free allowance in neurons and reports
what each call spent, so this module counts them as it goes and refuses to start
work it cannot finish. The count lives in this process: a redeploy forgets it,
and the provider's own 429 is the backstop when it does.

With no usable entry, `configured()` is False and `complete()` raises
LLMNotConfigured. Callers turn that into a sentence a student can act on, never
into a stack trace and never into a booklet written by something else.

Stdlib only (urllib), so this adds no dependency to the API image.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "cloudflare": "@cf/qwen/qwen3.8-27b",
    "openai": "gpt-4.1-mini",
    "openrouter": "google/gemini-2.5-flash",
    "groq": "llama-3.3-70b-versatile",
    "together": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
    "ollama": "qwen3:8b",
}

# The default base URL per provider, and every one of them is the same protocol.
# Cloudflare's is per account, so it is built from the account id rather than
# written here; FINAL_LLM_BASE_URL_CLOUDFLARE overrides it outright.
DEFAULT_BASE = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "cloudflare": "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "ollama": "http://127.0.0.1:11434/v1",
}

# What each model needs to answer at all, and what one chapter costs it.
#
# Measured on the live endpoint against a 7,000-character Arabic chapter, not
# guessed: qwen answered in 25.2s for 410 neurons with reasoning turned down and
# took 64s at the default reasoning effort; glm ignores reasoning_effort and
# returns an empty string below 2600 output tokens.
#
# `max_tokens` is the model's own number and it wins over the caller's: these are
# the caps the measurements were taken at, and a bigger cap on a reasoning model
# buys more thinking, not more answer. FINAL_LLM_EXTRA can still raise it for one
# deployment without a code change.
MODEL_PROFILES: dict[str, dict] = {
    # glm is primary: a full chapter's three sections in 33s, finish_reason
    # "stop", 114 neurons, and no reasoning knob to turn down.
    "@cf/zai-org/glm-4.7-flash": {
        "max_tokens": 3500,
        # 33s for three sections is ~30-45 output tokens a second, so a whole
        # six-page chapter with tables and fifteen questions is 90-150s. 90s was
        # half a chapter and the wall killed it; 150s is the measured range with
        # room to finish, chosen rather than inherited.
        "timeout_s": 150,
        "est_neurons": 400,
        "extra_body": {},
    },
    # qwen writes slightly better prose and costs twenty times as much: 1,254
    # neurons to truncate at 1.5 sections when the cap was 3000, three empty
    # answers at 526 neurons each, and its reasoning alone runs 6,000-7,700
    # characters before the answer starts. 180s, because a 60s timeout kills
    # every chapter it starts halfway.
    "@cf/qwen/qwen3.8-27b": {
        "max_tokens": 4000,
        "timeout_s": 180,
        "est_neurons": 2200,
        "extra_body": {"reasoning_effort": "low"},
    },
    "gemini-3.5-flash-lite": {"timeout_s": 60, "est_neurons": 0},
    "gemini-3.8-flash": {"timeout_s": 60, "est_neurons": 0},
}

DEFAULT_MAX_TOKENS = 8192
DEFAULT_TIMEOUT_S = 60

# Cloudflare's free allowance, in neurons, per day (00:00 UTC). A chapter on the
# primary model is 250-400 neurons, so ten thousand is 25-40 chapters: the budget
# refuses work it cannot pay for instead of dying in the middle of one.
NEURONS_PER_CHAPTER = 400
DAILY_NEURON_BUDGET = 10000
_WARN_AT = 0.70
_STOP_AT = 0.90

# The sentence a student reads when the free allowance is gone for the day. Not
# a stack trace, not "quota exceeded", and not a promise about tomorrow's price.
BUDGET_SPENT_AR = (
    "المذكرة وصلت لحد الاستخدام المجاني النهاردة، جرّب تاني بكرة الصبح."
)


class LLMNotConfigured(RuntimeError):
    """No provider or no key: the pipeline cannot write anything yet."""


class LLMError(RuntimeError):
    """The provider answered with an error, or with something we cannot parse."""


class LLMBudgetExhausted(LLMError):
    """Today's free allowance is spent. Carries the student's sentence."""


class LLMHTTPError(LLMError):
    """A provider answered with a status. The status decides whether to retry.

    429 and 5xx are the free tier being busy: try the next model. 400, 401 and
    403 are this request or this key being wrong: trying the next model only
    fails a second time and burns a day's quota doing it.
    """

    def __init__(self, message: str, *, status: int, provider_status: str = "",
                 retry_same: bool = True):
        super().__init__(message)
        self.status = status
        self.provider_status = provider_status
        # An empty answer is the model, not the weather: asking the same model
        # again is a minute of the deadline spent to learn nothing.
        self.retry_same = retry_same

    @property
    def retryable(self) -> bool:
        # 0 is "no answer": a socket timeout, an unreachable provider, or an
        # empty string where a chapter should be. That is the free tier being
        # busy, not a bad prompt, so it moves down the chain like a 5xx.
        # Treating it as fatal aborted the whole chain on one slow call, which
        # is what the log showed.
        return self.status in (0, 429) or 500 <= self.status <= 599


@dataclass(frozen=True)
class ModelEntry:
    """One rung of the chain: who answers, with which knobs, at what price."""

    provider: str
    model: str
    base: str
    key: str
    max_tokens: int = 0
    timeout_s: int = DEFAULT_TIMEOUT_S
    extra_body: dict = field(default_factory=dict)
    est_neurons: int = 0

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}" if self.provider else self.model

    @property
    def usable(self) -> bool:
        if not self.base or not self.model:
            return False
        return bool(self.key) or self.provider == "ollama"


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _provider_env(prefix: str, provider: str) -> str:
    return _env(f"{prefix}_{provider.upper().replace('-', '_')}")


def _base_for(provider: str, *, single: bool) -> str:
    """The endpoint for one provider.

    A per-provider URL always wins. The generic `FINAL_LLM_BASE_URL` applies when
    the whole chain is one provider, which is how every existing deployment is
    configured, and never silently points a second provider at the first one's
    host.
    """
    specific = _provider_env("FINAL_LLM_BASE_URL", provider)
    if specific:
        return specific
    generic = _env("FINAL_LLM_BASE_URL")
    if generic and (single or provider == _env("FINAL_LLM_PROVIDER").lower()):
        return generic
    template = DEFAULT_BASE.get(provider, "")
    if "{account}" in template:
        account = _provider_env("FINAL_LLM_ACCOUNT", provider) or _env("CLOUDFLARE_ACCOUNT_ID")
        return template.format(account=account) if account else ""
    return template


def _key_for(provider: str) -> str:
    return _provider_env("FINAL_LLM_API_KEY", provider) or _env("FINAL_LLM_API_KEY")


def _raw_chain() -> list[str]:
    raw = _env("FINAL_LLM_MODELS")
    if raw:
        chain = [m.strip() for m in raw.split(",") if m.strip()]
        if chain:
            return chain
    single = _env("FINAL_LLM_MODEL")
    if single:
        return [single]
    provider = _env("FINAL_LLM_PROVIDER").lower()
    default = DEFAULT_MODELS.get(provider, "")
    return [default] if default else []


def _split(raw: str) -> tuple[str, str]:
    """`cloudflare:@cf/qwen/qwen3.8-27b` -> ("cloudflare", "@cf/qwen/qwen3.8-27b").

    A bare model name takes its provider from FINAL_LLM_PROVIDER. Only a prefix
    this module knows is treated as a provider, so a model with a colon in its
    name (`qwen3:8b`) is not read as a provider called qwen3.
    """
    provider, sep, model = raw.partition(":")
    if sep and provider.strip().lower() in DEFAULT_BASE:
        return provider.strip().lower(), model.strip()
    return _env("FINAL_LLM_PROVIDER").lower(), raw.strip()


def _model_extra() -> dict:
    """Per-model overrides, keyed by model id. An error when malformed."""
    raw = _env("FINAL_LLM_MODEL_EXTRA")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError(f"FINAL_LLM_MODEL_EXTRA is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("FINAL_LLM_MODEL_EXTRA must be a JSON object keyed by model")
    return parsed


def _entries() -> list[ModelEntry]:
    """The chain, resolved: provider, endpoint, key and per-model knobs."""
    raw = _raw_chain()
    providers = {_split(r)[0] for r in raw}
    single = len(providers) <= 1
    overrides = _model_extra()
    out: list[ModelEntry] = []
    for item in raw:
        provider, model = _split(item)
        profile = dict(MODEL_PROFILES.get(model) or {})
        # either spelling: whoever sets the variable types whichever name the
        # documentation calls the model by, and a silent miss costs a timeout and
        # a token cap
        profile.update(overrides.get(model) or overrides.get(f"{provider}:{model}") or {})
        out.append(
            ModelEntry(
                provider=provider,
                model=model,
                base=_base_for(provider, single=single),
                key=_key_for(provider),
                max_tokens=int(profile.get("max_tokens") or 0),
                timeout_s=int(profile.get("timeout_s") or DEFAULT_TIMEOUT_S),
                extra_body=dict(profile.get("extra_body") or {}),
                est_neurons=int(profile.get("est_neurons") or 0),
            )
        )
    return out


def _chain() -> list[str]:
    """The models to try, in order, as labels."""
    return [e.label for e in _entries()]


# Which model answered, per context. Not a module global: two jobs in one worker
# would overwrite each other and a chapter would be attributed to a model that
# did not write it.
_USED_MODEL: ContextVar[str] = ContextVar("booklet_used_model", default="")

# One record per attempt, per context. The worker stores it with the job, so a
# failed chapter can be read from the row instead of from a log somebody else
# has to open. Not a global: two jobs in one worker must not mix their calls.
_CALLS: ContextVar[list | None] = ContextVar("booklet_calls", default=None)


def start_calls() -> None:
    """Begin recording this job's calls."""
    _CALLS.set([])


def calls() -> list[dict]:
    return list(_CALLS.get() or [])


def _record(**fields) -> None:
    log = _CALLS.get()
    if log is not None:
        log.append(fields)


def models() -> list[str]:
    return _chain()


def extra_body() -> dict:
    """The configured body overrides. Empty when unset; an error when malformed."""
    raw = _env("FINAL_LLM_EXTRA")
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
    _model_extra()
    entries = _entries()
    for entry in entries:
        if not entry.usable:
            print(f"model chain: {entry.label} is not usable "
                  f"(base={bool(entry.base)} key={bool(entry.key)})", flush=True)
    if not configured():
        raise LLMNotConfigured(
            "no LLM provider configured: set FINAL_LLM_MODELS and the provider's key"
        )


def configured() -> bool:
    try:
        return any(e.usable for e in _entries())
    except LLMError:
        # A malformed override is a deployment fault, and validate_config() at
        # boot is where it is reported with its own name. A caller asking whether
        # a model is available gets the honest answer: not this one.
        return False


def provider_label() -> str:
    try:
        labels = [e.label for e in _entries()]
    except LLMError:
        return "misconfigured"
    return "+".join(labels) or "none"


# --------------------------------------------------------------------------
# The budget. Deliberately process-wide: it is the day's allowance, not one
# job's, so every thread and every job in this worker spends from the same
# count. The per-job state above is ContextVars for the opposite reason.
# --------------------------------------------------------------------------

_SPENT: dict[str, int] = {}
_SPENT_LOCK = threading.Lock()
_WARNED: set[tuple[str, str]] = set()


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def neurons_spent() -> int:
    with _SPENT_LOCK:
        return _SPENT.get(_today(), 0)


def _add_neurons(count: int, *, model: str = "") -> None:
    if count <= 0:
        return
    day = _today()
    with _SPENT_LOCK:
        # yesterday's key is dropped rather than carried: the allowance resets
        # at 00:00 UTC and a number that only grows would stop work forever.
        for old in [k for k in _SPENT if k != day]:
            _SPENT.pop(old, None)
        _SPENT[day] = _SPENT.get(day, 0) + count
        spent = _SPENT[day]
        warn = None
        if DAILY_NEURON_BUDGET > 0:
            if spent >= _WARN_AT * DAILY_NEURON_BUDGET and (day, "warn") not in _WARNED:
                _WARNED.add((day, "warn"))
                warn = f"neurons {spent}/{DAILY_NEURON_BUDGET} (70%): chapters still start"
            if spent >= _STOP_AT * DAILY_NEURON_BUDGET and (day, "stop") not in _WARNED:
                _WARNED.add((day, "stop"))
                warn = f"neurons {spent}/{DAILY_NEURON_BUDGET} (90%): no new chapters today"
    if warn:
        print(f"[llm] {warn}" + (f" last={model}" if model else ""), flush=True)


def budget_guard() -> None:
    """Refuse to start work the day's allowance cannot pay for.

    Called before a chapter starts and before every call: a budget that only
    refuses after the money is spent is a report, not a guard.
    """
    if DAILY_NEURON_BUDGET <= 0:
        return
    spent = neurons_spent()
    if spent >= _STOP_AT * DAILY_NEURON_BUDGET:
        raise LLMBudgetExhausted(BUDGET_SPENT_AR)


def reset_budget() -> None:
    """For tests, and for an operator who knows the allowance was raised."""
    with _SPENT_LOCK:
        _SPENT.clear()
        _WARNED.clear()


# --------------------------------------------------------------------------
# The daily wall. A 429 that says the free allowance for the day is gone is not
# the weather: it is a fact about the account until midnight UTC. The chain used
# to keep asking - 52 of one run's 68 calls were the same daily-quota 429, 26 to
# each Cloudflare model - so four minutes of a five-minute job went on learning
# what the first answer had already said.
#
# In memory, like the budget: a redeploy forgets it, and the provider's own 429 is
# the backstop when it does.
# --------------------------------------------------------------------------

_RETIRED: dict[str, float] = {}
_RETIRED_LOCK = threading.Lock()

# What "the day is gone" looks like, as opposed to "slow down". Cloudflare says
# "used up your daily free allocation of 10,000 neurons"; Gemini names a
# `...PerDay...` quota. A per-minute limit says "per minute" or "retry in 12s" and
# keeps its place in the chain, because it is the one that recovers.
_DAILY_QUOTA = re.compile(
    r"daily free allocation|used up your daily|per[-_ ]?day|daily (quota|limit)|"
    r"quota[-_ ]?exceeded|neurons",
    re.IGNORECASE,
)


def is_daily_quota(exc: "LLMHTTPError") -> bool:
    """A 429 that will still be true tomorrow morning."""
    if exc.status != 429:
        return False
    return bool(_DAILY_QUOTA.search(f"{exc} {exc.provider_status or ''}"))


def _retirement_key(entry: ModelEntry, exc: "LLMHTTPError") -> str:
    """How far the wall reaches.

    Cloudflare's allowance is per account - its message is about 10,000 neurons,
    not about one model - so both of its models are finished for the day. Gemini's
    free tier is metered per model, so only the model that said so steps out.
    """
    text = f"{exc} {exc.provider_status or ''}"
    if re.search(r"neurons|daily free allocation", text, re.IGNORECASE):
        return entry.provider
    return entry.label


def _next_reset() -> float:
    """Midnight UTC, when the free allowance is renewed."""
    now = datetime.now(timezone.utc)
    return (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    ).timestamp()


def retire(entry: ModelEntry, exc: "LLMHTTPError") -> str:
    """Take a model, or its whole provider, out of the chain until the reset."""
    key = _retirement_key(entry, exc)
    with _RETIRED_LOCK:
        _RETIRED[key] = _next_reset()
    return key


def retired_until(key: str) -> float | None:
    with _RETIRED_LOCK:
        until = _RETIRED.get(key)
        if until is None:
            return None
        if time.time() >= until:
            _RETIRED.pop(key, None)
            return None
        return until


def is_retired(entry: ModelEntry) -> bool:
    return retired_until(entry.provider) is not None or retired_until(entry.label) is not None


def reset_retired() -> None:
    """For tests, and for an operator who knows the allowance was renewed."""
    with _RETIRED_LOCK:
        _RETIRED.clear()


def _neurons(data: dict) -> int:
    """What the provider says the call cost, when it says anything."""
    for path in (("usage", "neurons"), ("usage", "neuron_count"), ("neurons",),
                 ("result", "neurons"), ("usage", "total_neurons")):
        node: object = data
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, (int, float)) and node > 0:
            return int(node)
    return 0


# Per context, not per process. A module global is shared by every job in the
# worker, so one job finishing wipes another job's deadline and the second one
# runs unbounded. That race only shows up when two jobs overlap, which is exactly
# when a stuck job is being watched.
_DEADLINE: ContextVar[float | None] = ContextVar("booklet_deadline", default=None)
_DEADLINE_SECONDS: ContextVar[int] = ContextVar("booklet_deadline_seconds", default=0)


def describe_chain() -> str:
    """The resolved chain, as one line: the proof that the config took.

    Every question about "did the extra apply" is answered here rather than by
    inference from a timeout that came back at the wrong number.
    """
    try:
        entries = _entries()
    except LLMError as exc:
        return f"misconfigured: {exc}"
    return " ".join(
        f"{e.label}(max_tokens={e.max_tokens or 'caller'},timeout={e.timeout_s}s,"
        f"neurons~{e.est_neurons})"
        for e in entries
    )


def start_deadline(seconds: int = 1200) -> None:
    """Bound the whole chain, not just each request."""
    _DEADLINE.set(time.time() + max(30, int(seconds)))
    _DEADLINE_SECONDS.set(int(seconds))
    _log(f"chain={describe_chain()} deadline={int(seconds)}s")


def clear_deadline() -> None:
    _DEADLINE.set(None)
    _DEADLINE_SECONDS.set(0)


def remaining() -> float | None:
    deadline = _DEADLINE.get()
    return None if deadline is None else deadline - time.time()


def _sleep_within_deadline(seconds: float) -> None:
    """Back off, but never past the budget.

    A retry sleep is invisible in a stage column and it is exactly the kind of
    wait a deadline checked between calls cannot see. The wait is capped by what
    is left, and a wait with nothing left is no wait at all.
    """
    left = remaining()
    if left is not None and left <= 1:
        return
    time.sleep(seconds if left is None else min(seconds, max(0.0, left - 1)))


def _log(line: str) -> None:
    """One line per model call, to stdout, because a hung call leaves no trace."""
    print(f"[llm] {line}", flush=True)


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


def _answer_text(data: dict, entry: ModelEntry) -> tuple[str, str | None]:
    """The text of the answer, or an error that says which kind of nothing it was."""
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(
            f"unexpected provider shape from {entry.label}: {json.dumps(data)[:400]}"
        ) from exc
    choices = data.get("choices") or [{}]
    finish = (choices[0] or {}).get("finish_reason")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        # Not an HTTP error, and the trap the chain has to catch: a model that
        # spent its output tokens thinking answers 200 with an empty string, and
        # a chain that only watches status codes ships a blank chapter.
        raise LLMHTTPError(
            f"{entry.label} returned an empty answer "
            f"(finish_reason={choices[0].get('finish_reason')!r})",
            status=0,
            retry_same=False,
        )
    return content, finish


def _call(entry: ModelEntry, system: str, messages: list[dict], *, json_mode: bool,
          temperature: float, max_tokens: int, timeout: int) -> tuple[str, str | None]:
    url = f"{entry.base.rstrip('/')}/chat/completions"
    payload: dict = {
        "model": entry.model,
        "messages": ([{"role": "system", "content": system}] if system else []) + messages,
        "temperature": temperature,
        # the model's own number when it has one, the caller's when it does
        "max_tokens": entry.max_tokens or max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    # configured knobs in two layers: the deployment's, then the model's own,
    # because the model's own is a measured fact and the deployment's is a guess
    payload.update(extra_body())
    payload.update(entry.extra_body)
    headers = {"authorization": f"Bearer {entry.key}"} if entry.key else {}
    started = time.time()
    data = _post(url, payload, headers, timeout)
    choices = data.get("choices") or [{}]
    finish = (choices[0] or {}).get("finish_reason")
    _log(f"model={entry.label} finish_reason={finish} max_tokens={payload['max_tokens']} "
         f"elapsed_call={time.time() - started:.1f}s socket_timeout={timeout}s")
    spent = _neurons(data) or (entry.est_neurons if entry.provider == "cloudflare" else 0)
    _add_neurons(spent, model=entry.label)
    return _answer_text(data, entry)


JSON_REPAIR_PROMPT = (
    "الجواب اللي فوق مش JSON صالح: {error}\n"
    "رجّع نفس المحتوى JSON صالح بس، من غير أي كلام قبله أو بعده، "
    "ومن غير ما تزوّد أو تنقص حاجة."
)


def _repair_messages(messages: list[dict], answer: str, exc: Exception) -> list[dict]:
    """The same model's own answer, with the parse error, asking for valid JSON.

    Cheaper than paying another model for the whole chapter, and a different
    question from a plain retry: a second identical call repeats the same
    mistake, while the error and its own text give it something to correct.
    """
    return list(messages) + [
        {"role": "assistant", "content": answer[:8000]},
        {"role": "user", "content": JSON_REPAIR_PROMPT.format(error=str(exc)[:300])},
    ]


def complete(
    prompt: str,
    *,
    system: str = "",
    json_mode: bool = True,
    temperature: float = 0.2,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: int = DEFAULT_TIMEOUT_S,
    retries: int = 1,
    parse: Callable[[str], Any] | None = None,
) -> Any:
    """One completion, down the configured chain.

    A retryable failure (429, 5xx, a timeout, an empty answer) moves to the next
    model. A fault in the request or the key stops the chain, because every later
    model would fail the same way. The error that comes out names every attempt,
    so a 503 reads as "gemini-3.8-flash 503 UNAVAILABLE" and not as a broken
    prompt.

    `parse` is the second half of the same rule: an answer that cannot be parsed
    is not an answer. Left outside the loop it is worse than an empty answer,
    because the whole chain has already been paid for by the time anyone looks at
    the text. Order: repair once with the same model, then the next model, then
    fail with the attempts list.
    """
    entries = [e for e in _entries() if e.usable]
    if not entries:
        raise LLMNotConfigured(
            "no LLM provider configured: set FINAL_LLM_MODELS and the provider's key"
        )
    budget_guard()
    # A model that told us its day is over does not get asked again: the chain is
    # re-read on every call, and the answer cannot have changed since.
    retired = [e.label for e in entries if is_retired(e)]
    if retired:
        _log(f"skipping models whose daily quota is spent: {', '.join(retired)}")
    entries = [e for e in entries if not is_retired(e)]
    if not entries:
        raise LLMBudgetExhausted(BUDGET_SPENT_AR)
    messages = [{"role": "user", "content": prompt}]
    attempts: list[str] = []
    last: Exception | None = None
    for entry in entries:
        if is_retired(entry):
            # a model retired by an earlier rung of this same loop: the account's
            # allowance does not come back inside one chapter
            attempts.append(f"{entry.label} daily quota spent")
            continue
        msgs = list(messages)
        repairs_left = 1 if parse is not None else 0
        attempt = 0
        while attempt <= retries:
            left = remaining()
            if left is not None and left <= 5:
                break
            per_call_cap = entry.timeout_s or timeout
            per_call = per_call_cap if left is None else int(
                min(per_call_cap, max(10, left))
            )
            try:
                # A socket timeout is per read, not per call: a provider that
                # drips bytes resets it and a job sits in `writing` forever. The
                # call runs in a thread we stop waiting for, so the deadline is a
                # wall and not a hope.
                _log(f"model={entry.label} attempt={attempt + 1} "
                     f"profile(max_tokens={entry.max_tokens or 'caller'},"
                     f"timeout_s={entry.timeout_s}s) per_call={per_call}s sending")
                pool = ThreadPoolExecutor(max_workers=1)
                future = pool.submit(
                    _call,
                    entry,
                    system,
                    msgs,
                    json_mode=json_mode,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=per_call,
                )
                started = time.time()
                try:
                    answer, finish = future.result(timeout=per_call + 5)
                    _record(model=entry.label, attempt=attempt + 1, per_call=per_call,
                            result="ok", elapsed=round(time.time() - started, 1),
                            finish_reason=finish, neurons=neurons_spent())
                    _log(f"model={entry.label} attempt={attempt + 1} timeout={per_call}s "
                         f"result=ok elapsed={time.time() - started:.1f}s "
                         f"neurons={neurons_spent()}")
                except FutureTimeout as exc:
                    # Do not wait for it: the point of the deadline is that the
                    # job stops waiting. One abandoned thread is cheaper than a
                    # student watching a spinner.
                    pool.shutdown(wait=False)
                    _record(model=entry.label, attempt=attempt + 1, per_call=per_call,
                            result="timeout", elapsed=round(time.time() - started, 1))
                    _log(f"model={entry.label} attempt={attempt + 1} timeout={per_call}s "
                         f"result=TIMEOUT elapsed={time.time() - started:.1f}s")
                    raise LLMHTTPError(
                        f"{entry.label} did not answer in {per_call}s",
                        status=0,
                        # a minute spent is not the weather: the next model has
                        # the rest of the budget, and spending it on the same
                        # slow model is how a chapter runs out of time twice
                        retry_same=False,
                    ) from exc
                pool.shutdown(wait=False)
                if parse is None:
                    _USED_MODEL.set(entry.label)
                    return answer
                try:
                    parsed = parse(answer)
                except LLMError as exc:
                    last = exc
                    if repairs_left:
                        # one repair with the same model, then the next model
                        repairs_left -= 1
                        _log(f"model={entry.label} attempt={attempt + 1} "
                             f"result=unparseable {str(exc)[:160]} -> repairing once")
                        msgs = _repair_messages(msgs, answer, exc)
                        continue
                    _record(model=entry.label, attempt=attempt + 1, per_call=per_call,
                            result="unparseable", error=str(exc)[:300])
                    attempts.append(
                        f"{entry.label} {exc} | it wrote: {answer[:240]!r}"
                    )
                    _log(f"model={entry.label} attempt={attempt + 1} "
                         f"result=unparseable after repair {str(exc)[:160]}")
                    break
                _USED_MODEL.set(entry.label)
                return parsed
            except LLMBudgetExhausted:
                raise
            except LLMHTTPError as exc:
                last = exc
                if is_daily_quota(exc):
                    # Not the weather: no retry, no backoff, straight to the next
                    # model, and this one is out until the allowance resets.
                    key = retire(entry, exc)
                    _record(model=entry.label, attempt=attempt + 1, per_call=per_call,
                            result="quota", status=exc.status, error=str(exc)[:300])
                    _log(f"model={entry.label} daily quota spent: retiring {key} "
                         f"until 00:00 UTC")
                    attempts.append(f"{entry.label} daily quota spent")
                    break
                # the reason travels with the model name into the job row: a
                # bare "0" tells an operator nothing about what went wrong
                reason = "empty answer" if not exc.retry_same else exc.provider_status
                label = f"{entry.label} {exc.status} {reason}".strip()
                _log(f"model={entry.label} attempt={attempt + 1} result=error "
                     f"status={exc.status} {exc.provider_status} {str(exc)[:160]}")
                _record(model=entry.label, attempt=attempt + 1, per_call=per_call,
                        result="error", status=exc.status, reason=reason,
                        error=str(exc)[:300])
                if label not in attempts:
                    attempts.append(label)
                if not exc.retryable:
                    raise LLMHTTPError(
                        "؛ ".join(attempts) + f" | {exc}",
                        status=exc.status,
                        provider_status=exc.provider_status,
                    ) from exc
                if not exc.retry_same:
                    # an empty answer is the model, not the weather: move on
                    break
                if attempt < retries:
                    _sleep_within_deadline(2 * (attempt + 1))
            except LLMError as exc:
                last = exc
                attempts.append(f"{entry.label} {exc}")
                if attempt < retries:
                    _sleep_within_deadline(2 * (attempt + 1))
            attempt += 1
    spent = _DEADLINE_SECONDS.get()
    used = f"{spent}s" if spent else "no deadline"
    raise LLMError(f"every model in the chain failed ({used}): " + "؛ ".join(attempts)) from last


def used_model() -> str:
    """The model that answered the last call in this context."""
    return _USED_MODEL.get()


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
        # the line and column are what makes a bad answer diagnosable, and the
        # text itself is what makes it fixable
        raise LLMError(
            f"invalid JSON at line {exc.lineno} col {exc.colno}: {exc.msg} | "
            f"it wrote: {text[start:start + 300]!r}"
        ) from exc


def complete_json(prompt: str, **kwargs) -> dict:
    return complete(prompt, parse=_loads, **kwargs)


def complete_json_with_model(prompt: str, **kwargs) -> tuple[dict, str]:
    """The answer and the model that gave it, so a chapter records its author."""
    return complete(prompt, parse=_loads, **kwargs), used_model()
