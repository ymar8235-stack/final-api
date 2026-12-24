# Provider capacity: buckets, resets and the daily wall

A free tier is an allowance attached to something, and that something is what runs
out. `final_engine/llm.py` models it as a **bucket**:

| Provider | What the allowance belongs to | Comes back at |
| --- | --- | --- |
| Cloudflare Workers AI | the account, shared by every Cloudflare model | 00:00 UTC |
| Gemini | the project, per model | midnight Pacific (08:00 UTC in winter) |
| Groq | the organisation, per model | 00:00 UTC |
| Cerebras | the organisation, per model | continuous (no daily reset) |
| OpenRouter | the account, per model | 00:00 UTC |
| Mistral | the organisation, per model | monthly |

`QUOTA_SCOPE` and `RESET_DEFAULT` carry that table; `FINAL_LLM_DAILY_RESET_<PROV>`
(`utc`, `pacific`, `monthly`, `none`) overrides one row without a deploy.

**A 429 that says the day is spent retires its bucket until that provider's own
reset**, not until a single global midnight: Gemini resets eight hours after UTC
midnight, so a UTC-shaped retirement resumes too early and buys a second round of
429s. A 429 that says this minute is busy cools the bucket for its `retry-after`
and leaves the day alone. `x-ratelimit-remaining-requests: 0` retires the bucket
*before* the 429 arrives. A rejected key (401/403) retires the key for every model
it serves, and the chain moves to the next key or provider instead of failing the
booklet.

**A second key is a second allowance.** `FINAL_LLM_API_KEYS_<PROV>` takes a comma
separated list; each key is its own bucket, labelled `...#2` so an operator can
tell two projects apart and the key never reaches a log or a job row.

**Record the measured limit and the client stops one call short:**

```
FINAL_LLM_DAILY_REQUESTS_GROQ=100
FINAL_LLM_DAILY_REQUESTS_GEMINI=300
FINAL_LLM_STATE_PATH=/tmp/final-llm-quota.json   # optional: survive a restart
```

Read those numbers from each provider's own console after signup; a number from a
blog is wrong within a week. `llm.capacity()` (printed at worker boot as
`[llm] capacity: ...`) turns them into calls and booklets left today and counts
buckets with no recorded limit as unknown rather than guessing.

**Every call now records what the provider charged**, in the per-call record the
job row already stores: `prompt_tokens`, `completion_tokens`, `total_tokens` beside
`model`, `elapsed` and `neurons`. That is the measurement the capacity question
needs, and it arrives with the job instead of in a dashboard nobody opened.

When every bucket is spent, `complete()` raises `LLMBudgetExhausted` with one
Arabic sentence and `reset_at` instead of a list of provider errors.

## What this does not solve

Tokens per day bind before requests per day on most free tiers. A 9-chapter
booklet is roughly 200-250k tokens, which is a whole model's daily allowance on
more than one provider. Two levers, both outside this file:

1. **Share a generated chapter between students who uploaded the same file.**
   `segments`, `document_pages` and `content_nodes` are already keyed by
   `blob_id`, so extraction is paid once per file; generation is not. A chapter
   cache keyed on `(blob_id, chapter_n, brief fingerprint)` turns a class's thirty
   generations into one.
2. **Measure before optimising the prompts.** The section call is already scoped
   to its topic's pages; the whole-chapter calls (`UNDERSTAND`, the planner) are
   where the tokens go, and the numbers now travel with the job.
