# Changelog

## 0.2.2 — say what was dropped

The engine excluded things silently, which meant the backend could not tell a
student that part of their book was not used. Now `Engine.doc_stats(doc_id)`
returns the load-time counters:

```json
{"document_id": "accounting1", "segments_in": 11879, "units": 852,
 "assembly": "block_id", "excluded_mirrored_segments": 123,
 "excluded_mirrored_units": 58, "dropped_empty_segments": 0}
```

- `excluded_mirrored_segments` - dropped before assembly (visual-order Arabic).
- `excluded_mirrored_units` - survived assembly but are never quoted as evidence.
- `dropped_empty_segments` - whitespace-only segments.
- `assembly` - which strategy ran: `block_id`, `geometry` or `off`.

Those are the only silent exclusions the engine performs. Everything else it
declines at answer time is reported in the answer object itself (`status:
refused`, `refusal.reason`, `refusal.unknown`, `refusal.nearest`), so a caller
never has to guess.

The mirror rule was also tightened from 3x to 2x frequency dominance after the
fixture showed a short mirrored line slipping through: on the accounting book it
now drops 123 segments instead of 71 and leaves 58 contaminated units instead of
82, with the same quality numbers (probes refused 1, right 23, wrong 0; eval 8/8,
refusals 2/2).


## 0.2.1 — honour the extractor's blocks

Ingest 0.1.4 reports `block_id` (PDF text block, Tesseract paragraph) and null
where it has no block structure. The engine now uses it:

- `assemble.build()` groups by `block_id` when any segment carries one, and falls
  back to geometry per run of null segments. Null is never read as
  "one paragraph per line".
- Blocks are atoms, not the final unit: a 15-word block is still a fragment, so
  consecutive blocks on a page are merged up to paragraph size
  (`merge_blocks`, target 80 words). Table units are never merged.
- `drop_reversed()` runs before assembly on the document's own vocabulary, so one
  mirrored line no longer makes its whole paragraph unquotable.

Measured on the same book, dense off, same probes and eval:

| input | units | probes | eval |
|---|---|---|---|
| 0.1.3 segments, geometry assembly (0.2.0) | 940 | refused 1, right 23, wrong 0 | 8/8, refusals 2/2 |
| 0.1.4 segments, `block_id` used raw, no merge | 2389 | refused 2, right 22, wrong 0 | 6/8, refusals 2/2 |
| 0.1.4 segments, `block_id` merged to paragraph size (0.2.1) | 916 | refused 1, right 23, wrong 0 | 8/8, refusals 2/2 |

So: it holds, it does not improve. Raw blocks are worse than paragraph-sized
evidence, which is the same lesson as 0.2.0 one level down.

Reversed text: the ingest lane's per-page fix cut the population from 174 of 4595
segments (3.8%) to 142 of 11879 (1.2%). After load-time filtering, 82 of 916
evidence units (9%) are still flagged and excluded from quoting, mostly clean
paragraphs with a mirrored row inside them, so the guard still earns its place.


## 0.2.0 — paragraph evidence, built on the consumer side

The ingest lane emits line-level segments on purpose: a line is what a crop can
point at. Measured on the accounting book, that granularity cost the assistant
dear when it was fed straight into the gates - median segment 2 words, 61% of
segments 2 words or fewer - and the product answered with fragments like «هو
استخدام» instead of evidence. So the assembly moved here, where the citation is
consumed.

- **`assemble.py`, on by default** (`Engine.open(..., assemble_segments=True,
  target_words=80)`): segments are grouped per page in reading order into
  paragraph-sized units; a unit never crosses a page; `table` and `table_row`
  stay atomic because a row is exactly what a code question wants to quote.
- **Narrow table prior** (`prefer_table`): only code-lookup questions (a number,
  `ح/401`, «رقم الحساب») get it, and only rows that carry the queried code and at
  least one Arabic word. Numeric soup from an unparsed table gets nothing.
- **Reversed-text guard**: a unit whose words appear in the document only when
  mirrored (visual-order Arabic from an extractor) is never quoted and never used
  as evidence. 174 of the book's segments were in that state.
- **Colloquial map no longer gates**: a term that came out of the dialect map
  («بستخدم» -> «استخدام») is soft. My translation must not be the reason a
  question is refused.

Numbers on the ingest lane's real segments for the same book, dense off, same
probes and eval (see INTEGRATION.md for the table): probes refused 4 -> 1, right
17 -> 23, wrong 3 -> 0; eval hit@1 6/8 -> 8/8, refusals 2/2. «حساب 401 اسمه إيه؟»
now answers from page 30 quoting the row «موردو المخزونات | 401».

Still open, deliberately: «امتى بستخدم ح/401؟» answers p97, not p30. A worked
example outranks the chart of accounts; that is a ranking problem, not
segmentation, and it is not solved here.


## 0.1.1 — contract fix at the boundary

**Bug (found in production on the first follow-up).** `nextstep` on a document
with no following section returned `status: "answered"` with an empty `citations`
array, which violates the schema's own rule (answered ⇒ at least one citation).
The backend correctly rejected it, and the student got a 500 for asking
«وبعدين؟».

**Fix.** `nextstep` with no next section now returns a refusal in the assistant's
own voice: «وصلنا لآخر حاجة في الكتاب عن «X»: مفيش قسم بعده يغطي الموضوع ده», with
the last page as `nearest`. Same class of bug closed in every other path that
could return text without a citation:

- `plan`: no chapter / no headings → refusal (`no_candidates`); citations now
  carry the segment's own text instead of an empty quote.
- `summary`: no chapter or no points → refusal (`no_candidates`).
- `quiz`: no usable definition → refusal (`no_candidates`).
- `compare`: neither side retrieved → refusal (`low_coverage`).
- `answer_question`: a boundary guard validates every citation (integer page ≥ 1,
  non-empty quote). If an answered result ever fails it, the result is converted
  to a refusal instead of being served. This is defence in depth: the paths above
  should make it unreachable.

**Two reason codes added to the enum**, because none of the existing five was
honest:

- `end_of_material` — the document is real and we were on the right page, there is
  simply no next section. This is not "no candidates" and not "low coverage".
- `no_citation` — the guard above fired. It should never appear in production;
  if it does, it means a new code path forgot to attach its evidence.

**Tests.** The fixture now covers the end-of-material case, and a table-driven
test walks define / howto / compare / summary / quiz / plan / nextstep / refusal
and asserts on every result: schema valid, and answered ⇒ ≥1 citation with a
page and a non-empty quote.
