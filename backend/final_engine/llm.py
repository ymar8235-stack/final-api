"""One model call, any provider.

The booklet is written by a model, and the model must be swappable: the free
tiers change, the best model changes, and a chain that names one vendor in code
is a chain that has to be edited on the night the quota runs out. So nothing in
this package is written against a vendor's SDK. It reads settings and speaks the
one shape they all speak:

    FINAL_LLM_MODELS           ordered chain: `provider:model,provider:model,...`
    FINAL_LLM_API_KEY_<PROV>   the key for one provider
    FINAL_LLM_API_KEYS_<PROV>  several keys for one provider, comma separated: each
                               one is its own daily bucket, so a second project is
                               a second allowance and not a second deployment
    FINAL_LLM_API_KEY          the key for everything else
    FINAL_LLM_BASE_URL_<PROV>  the endpoint for one provider
    FINAL_LLM_BASE_URL         the endpoint, when the chain is one provider
    FINAL_LLM_PROVIDER         the provider of an entry written without a prefix
    FINAL_LLM_EXTRA            JSON object merged into every request body
    FINAL_LLM_MODEL_EXTRA      JSON object of per-model overrides, keyed by model
    FINAL_LLM_DAILY_REQUESTS_<PROV>  the measured daily request allowance of one
                               provider (from its own console, not a blog): the
                               client stops before the last call instead of
                               spending it on a 429
    FINAL_LLM_DAILY_RESET_<PROV>     `utc`, `pacific`, `monthly` or `none` when the
                               provider resets its daily allowance somewhere other
                               than the default table below
    FINAL_LLM_STATE_PATH       where the quota state is kept across restarts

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
work it cannot finish. The count lives in this process and in a small state file:
a redeploy forgets it, and the provider's own 429 is the backstop when it does.

**A free tier is a bucket, not a model.** The allowance that runs out belongs to
whatever the provider scopes it to: one Cloudflare account shares its ten thousand
neurons across every Cloudflare model, while Gemini, Groq and Cerebras count per
project per model. So the chain retires a *bucket* - the thing that owns the
quota - and every rung that shares that bucket goes quiet with it. Retiring a rung
instead is what made one empty Cloudflare account cost fifty-two dead calls.

The bucket also knows *when* it comes back, and the providers do not agree on
that: Cloudflare resets at 00:00 UTC, Gemini resets at midnight Pacific (08:00
UTC), and Cerebras replenishes continuously rather than resetting at all. A
single "retry after midnight" would send Gemini back eight hours early and buy a
second round of 429s, which is the bug this exists to end.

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
from zoneinfo import ZoneInfo

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "cloudflare": "@cf/qwen/qwen3.8-27b",
    "openai": "gpt-4.1-mini",
    "openrouter": "google/gemini-2.5-flash",
    "groq": "llama-3.3-70b-versatile",
    "cerebras": "gpt-oss-120b",
    "mistral": "mistral-small-latest",
    "together": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
    "ollama": "qwen3:8b",
}

# The default base URL per provider, and every one of them is the same protocol.
# Cloudflare's is per account, so it is built from the account id rather than
# written here; FINAL_LLM_BASE_URL_CLOUDFLARE overrides it outright.
#
# Only endpoints that were read off the provider's own documentation are listed.
# GitHub Models is deliberately absent: the service was retired on 30 July 2026
# (docs.github.com/github-models), so a rung pointing at it would fail every call
# and read like a broken prompt.
DEFAULT_BASE = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "cloudflare": "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "together": "https://api.together.xyz/v1",
    "sambanova": "https://api.sambanova.ai/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "ollama": "http://127.0.0.1:11434/v1",
}

# What a provider's daily allowance belongs to. Cloudflare bills one account for
# every model it serves, so its bucket is the account: both Cloudflare rungs go
# quiet together. Gemini, Groq and Cerebras count per project per model, so one
# spent model does not take the rest of that account with it.
QUOTA_SCOPE = {
    "cloudflare": "account",
    "gemini": "model",
    "groq": "model",
    "cerebras": "model",
    "mistral": "model",
    "openrouter": "model",
    "together": "model",
    "openai": "model",
    "sambanova": "model",
    "nvidia": "model",
    "ollama": "account",
}

# When a spent daily allowance comes back. Read off each provider's own
# documentation; FINAL_LLM_DAILY_RESET_<PROV> overrides any of it without a
# deploy, because a provider changing its reset hour must not need a code change.
#   utc      midnight UTC (Cloudflare, Groq, OpenRouter)
#   pacific  midnight Pacific, which is 08:00 UTC - Gemini's RPD reset
#   monthly  the first of next month, UTC (a monthly allowance, not a daily one)
#   none     no daily reset at all: a "daily" 429 there is really a continuous
#            bucket, so it is retried in an hour instead of being written off
RESET_DEFAULT = {
    "cloudflare": "utc",
    "gemini": "pacific",
    "groq": "utc",
    "openrouter": "utc",
    "mistral": "monthly",
    "cerebras": "none",
    "openai": "monthly",
    "together": "monthly",
    "sambanova": "none",
    "nvidia": "none",
    "ollama": "none",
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
# The student's own day, so «بكرة» means tomorrow where he is, not tomorrow in UTC.
try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("Africa/Cairo")
except Exception:  # pragma: no cover - a stripped image without tzdata
    LOCAL_TZ = timezone.utc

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
    """Every bucket is spent or retired. Carries the student's sentence.

    `reset_at` is the moment the soonest bucket comes back, so a caller can tell
    a student *when* rather than only *no*.
    """

    def __init__(self, message: str, *, reset_at: datetime | None = None,
                 buckets: list[dict] | None = None):
        super().__init__(message)
        self.reset_at = reset_at
        self.buckets = buckets or []


class LLMHTTPError(LLMError):
    """A provider answered with a status. The status decides whether to retry.

    429 and 5xx are the free tier being busy: try the next model. 400 is this
    request being wrong: every later model fails the same way. 401 and 403 are
    this key being wrong, which is a dead rung and not a dead run when another
    key or provider can still answer.
    """

    def __init__(self, message: str, *, status: int, provider_status: str = "",
                 retry_same: bool = True, headers: dict | None = None,
                 detail: str = ""):
        super().__init__(message)
        self.status = status
        self.provider_status = provider_status
        # An empty answer is the model, not the weather: asking the same model
        # again is a minute of the deadline spent to learn nothing.
        self.retry_same = retry_same
        # Lower-cased response headers and the provider's own error body: the
        # only two places a 429 says whether it is today's allowance or this
        # minute's burst.
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        self.detail = detail or ""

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
    # Which of the provider's keys this rung uses, from 1. It is in the label so
    # an operator can tell two projects apart, and it is never the key itself:
    # the label is stored in the job row and printed to the log.
    key_index: int = 1
    keys_for_provider: int = 1

    @property
    def label(self) -> str:
        base = f"{self.provider}:{self.model}" if self.provider else self.model
        return f"{base}#{self.key_index}" if self.keys_for_provider > 1 else base

    @property
    def bucket(self) -> str:
        """The thing that owns the quota, not the thing that spends it."""
        if QUOTA_SCOPE.get(self.provider, "model") == "account":
            return f"{self.provider}/{self.key_index}"
        return f"{self.provider}/{self.key_index}/{self.model}"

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


def _keys_for(provider: str) -> list[str]:
    """Every key this provider can be called with, in the order given.

    A second project is a second daily allowance, and on a free tier that is the
    cheapest capacity there is: no new provider, no new model, no new code. The
    single-key spelling keeps working, so nothing that is deployed today changes.
    """
    many = _provider_env("FINAL_LLM_API_KEYS", provider)
    if many:
        keys = [k.strip() for k in many.replace("\n", ",").split(",") if k.strip()]
        if keys:
            return keys
    single = _key_for(provider)
    return [single] if single else []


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
    """The chain, resolved: provider, endpoint, key and per-model knobs.

    One chain entry with several keys expands into one rung per key, so a second
    project is walked by the same loop that walks a second provider. The keys of
    one model stay adjacent: a chapter should move to the same model under
    another allowance before it moves to a weaker model.
    """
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
        keys = _keys_for(provider) or ([""] if provider == "ollama" else [])
        for index, key in enumerate(keys, start=1):
            out.append(
                ModelEntry(
                    provider=provider,
                    model=model,
                    base=_base_for(provider, single=single),
                    key=key,
                    max_tokens=int(profile.get("max_tokens") or 0),
                    timeout_s=int(profile.get("timeout_s") or DEFAULT_TIMEOUT_S),
                    extra_body=dict(profile.get("extra_body") or {}),
                    est_neurons=int(profile.get("est_neurons") or 0),
                    key_index=index,
                    keys_for_provider=len(keys),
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

# A model call is where the minutes go, so the heartbeat belongs here and not in
# each stage that makes one: a beat per stage is a list somebody has to remember
# to extend, and the stage nobody remembered (reading, before the work looks like
# work) is the one that got its job killed. The worker registers a function that
# touches its row; every call and every attempt through the provider ladder fires
# it, and a stage that never thought about heartbeats inherits one anyway.
# A plain module global, not a ContextVar. A ContextVar does not propagate into a
# bare ThreadPoolExecutor worker - `asyncio.to_thread` copies the context and
# `copy_context().run(...)` copies it, but `pool.submit` does not - so a beat read
# from a section thread would silently find the default and do nothing, forever,
# with no traceback. That is exactly the six minutes of silence this replaced.
# The process runs one booklet at a time; there is nothing per-request to scope.
_HEARTBEAT = None
_HEARTBEAT_LOCK = threading.Lock()


def set_heartbeat(fn) -> None:
    global _HEARTBEAT
    with _HEARTBEAT_LOCK:
        _HEARTBEAT = fn


def clear_heartbeat() -> None:
    global _HEARTBEAT
    with _HEARTBEAT_LOCK:
        _HEARTBEAT = None


def _beat() -> None:
    fn = _HEARTBEAT
    if fn is None:
        return
    try:
        fn()
    except Exception:  # a heartbeat that dies must not cost the call
        pass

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
    # The capacity line at boot is the answer to "can this deployment carry a
    # class today", printed where an operator will see it and not buried in a
    # route nobody opens until something is already broken.
    print(f"[llm] capacity: {describe_capacity()}", flush=True)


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
    """Refuse to start work nothing can pay for.

    Called before a chapter starts and before every call: a budget that only
    refuses after the money is spent is a report, not a guard. It refuses only
    when *every* bucket is spent or retired - Cloudflare's neurons running out is
    not a reason to stop a chapter Gemini can still write, which is exactly the
    mistake a single-provider guard makes once a chain has two providers.
    """
    entries = [e for e in _entries() if e.usable]
    if not entries:
        # nothing configured: the neuron count is the only allowance there is, and
        # spending it all is still a reason not to start
        if DAILY_NEURON_BUDGET > 0 and neurons_spent() >= _STOP_AT * DAILY_NEURON_BUDGET:
            raise LLMBudgetExhausted(BUDGET_SPENT_AR)
        return
    live = [e for e in entries if not _retired(e)]
    if live:
        return
    raise LLMBudgetExhausted(
        _exhausted_sentence(entries),
        reset_at=_soonest_reset(entries),
        buckets=_bucket_rows(entries),
    )


def reset_budget() -> None:
    """For tests, and for an operator who knows the allowance was raised."""
    with _SPENT_LOCK:
        _SPENT.clear()
        _WARNED.clear()
    reset_quota_state()


def _usage(data: dict) -> dict:
    """Token counts as the provider reports them, in whichever spelling it uses."""
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    def pick(*names) -> int:
        for name in names:
            value = usage.get(name)
            if isinstance(value, (int, float)) and value >= 0:
                return int(value)
        return 0
    prompt = pick("prompt_tokens", "input_tokens")
    completion = pick("completion_tokens", "output_tokens")
    if not (prompt or completion):
        return {}
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion}


# --------------------------------------------------------------------------
# The names the worker and the earlier tests call. The wall itself is modelled as
# buckets further down (a bucket is the thing that owns an allowance: an account,
# or a project and a model); these are thin, so nothing had to be renamed to get
# the fix and a stale caller cannot quietly get the old behaviour back.
# --------------------------------------------------------------------------

# What "the day is gone" looks like, as opposed to "slow down".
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


def retire(entry: ModelEntry, exc: "LLMHTTPError") -> str:
    """Retire what this failure retires, and name it.

    Names the provider when the allowance belongs to the account (Cloudflare's
    10,000 neurons) and the model when it belongs to the project and model
    (Gemini, Groq, Cerebras), which is the same unit the bucket uses.
    """
    _on_failure(entry, exc)
    return entry.provider if QUOTA_SCOPE.get(entry.provider) == "account" else entry.label


def retired_until(key: str) -> float | None:
    """When this bucket comes back, or None. `key` is a bucket id."""
    _load_state()
    with _BUCKET_LOCK:
        state = _BUCKETS.get(key)
        if state is None or state.retired_until <= time.time():
            return None
        return state.retired_until


def is_retired(entry: ModelEntry) -> bool:
    """Is the day gone for this entry? A short cooldown is not a day.

    The distinction matters to callers that want to tell a student to come back
    tomorrow: a 12-second burst limit must not read as an empty allowance.
    """
    until = retired_until(entry.bucket)
    return until is not None and until - time.time() > _COOLDOWN_MAX


def reset_retired() -> None:
    """For tests, and for an operator who knows the allowance was renewed."""
    reset_quota_state()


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


# --------------------------------------------------------------------------
# The buckets. A free tier is an allowance attached to something - an account, a
# project, a project-and-model - and that something is what runs out. Retiring a
# rung instead of the bucket is how one empty Cloudflare account cost fifty-two
# dead calls: both Cloudflare models stayed in the chain after the account was
# spent, and every later call asked a door that was already shut.
# --------------------------------------------------------------------------

# What a booklet costs in calls, for turning a request allowance into a number of
# booklets. Measured on a real 9-chapter booklet: 20-35 calls, extraction first.
CALLS_PER_BOOKLET = 25

# A retirement longer than this is "the day is gone"; anything shorter is a burst
# cooling down. `is_retired()` answers the first question only, because it is the
# one a student is told about.
_COOLDOWN_MAX = 300


@dataclass
class _BucketState:
    requests: int = 0
    period: str = ""
    retired_until: float = 0.0
    reason: str = ""


_BUCKETS: dict[str, _BucketState] = {}
# Keys the provider refused, by `provider/index`: a rejected key is dead for every
# model it is used with, and the quota buckets cannot express that because they
# are scoped per model.
_DEAD_KEYS: dict[str, float] = {}
_BUCKET_LOCK = threading.RLock()
_BUCKETS_LOADED = False


def _state_path() -> str:
    """Where the quota state is kept, when the deployment asks for it.

    Unset means in memory only: one process, one worker, nothing to keep. Set it
    and a restart inside the same container no longer forgets which buckets are
    spent - which is the difference between a redeploy costing one 429 per bucket
    and costing a full round of them.
    """
    return _env("FINAL_LLM_STATE_PATH")


def _reset_rule(provider: str) -> str:
    return (_provider_env("FINAL_LLM_DAILY_RESET", provider).lower()
            or RESET_DEFAULT.get(provider, "none"))


def _next_reset(provider: str, now: datetime | None = None) -> datetime:
    """When this provider's daily allowance comes back.

    The providers do not agree, and pretending they do is the bug: Cloudflare is
    00:00 UTC, Gemini is midnight Pacific (08:00 UTC), and a provider with no
    daily reset at all gets an hour rather than a promise about tomorrow.
    """
    now = now or datetime.now(timezone.utc)
    rule = _reset_rule(provider)
    if rule == "pacific":
        local = now.astimezone(ZoneInfo("America/Los_Angeles"))
        nxt = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return nxt.astimezone(timezone.utc)
    if rule == "utc":
        return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if rule == "monthly":
        first = (now.replace(day=1) + timedelta(days=32)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0)
        return first
    return now + timedelta(hours=1)


def _period(provider: str, now: datetime | None = None) -> str:
    """The name of the quota window we are in: it changes when the allowance does."""
    now = now or datetime.now(timezone.utc)
    rule = _reset_rule(provider)
    if rule == "pacific":
        return now.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
    if rule == "utc":
        return now.date().isoformat()
    if rule == "monthly":
        return f"{now.year}-{now.month:02d}"
    return now.strftime("%Y-%m-%dT%H")


def _request_limit(entry: ModelEntry) -> int:
    """The measured daily request allowance of this provider, when it is set.

    Read off the provider's own console after signup and put in the environment:
    the point is to stop one call short of the 429 instead of spending the last
    call to learn what the console already said.
    """
    raw = _provider_env("FINAL_LLM_DAILY_REQUESTS", entry.provider)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _load_state() -> None:
    global _BUCKETS_LOADED
    if _BUCKETS_LOADED:
        return
    _BUCKETS_LOADED = True
    path = _state_path()
    if not path:
        return
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return
    for name, row in (raw.get("buckets") or {}).items():
        if not isinstance(row, dict):
            continue
        try:
            _BUCKETS[name] = _BucketState(
                requests=int(row.get("requests") or 0),
                period=str(row.get("period") or ""),
                retired_until=float(row.get("retired_until") or 0.0),
                reason=str(row.get("reason") or ""),
            )
        except (TypeError, ValueError):
            continue
    for name, stamp in (raw.get("dead_keys") or {}).items():
        try:
            _DEAD_KEYS[name] = float(stamp)
        except (TypeError, ValueError):
            continue


def _save_state() -> None:
    """Best effort: a read-only disk must not stop a chapter."""
    path = _state_path()
    if not path:
        return
    try:
        with _BUCKET_LOCK:
            payload = {
                "saved_at": datetime.now(timezone.utc).isoformat(),
                "buckets": {
                    name: {
                        "requests": state.requests,
                        "period": state.period,
                        "retired_until": state.retired_until,
                        "reason": state.reason,
                    }
                    for name, state in _BUCKETS.items()
                },
                "dead_keys": dict(_DEAD_KEYS),
            }
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp, path)
    except OSError:
        pass


def reset_quota_state() -> None:
    """For tests, and for an operator who knows a bucket was raised."""
    global _BUCKETS_LOADED
    with _BUCKET_LOCK:
        _BUCKETS.clear()
        _DEAD_KEYS.clear()
    _BUCKETS_LOADED = False
    path = _state_path()
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def _state_for(entry: ModelEntry) -> _BucketState:
    _load_state()
    with _BUCKET_LOCK:
        state = _BUCKETS.setdefault(entry.bucket, _BucketState())
        period = _period(entry.provider)
        if state.period != period:
            state.period = period
            state.requests = 0
            # a retirement belongs to the window it was set in; once the window
            # has turned over the bucket is new again
            if state.retired_until and state.retired_until <= time.time() + 60:
                state.retired_until = 0.0
                state.reason = ""
        return state


def _retire(entry: ModelEntry, until: datetime, reason: str) -> None:
    state = _state_for(entry)
    stamp = until.timestamp()
    with _BUCKET_LOCK:
        if stamp <= state.retired_until:
            return
        state.retired_until = stamp
        state.reason = reason
    _save_state()
    _log(f"bucket {entry.bucket} retired until {until.astimezone(timezone.utc):%Y-%m-%dT%H:%MZ} "
         f"({reason})")


def _cool(entry: ModelEntry, seconds: float, reason: str) -> None:
    state = _state_for(entry)
    until = datetime.now(timezone.utc) + timedelta(seconds=max(5.0, seconds))
    with _BUCKET_LOCK:
        if until.timestamp() <= state.retired_until:
            return
        state.retired_until = until.timestamp()
        state.reason = reason
    _save_state()
    _log(f"bucket {entry.bucket} cooling {int(seconds)}s ({reason})")


def _count_request(entry: ModelEntry) -> None:
    state = _state_for(entry)
    with _BUCKET_LOCK:
        state.requests += 1
    _save_state()


def _retire_key(entry: ModelEntry, reason: str) -> None:
    name = f"{entry.provider}/{entry.key_index}"
    until = _next_reset(entry.provider)
    with _BUCKET_LOCK:
        if until.timestamp() <= _DEAD_KEYS.get(name, 0.0):
            return
        _DEAD_KEYS[name] = until.timestamp()
    _save_state()
    _log(f"key {name} retired until {until.astimezone(timezone.utc):%Y-%m-%dT%H:%MZ} ({reason})")


def _retired(entry: ModelEntry) -> bool:
    """Is this bucket shut, and if it just shut, say why once."""
    _load_state()
    if _DEAD_KEYS.get(f"{entry.provider}/{entry.key_index}", 0.0) > time.time():
        return True
    if entry.provider == "cloudflare" and DAILY_NEURON_BUDGET > 0:
        # neurons are this account's money, so they retire this bucket and no other
        if neurons_spent() >= _STOP_AT * DAILY_NEURON_BUDGET:
            return True
    state = _state_for(entry)
    if state.retired_until > time.time():
        return True
    limit = _request_limit(entry)
    if limit and state.requests >= limit:
        _retire(entry, _next_reset(entry.provider), f"configured limit {limit}")
        return True
    return False


def _duration(raw: str) -> float | None:
    """`2m59.56s`, `45s`, `1h2m` -> seconds. Groq and OpenRouter both use it."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    match = re.fullmatch(r"(?:\d+h)?(?:\d+m)?[\d.]+s", text)
    if not match:
        return None
    total = 0.0
    for value, unit in re.findall(r"([\d.]+)([hms])", text):
        total += float(value) * {"h": 3600.0, "m": 60.0, "s": 1.0}[unit]
    return total


