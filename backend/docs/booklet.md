# المذكرة: من كتاب مرفوع إلى PDF

A student uploads a book, says what he wants, and gets a study booklet: Arabic,
navy and orange, an index with the book's real page numbers, and per chapter an
explanation, worked examples, comparison tables and questions with their answers
and pages.

This file is for the people running it. It says what the pipeline does, what the
API looks like, what the deploy has to provide, and — at the end, in plain words
— what has not been proven yet.

---

## 1. The chain

Six steps, each a separate prompt with one job, and the order is the design:

| step | module | what it does | needs a model |
|---|---|---|---|
| extract | `backend/ingest` | book text, chapters, sections, pages. Already shipped and measured. | no |
| spine | `final_engine/booklet_agent.py` | the book's chapters and page ranges, in order, from the extracted headings. No call, no cost. | no |
| plan | `booklet_prompts.py` → `PLAN_PROMPT`, `final_engine/booklet_plan.py` | per chapter: the thesis, the topics in **teaching** order, importance, prerequisites, a page budget, and what the book cannot support | yes |
| understand | `final_engine/booklet_prompts.py` → `UNDERSTAND_PROMPT` | per chapter: the ideas, the terms, the dependencies, what is likely examined | yes |
| brief | `final_engine/booklet_spec.py` | what the student asked for, normalised; carried verbatim into every later prompt | no |
| write | `booklet_prompts.py` → `WRITE_PROMPT` | the chapter itself: intro, sections with explanation, worked examples, tables, points, definitions, questions | yes |
| verify | `final_engine/booklet_verify.py` | every page reference, quotation and figure checked against the book; failures go back as a repair, never out the door | no |

The plan is what turns a list of information into a lesson. Without it the
writer follows the book's page order, which is the difference between a booklet
and a dump. `booklet_plan.problems()` then checks the written chapter against the
plan: every `core` topic produced a section, every page reference falls inside
the chapter, and any topic in `unanswerable[]` is said out loud instead of
invented. "Do not drop important ideas" stops being a judgement and becomes a
structural check. A planner that fails falls back to a plan built from the
understand step, marked `source: "fallback"`, so a provider hiccup costs the
ordering and never the chapter.

Teaching and simplification share one call per section: the writer returns
`explain_simple` and `explain_deep` together, and a separate repair call fires
only when the schema fails or readability fails. Six calls per chapter instead of
ten, which on a free tier is the difference between two chapters a day and three.

`final_engine/booklet_agent.py` runs that chain per chapter, because a 1000-page
book does not fit in a context window and a model asked to summarise a book it
cannot see writes a plausible book instead. A chapter that cannot pass
verification after its repair is **dropped and named** in
`model.verification.dropped`, not shipped with a claim the book does not carry.

`final_engine/llm.py` is the provider seam. One transport (OpenAI's
chat-completions shape), one chain of `provider:model` entries, and no vendor in
the code:

```
FINAL_LLM_MODELS=cloudflare:@cf/zai-org/glm-4.7-flash,cloudflare:@cf/qwen/qwen3.8-27b,gemini:gemini-3.5-flash-lite,gemini:gemini-3.8-flash
FINAL_LLM_BASE_URL_CLOUDFLARE=https://api.cloudflare.com/client/v4/accounts/<account>/ai/v1
FINAL_LLM_API_KEY_CLOUDFLARE=<the key, from the vault>
FINAL_LLM_API_KEY_GEMINI=<the key, from the vault>
```

