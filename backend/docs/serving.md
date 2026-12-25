# Serving a chapter: what costs time, and the one thing we are not building yet

Measured on the live service (`b752f98`), one URL, back to back, same chapter:

| request | time | bytes |
| --- | --- | --- |
| first open, cold instance | 48.32s | 871,400 |
| second open, immediately after | 9.70s | 871,400 |

So the 80-second open we chased was **cold start, not per-request work**. A warm
instance serves the same chapter in about ten seconds.

## What the warm request actually does

`GET /v1/library/books/{blob_id}/chapters/{n}.pdf` never serves a stored PDF,
because a PDF carries a name on the cover and a folio on every page. It composes:

1. `body()` — the chapter's pages, rendered **once per instance** and kept in a
   process-local dict keyed by `(blob, chapter, tier, prompt_version)`. A cache
   hit skips the render.
2. one cover page rendered **per reader** (`to_pdf_cover`), because it carries
   their name.
3. a merge of the two with pymupdf, the PDF's own metadata, and `tobytes()`.

**Caching the finished PDF would buy nothing**: every reader's file differs by
design. What is cacheable is the body, and it already is.

## The item we are deliberately not building

**Persist the rendered body bytes** (storage key derived from the same four
parts), so a restart does not have to re-render every chapter's body on its first
open. Today the cache is memory and per instance, so the first student after any
deploy or idle eviction pays the full body render - the 48 seconds.

**Trigger: when real students start using it.** Until then there are no readers to
lose, and this is real infrastructure: a write path, an eviction policy, and a
staleness rule for a prompt bump. Writing it now would be building for a load we
do not have.

Two smaller options if the trigger comes and this is too much: warm the instance
on a schedule (costs money we have said we will not spend), or keep the body cache
across a rolling deploy (narrows the window, does not close it).