def _retry_after(headers: dict) -> float | None:
    for name in ("retry-after", "x-ratelimit-reset", "x-ratelimit-reset-requests"):
        raw = headers.get(name)
        if not raw:
            continue
        if name == "x-ratelimit-reset":
            # OpenRouter sends an epoch; milliseconds when it is that large
            try:
                stamp = float(raw)
            except ValueError:
                continue
            if stamp > 1e11:
                stamp /= 1000.0
            return max(0.0, stamp - time.time())
        seconds = _duration(raw)
        if seconds is not None:
            return seconds
    return None


# What a 429 says about itself. The words are the provider's own: Google's
# `quotaId` ends in `PerDayPerProjectPerModel`, Groq and OpenRouter write
# "per day", Cerebras writes "per minute". A 429 that says the day is spent is a
# different fact from one that says this second is busy, and treating them alike
# is what turns one empty account into fifty-two dead calls.
_DAILY_MARKERS = (
    "per day", "per-day", "perday", "daily", "rpd", "tpd", "requests per day",
    "tokens per day", "free-models-per-day", "day limit", "days limit",
)
_SHORT_MARKERS = (
    "per minute", "per-minute", "perminute", "rpm", "tpm", "per second",
    "per-second", "rate limit", "too many requests", "burst", "tokens per minute",
)