**The knobs are per model, not per chain**, because the facts are per model and
they are measured. `MODEL_PROFILES` in `llm.py` carries them, and the numbers decide the order:
**glm-4.7-flash is primary** - a chapter's three sections in 33s, `finish_reason:
"stop"`, 114 neurons, no reasoning knob. **qwen3.8-27b is second, the quality
option**: 1,254 neurons to truncate at 1.5 sections, three empty answers at 526
each, and its reasoning alone runs 6,000-7,700 characters before the answer
starts, so it gets 180s and not 90. glm finished a chapter in 33s at 3,500 output
tokens and returned an empty string below 2,600. `FINAL_LLM_MODEL_EXTRA` (JSON keyed by model id) overrides any of it
without a deploy. `FINAL_LLM_EXTRA` still applies to the whole chain and is
merged first, so a model's own measured fact wins over a deployment guess.

The chain falls through on 429, 5xx, a timeout, **and an empty answer**. The last
one is not an HTTP error and it is the trap: a reasoning model that spends its
output budget thinking answers 200 with `content: ""`, and a chain that only
watches status codes ships a blank chapter.

**Neurons are money.** Cloudflare bills the free allowance in neurons and reports
what each call spent; the client counts them as it goes (`NEURONS_PER_CHAPTER =
400`, `DAILY_NEURON_BUDGET = 10000`, reset 00:00 UTC). At 70% it logs a warning
and keeps working; at 90% it refuses to start more work and the job fails with a
sentence a student can read rather than dying halfway through a chapter. The
count lives in the process: **a redeploy forgets it**, and the provider's own 429
is the backstop when it does. A durable counter would be a table and a migration;
it is not in yet.

With no usable entry, `configured()` is `False`, the API refuses the request, and
nothing falls back to writing without a model.

## 2. The API

```
POST /v1/library/documents/{document_id}/booklet                 -> 202 BookletJobOut
GET  /v1/library/documents/{document_id}/booklet?chapter=3       -> 200 BookletJobOut
GET  /v1/library/documents/{document_id}/booklet/chapter?chapter=3 -> 200 JSON
GET  /v1/library/documents/{document_id}/booklet/pdf?chapter=3   -> 200 application/pdf
```

The PDF is the export and print artifact. The chapter route is the reading
surface: the same structured chapter the engine stores, with every page as a
number beside the document id, so a tap can open the book where the claim came
from. It is a separate route rather than a field on the status poll because the
poll is hit every few seconds while a job runs and the chapter is the whole
document.

`chapter` is how the product is actually used: a student opens the chapter he is
studying and pays for that one. Omit it and the job is the whole book. The two
are separate rows, and each caches the other: a whole-book job takes any chapter
that already exists instead of writing it again, and a finished whole-book job
leaves a row per chapter behind, so asking for one later is a lookup.

Request body on `POST`, all optional:

```json
{
  "regenerate": false,
  "chapter": 3,
  "brief": {
    "goal": "مذكرة مراجعة تشرح الفصل وتختبره",
    "pages": 0,
    "depth": "medium",
    "register": "فصحى مبسطة",
    "questions_per_chapter": 15,
    "question_types": ["short", "mcq"],
    "emphasis": ["الإقفال"],
    "skip": [],
    "exam_focus": false
  },
  "chapters_en": {"1": "The Role of Accounting in Society"}
}
```

Response:

```json
{
  "id": "…", "document_id": "…",
  "chapter": 3,
  "status": "queued | running | done | failed",
  "stage": "queued | reading | building | writing | rendering | storing | done",
  "progress_pct": 0,
  "pages": null, "byte_size": null, "error": null,
  "download_url": null,
  "reused": false,
  "created_at": "…", "updated_at": "…"
}
```

`download_url` is `null` until there is a PDF to fetch, so a button never links
to a 404. `stage` and `progress_pct` move together while the worker writes.

Errors:

| case | status | message |
|---|---|---|
| book still being ingested | 409 | «الكتاب لسه بيتجهّز…» |
| ingest failed | 409 | «تجهيز الكتاب فشل…» |
| no readable text | 409 | «الكتاب مافيهوش نص كفاية…» |
| no model configured | 503 | «توليد المذكرة محتاج موديل… المشكلة عندنا مش عندك.» |
| PDF asked for while building | 409 | «المذكرة لسه بتتعمل…» |

**Twice is once.** `booklet_jobs` is unique on `(document_id, chapter_n)`, as
two partial indexes because Postgres treats NULLs as distinct: a second POST
returns the same row with `reused: true`. A failed job is retried in place;
`regenerate: true` rebuilds a finished one and the new PDF replaces the old
pointer. One booklet per document per chapter, always the latest.

**A booklet resumes.** Each finished chapter is written into
`booklet_jobs.result.chapters` as it is produced, and the next attempt skips
chapters already there. On a free tier that runs out of requests mid-book, the
work done is not paid for twice.

## 3. The default brief is the product

Most students will never open the brief. What they get when they say nothing is
the shape he already approved: an index page with the book's real page numbers,
then per chapter a lead box that says what the chapter answers, sections with
real explanation in the book's own terms, a worked example per idea, a
comparison table where the book draws a distinction, then key points,
definitions, and questions at the end with their answers and pages.

`pages: 0` means "size it from the book": six pages a chapter, clamped to
24–80. Fifteen questions a chapter. The brief is the refinement on top of that,
never the thing that makes the booklet thin.

## 3b. Readability is a rule, not an opinion

`MAX_MEAN_SENTENCE = 18` words and `MAX_UNDEFINED_TERMS = 4` per section, both in
`final_engine/booklet_verify.py`. A section over either, or a schema failure,
comes back as a `readability` failure with the measured number in the message and
goes through the same repair loop as an invented page. The measurements are
recorded on the chapter under `checked.readability`, so two runs can be compared.
Nothing about it is a model call: the same chapter has to produce the same
booklet twice, and a repair that fires differently on two runs is a bug that
looks like variety.

## 3c. The renderer

WeasyPrint by default (`FINAL_BOOKLET_ENGINE=weasyprint`, or `chrome` to roll
back). Measured on the same HTML: a three-page chapter costs **87 MB** peak and
2.6 s in WeasyPrint against **1680 MB** and 2.1 s in a headless Chrome; a fifty
page book costs **172 MB** and 9.6 s against 1757 MB and 3.2 s. The deploy is a
512 MB container, so the browser does not fit and the speed difference does not
matter under chapter-on-demand.

Two layout rules came out of making both engines agree, and both are load-bearing:

- **No multi-column CSS.** Chrome fragments a columned block across pages,
  WeasyPrint collapses it to one column, so the same model produced two different
  booklets. A pane is now one table row whose right cell holds the first half of
  the items and whose left cell holds the second half: column-wise reading order,
  identical in both engines.
- **No mostly-empty page.** `to_pdf_balanced()` renders, measures every page's
  fill, and re-renders with the slack turned into leading between blocks. On the
  fifty page book: minimum fill 77%, median 97%, no page under 70%. A page that
  is still short after that is short on content, and the answer is the six-page
  chapter shape, not padding paper.

## 4. What the deploy lane must provide

Hand this list over verbatim. Every item was checked against the install that
renders the booklet, not recalled.

1. **The pango stack, for WeasyPrint.** WeasyPrint loads these by soname at
   import (`weasyprint/text/ffi.py`), so these are the ones that must exist:
   `libpango-1.0.so.0`, `libpangoft2-1.0.so.0`, `libharfbuzz.so.0`,
   `libfontconfig.so.1`, `libgobject-2.0.so.0`. `libharfbuzz-subset.so.0` and
   `libharfbuzz-vector.so.0` are optional in 70.0 and warn when missing.
   ```
   apt-get update && apt-get install -y --no-install-recommends \
     libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
     libfontconfig1 libfreetype6 libfribidi0 libthai0 libffi8 \
    && rm -rf /var/lib/apt/lists/*
   pip install "weasyprint==70.0"
   ```
   `libfribidi0` is the bidi engine; without it Arabic comes out in logical order
   and reads backwards. `pymupdf` stays in the image too: the worker counts PDF
   pages with it and `to_pdf_balanced()` measures page fill with it.
2. **The fonts travel with the code.** `backend/final_engine/fonts/` holds
   `Cairo.ttf`, `Amiri-Regular.ttf`, `Amiri-Bold.ttf` (1.4 MB, OFL). They load
   through `base_url` set to the package directory, so no `fc-cache` step and no
   system Arabic font is required. `FINAL_BOOKLET_FONTS` overrides the directory.
   `fonts-dejavu-core` is optional, only for the generic `serif`/`sans-serif`
   fallback if a packaged font were ever missing.
3. **Environment variables** (`env_prefix="FINAL_"`, so the setting
   `booklet_worker_inline` is `FINAL_BOOKLET_WORKER_INLINE`)
   ```
   FINAL_LLM_MODELS=cloudflare:@cf/zai-org/glm-4.7-flash,gemini:gemini-3.5-flash-lite
   FINAL_LLM_API_KEY_CLOUDFLARE=<the key, from the vault>
   FINAL_LLM_API_KEY_GEMINI=<the key, from the vault>
   FINAL_BOOKLET_ENGINE=weasyprint          # or chrome to roll back
   FINAL_BOOKLET_WORKER_INLINE=true         # no separate worker process needed
   FINAL_STORAGE_BACKEND=postgres           # blob_bytes: the PDF survives a redeploy
   ```
   The default storage backend is `local`, which on Render is ephemeral disk: the
   booklet would work until the next deploy and then 404. `postgres` is the
   setting that makes "stored in Postgres" true.
4. **The queue.** With `FINAL_BOOKLET_WORKER_INLINE=true` the web process drains
   it in a daemon thread. Otherwise a separate process does:
   ```
   python -m app.jobs.booklet_worker --loop
   ```
   Two processes are safe (`claim()` uses `FOR UPDATE SKIP LOCKED`) but not
   faster: one CPU, one booklet at a time. The worker holds **no database session
   across a model call**: it reads what the build needs and closes, thinks with no
   connection checked out, then opens a fresh session to write. Every write also
   sets a 15s `statement_timeout`, so a connection the pooler closed while a model
   was thinking fails loudly in seconds instead of hanging for minutes.
5. **The migration**
   ```
   alembic upgrade head     # adds booklet_jobs (0010) and its RLS policies
   ```
   Not yet applied anywhere. This is the first thing to run.
6. **Memory.** A chapter is three to six pages: 87 MB peak to render. The worker
   holds one chapter's text at a time, not the book's, so the 512 MB container has
   room. Rendering the whole book in one job is not the shape and is not supported.

## 5. What has not been proven

Written here on purpose, so that no one describes a first booklet as good before
a person has read one.

- **The model path has never run.** There is no key yet. The prompts have not
  been sent to a real model, the token budgets (`CHAPTER_CHAR_BUDGET`,
  `max_tokens`) are estimates, and the Arabic quality of the writing is unproven.
- **Cost and latency are unknown.** No measurement exists for a real chapter, so
  no estimate for a whole book is honest yet.
- **Migration 0010 has never been applied** to a database. Its SQL and its RLS
  policies are unexercised.
- **The neuron count is per process.** It resets on a redeploy, so the daily
  guard is a good citizen, not a hard limit. The provider's 429 is the backstop.
- **The free tier may not fit a whole book.** Google no longer publishes the
  per-model free requests-per-day for text models; AI Studio's dashboard shows
  the live number, and third-party measurements report figures as low as 20 a
  day for some models. One booklet is roughly two requests per chapter, so a
  16-chapter book is ~35 requests. Check the dashboard before promising a
  student a full booklet on a free key; the resume path exists for exactly this.
- **What the verifier does not catch.** It checks pages, quotations, figures,
  emptiness, duplicates and question counts. It cannot tell whether an
  explanation is *good*, whether a question tests understanding rather than
  recall, or whether a definition is the book's emphasis rather than its
  footnote. A person reading one chapter is still the only test of that.

## 6. Running it

With a key:

```
python3 scripts/booklet_smoke.py --segments out/amgs.json --chapter 1 \
    --student "أحمد عمار" --out /tmp/one-chapter.pdf
```

Without a key it prints what is missing and exits 2, so a CI step that runs it
early fails loudly instead of skipping.

Tests that need neither a database nor a model:

```
pytest tests/test_booklet_pipeline.py
```

## The folio is the ink, not the label

Two different questions were being answered by one field:

- **Where am I in this file?** A page label answers that, and a declared label is
  better than scraping glyph positions.
- **What does this page say at the bottom?** Only the ink answers that.

The booklet prints Arabic-Indic folios (`number_pages` stamps them). Decimal page
labels were added for the reader's bar, and they made the app print the same
number twice in two scripts — «صفحة 3 من 7» beside «المطبوع: 3» — because the app
prints the label, not the page. **The improvement introduced the defect.**

PDF has no Arabic-Indic numbering style, so the only faithful label is a UTF-16BE
text string, and the readers we can test return it undecoded (`<FEFF0662>` rather
than «٢»). Mojibake on every page is worse than the repetition, so **the composed
PDF declares no labels at all**: the folio is the ink, and the Info dictionary
carries the chapter, tier and page range.

**The folio script is a property of the document, not of the reader.** The app
must never rewrite what the page says; the generator must print it right.

And when checking a rendered digit: «٢» in Cairo is a top bar with a descending
stroke, which at 400dpi looks like a broken corner. **Read Arabic numerals from
the text layer or a neighbour, never by eye.**