def _classify(exc: LLMHTTPError) -> tuple[str, float]:
    """('daily' | 'short', seconds to wait)."""
    # the provider's own words: the body when we have it, and the message itself
    # when the error was raised by hand or by a transport that kept no body
    text = f"{exc.detail or exc} {exc.provider_status}".lower()
    headers = exc.headers
    retry = _retry_after(headers)
    if headers.get("x-ratelimit-remaining-requests") == "0":
        # Groq's header is always the day's request allowance
        return "daily", 0.0
    if any(marker in text for marker in _DAILY_MARKERS):
        return "daily", 0.0
    if retry is not None and retry > 900:
        # asking us to come back in more than fifteen minutes is a day, whatever
        # word it used
        return "daily", 0.0
    if retry is not None:
        return "short", min(retry, 900.0)
    return "short", 60.0


def _on_failure(entry: ModelEntry, exc: LLMHTTPError) -> None:
    """Record what this failure means for the bucket, not only for this call."""
    text = f"{exc.detail} {exc.provider_status}".lower()
    if exc.status == 429 or exc.status == 402 or (exc.status == 403 and "quota" in text):
        kind, wait = _classify(exc)
        reason = f"{exc.status} {exc.provider_status or ('daily quota' if kind == 'daily' else 'rate limit')}"
        if kind == "daily":
            _retire(entry, _next_reset(entry.provider), reason)
        else:
            _cool(entry, wait, reason)
    elif exc.status in (401, 403):
        # A key the provider will not accept is dead for every model it is used
        # with, so it retires the key and not just this model's bucket. It must
        # not read as a dead run when another key or provider can still answer.
        _retire_key(entry, f"{exc.status} key rejected")


def _soonest_reset(entries: list[ModelEntry]) -> datetime | None:
    stamps = [_state_for(e).retired_until for e in entries]
    future = [s for s in stamps if s > time.time()]
    if not future:
        return None
    return datetime.fromtimestamp(min(future), tz=timezone.utc)


def _bucket_rows(entries: list[ModelEntry]) -> list[dict]:
    seen: dict[str, dict] = {}
    for entry in entries:
        state = _state_for(entry)
        row = seen.get(entry.bucket)
        if row is None:
            seen[entry.bucket] = {
                "bucket": entry.bucket,
                "provider": entry.provider,
                "models": [entry.model],
                "keys": entry.keys_for_provider,
                "requests": state.requests,
                "limit": _request_limit(entry),
                "retired_until": (datetime.fromtimestamp(state.retired_until, tz=timezone.utc).isoformat()
                                  if state.retired_until > time.time() else None),
                "reason": state.reason,
            }
        elif entry.model not in row["models"]:
            row["models"].append(entry.model)
    return list(seen.values())


def capacity(calls_per_booklet: int = CALLS_PER_BOOKLET) -> dict:
    """What is left today, in calls and in booklets.

    Only the buckets whose allowance was recorded in the environment can be
    counted: a provider whose limit nobody wrote down is listed as unknown rather
    than guessed at, because a made-up number here becomes a promise to a student.
    """
    entries = [e for e in _entries() if e.usable]
    rows = _bucket_rows(entries)
    calls_left = 0
    unknown = 0
    for row in rows:
        if row["retired_until"]:
            continue
        if row["limit"]:
            calls_left += max(0, row["limit"] - row["requests"])
        else:
            unknown += 1
    return {
        "buckets": rows,
        "calls_left_known": calls_left,
        "buckets_without_limit": unknown,
        "calls_per_booklet": calls_per_booklet,
        "booklets_left_known": round(calls_left / max(1, calls_per_booklet), 1),
        "reset_at": (_soonest_reset(entries).isoformat() if _soonest_reset(entries) else None),
    }


def describe_capacity() -> str:
    report = capacity()
    parts = []
    for row in report["buckets"]:
        limit = row["limit"] or "?"
        state = f"retired->{row['retired_until'][11:16]}Z" if row["retired_until"] else "live"
        parts.append(f"{row['bucket']}[{row['requests']}/{limit} {state}]")
    return (f"{' '.join(parts) or 'no buckets'} | known calls left {report['calls_left_known']} "
            f"= {report['booklets_left_known']} booklets; {report['buckets_without_limit']} "
            f"bucket(s) with no recorded limit")


def _exhausted_sentence(entries: list[ModelEntry]) -> str:
    """What the student reads when every bucket is spent.

    The rule is his own day, not a window of hours. A fixed six-hour threshold
    told a student at nine in the evening «تقدر تبدأ تاني بعد ٣٥٩ دقيقة» when the
    honest sentence was «جرّب تاني بكرة الصبح»: the wait crossed midnight in his
    timezone. If the bucket comes back on a later local day the sentence says
    tomorrow; if it comes back today, it says how long.
    """
    reset = _soonest_reset(entries)
    if reset is None:
        return BUDGET_SPENT_AR
    now = datetime.now(timezone.utc)
    local_day = now.astimezone(LOCAL_TZ).date()
    if reset.astimezone(LOCAL_TZ).date() > local_day:
        return BUDGET_SPENT_AR
    minutes = int((reset - now).total_seconds() // 60)
    return ("المزوّدين المجانيين مشغولين دلوقتي، والمذكرة تقدر تبدأ تاني بعد "
            f"{max(1, minutes)} دقيقة.")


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


def _post(url: str, payload: dict, headers: dict, timeout: int) -> tuple[dict, dict]:
    """The answer and its response headers.

    The headers are not decoration: `x-ratelimit-remaining-requests: 0` is a
    provider telling us the day is spent *before* the 429 arrives, and
    `retry-after` is how long a burst lasts. Throwing them away is how a chain
    ends up learning the same fact fifty-two times.
    """
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("content-type", "application/json")
    for name, value in headers.items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), dict(response.headers or {})
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        raise LLMHTTPError(
            f"{exc.code} from provider: {detail}",
            status=exc.code,
            provider_status=_provider_status(detail),
            headers=dict(exc.headers or {}),
            detail=detail,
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
          temperature: float, max_tokens: int, timeout: int
          ) -> tuple[str, str | None, dict]:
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
    _count_request(entry)
    data, response_headers = _post(url, payload, headers, timeout)
    # the provider sometimes says the day is done in a header before it says it
    # in a 429: believe it the first time
    if str(response_headers.get("x-ratelimit-remaining-requests") or "").strip() == "0":
        _retire(entry, _next_reset(entry.provider), "0 requests left today (header)")
    choices = data.get("choices") or [{}]
    finish = (choices[0] or {}).get("finish_reason")
    _log(f"model={entry.label} finish_reason={finish} max_tokens={payload['max_tokens']} "
         f"elapsed_call={time.time() - started:.1f}s socket_timeout={timeout}s")
    spent = _neurons(data) or (entry.est_neurons if entry.provider == "cloudflare" else 0)
    _add_neurons(spent, model=entry.label)
    # What the provider says the call cost in tokens, not what we guessed it
    # would cost. This is the number that decides whether a class fits in a free
    # tier, and it belongs in the job's call log where it can be read later
    # instead of in a dashboard nobody opened.
    return _answer_text(data, entry) + (_usage(data),)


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
    # A bucket that told us its day is over - or that is cooling after a burst -
    # is not asked again: the chain is re-read on every call, and the answer
    # cannot have changed since.
    spent = [e.label for e in entries if _retired(e)]
    if spent:
        _log(f"skipping buckets that are spent or cooling: {', '.join(spent)}")
    if not any(not _retired(e) for e in entries):
        raise LLMBudgetExhausted(
            _exhausted_sentence(entries),
            reset_at=_soonest_reset(entries),
            buckets=_bucket_rows(entries),
        )
    messages = [{"role": "user", "content": prompt}]
    attempts: list[str] = []
    last: Exception | None = None
    for entry in entries:
        if _retired(entry):
            # The whole point: a bucket that said the day is spent is not asked
            # again. Before this, an empty Cloudflare account cost fifty-two
            # dead calls in one chapter, each one a socket round trip.
            if f"{entry.label} retired" not in attempts:
                attempts.append(f"{entry.label} retired")
            continue
        msgs = list(messages)
        repairs_left = 1 if parse is not None else 0
        attempt = 0
        while attempt <= retries:
            left = remaining()
            if left is not None and left <= 5:
                break
            _beat()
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
                    answer, finish, usage = future.result(timeout=per_call + 5)
                    _record(model=entry.label, attempt=attempt + 1, per_call=per_call,
                            result="ok", elapsed=round(time.time() - started, 1),
                            finish_reason=finish, neurons=neurons_spent(), **usage)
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
                _on_failure(entry, exc)
                if exc.status in (400, 404, 422):
                    # this request or this model id is wrong: every later rung
                    # fails the same way, so the chain stops here
                    raise LLMHTTPError(
                        "؛ ".join(attempts) + f" | {exc}",
                        status=exc.status,
                        provider_status=exc.provider_status,
                    ) from exc
                if exc.status in (401, 403):
                    # a dead key is a dead key for every model it serves, not a
                    # dead run - but only if another key or provider is still open
                    if not any(
                        not _retired(e) for e in entries
                        if (e.provider, e.key_index) != (entry.provider, entry.key_index)
                    ):
                        raise LLMHTTPError(
                            "؛ ".join(attempts) + f" | {exc}",
                            status=exc.status,
                            provider_status=exc.provider_status,
                        ) from exc
                    break
                if _retired(entry):
                    # the bucket behind this rung is gone for the day, or cooling:
                    # asking it again inside the same chapter is the fifty-two
                    # dead calls this exists to stop
                    break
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
    # Nothing answered. If the reason is that every bucket is spent, the caller
    # gets the student's sentence and the hour it comes back, not a list of
    # provider errors: the two need different words and different handling.
    if not any(not _retired(e) for e in entries):
        raise LLMBudgetExhausted(
            _exhausted_sentence(entries),
            reset_at=_soonest_reset(entries),
            buckets=_bucket_rows(entries),
        ) from last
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
