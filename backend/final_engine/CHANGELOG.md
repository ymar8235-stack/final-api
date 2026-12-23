# Changelog

## 0.3.4 — wider measurement, and where the phrase gate got to

- Phrase-level containment added: the question's head word and at least one other
  question word must meet inside ONE clause of the quote, not be scattered across
  the page.
- Comparison header no longer explains itself.
- A second probe set was written to stop tuning against one list: 40 questions
  across chapters, 28 answerable and 12 that must not be answered (fiqh, insurance,
  IFRS 17, management accounting, physics, chemistry, history, SWOT).

Measured on the accounting book, ingest 0.1.4 segments, dense off:

| set | result |
|---|---|
| 24 colloquial probes | refused 1 (4%), right 23 (96%), wrong 0 |
| 40-question set, 28 answerable | refused 2 (7%), right 26 (93%), wrong 0 |
| 40-question set, 12 must-refuse | 10 correctly not answered, 2 answered |

The two that should have refused and did not:
- «إيه هي المشتقات المالية؟» -> p96
- «إيه هي التكاليف المعيارية في المحاسبة الإدارية؟» -> p143, p3

Both are the same class as «إزاي بيتقفل الحساب في آخر السنة؟»: the words exist on a
page, the meaning is elsewhere. Phrase containment narrowed the gap; it did not
close it. Two attempts that did not survive measurement and were reverted: making
every dialect-mapped word a required term (refusals 4% -> 29%, (b) still answered),
and requiring the head word exactly rather than fuzzily (same answer, more
refusals). Shipping the measured configuration instead of an unproven one.


## 0.3.3 — small fixes, one honest gap

- The comparison header no longer explains itself: «الكتاب بيقول إيه عن كل ناحية:»
  instead of the parenthesis about not editorialising. The locators prove it.
- Dialect verbs that map to a word the book actually uses («بيتقفل» -> «إقفال»)
  are now required terms, not soft ones, so a question about closing an account
  cannot be answered by a page that never mentions closing.
- Numbers unchanged from 0.3.2: probes refused 1, right 23, wrong 0; eval hit@1
  7/8, refusals 2/2.

**Still open, and it is the one that matters:** «إزاي بيتقفل الحساب في آخر السنة؟»
answers with two quotes from pages 134 and 104 (provisions and accruals), neither
of which says how an account is closed. The containment rule is lexical and
cannot tell "تسويات" from "إقفال"; a student would be misled. Next step is a
phrase-level requirement (the subject phrase must appear in the quote) rather
than the single head word.


## 0.3.2 — two pages are evidence, not doubt

`ambiguous` was a refusal, and it was the wrong call: two pages with the same
coverage are two real quotes, and showing both with their locators is the thing
this product does better than a search engine.

- When the best and second page carry the same evidence, the answer now returns
  **two evidence items**, each with its own locator and quote, rendered as two
  labelled lines. Each quote passes the same containment rule independently; if
  the second fails, the answer drops to one quote and answers normally.
- Comparison is built on the same rendering: each side is retrieved and quoted on
  its own, labelled with the side it belongs to, and a side with no clear text is
  named as such instead of being padded.
- `mode: "two_sides" | "single"` is reported in the engine's internal result so
  the reply can be rendered without guessing.

Measured on the accounting book, ingest 0.1.4 segments, dense off:

| version | probes (24) | eval (8 + 2 refusals) |
|---|---|---|
| 0.3.0 | refused 1, right 23, wrong 0 | hit@1 8/8, refusals 2/2 |
| 0.3.1 | refused 9, right 15, wrong 0 | hit@1 6/8, refusals 2/2 |
| 0.3.2 | refused 1, right 23, wrong 0 | hit@1 7/8, refusals 2/2 |

So the two-evidence change bought back 8 of the 9 refusals that precision-first
cost, and kept zero wrong answers. The one eval miss is an ambiguity case now
answered with two quotes instead of one, which the eval counts as a different
first page.

Arabic normalisation was verified, not added: «احصاء» matches «الإحصاء»,
«اهتلاك» matches «الإهتلاك», «ميزانيه» matches «الميزانية», «قيد المزدوج»
matches «القيد المزدوج» - diacritics and tatweel stripped, alef forms unified,
ى/ي unified, ta-marbuta unified, article stripped before comparison.

Known, not fixed: a comparison whose two sides live in the same table («المدين»
vs «الدائن») still quotes table layout text, because the row has no header to
carry. That is the files-lane header defect showing through, not a composition
choice.


## 0.3.1 — precision first

A confident quote about the wrong thing is worse than a refusal: the student
cannot tell it from a right one. This version makes the engine refuse rather than
guess, and pays for it in recall, measured.

- **The quote must carry the question, not just the page.** The chosen quote has
  to contain the question's rarest content word, and at least two of the
  question's content words when the question has two or more. A page that merely
  repeats one word no longer answers.
- **A tie is not an answer.** If the second-best page has the same coverage, the
  same definitional advantage and a lexical score within 95% of the best, the
  engine refuses with `ambiguous`.
- **Table rows carry their header.** A row is quoted as «column: value | column:
  value» from the row's own header, and a row that is only a header is never
  quoted at all.
- Source-reference words («الكتاب», «بيقولها», «عندك») are no longer treated as
  subject words; they were winning the head-term slot and sending the gate after
  the wrong thing.

Measured on the accounting book, ingest 0.1.4 segments, dense off:

| version | probes (24) | eval (8 + 2 refusals) |
|---|---|---|
| 0.3.0 | refused 1, right 23, wrong 0 | hit@1 8/8, refusals 2/2 |
| 0.3.1 | refused 9, right 15, wrong 0 | hit@1 6/8, refusals 2/2 |

That is the trade: 4% refused -> 38% refused, and still zero wrong answers. The
two eval misses are ambiguity refusals, not wrong pages.

**Unreadable copy rewritten** in words, with no confidence figures, no segment
counts and no jargon: a student should hear "this scan is too poor to read", not a
machine reporting 0.35.


## 0.3.0 — the third state: "I could not read this"

Until now the engine had two outcomes: an answer with citations, or a refusal
meaning "the book does not say this". A student whose book is a poor scan got the
second, concluded the app was wrong about their own book, and stopped trusting the
answers it gets right. That is now a separate state.

- `status: "unreadable"`, with an `unreadable` block (`scope: document | page`,
  `page`, `page_label`, `confidence`, `unreadable_segments`, `nearest`). It is
  never reported as `refused`, and the schema enforces the difference: refused
  carries a `refusal` object and no `unreadable`; unreadable carries an
  `unreadable` object and no `refusal`.
- Thresholds, from the ingest lane's own measurements (a real lithograph at mean
  OCR confidence 0.355 with 32 unreadable segments in 3 pages; a clean digital
  book at 0.99): a page below **0.60** mean confidence, or with **3+** unreadable
  segments, is not evidence; a document below **0.55** cannot carry answers at
  all. Between 0.60 and the document threshold, answers are given normally.
- Per-page quality comes from the `confidence` and `flags` the extractor already
  sends per segment, word-weighted per page; a merged evidence unit takes the
  **minimum** confidence of its lines, so one bad line cannot hide behind good
  neighbours.
- A refusal whose nearest pages are unreadable is converted into the unreadable
  state: the honest statement there is "I could not read it", not "it is not in
  your book".
- `Engine.doc_stats()` now also reports `mean_confidence` and
  `pages_below_threshold`, so the upload screen can warn before the first
  question.

Copy, in Egyptian Arabic, is in the package (assistant.py) and in INTEGRATION.md
for the UI lane. It names the page and the reading confidence, says what the
engine will not do (quote it, or claim the book lacks the answer), and asks for a
clearer copy.


## 0.2.3 — the answer is the answer

A student-visible answer ended with a note about the answer's own quotation
marks: «(الاقتباسات من الكتاب نفسه؛ الكلام اللي برّا الأقواس كلامي أنا.)». It read
like a debug line that leaked into the product, and the citation tiles already
say where each quote came from.

- Every meta line removed from the composed answer: the quotation-marks note, the
  "this is the book's wording" note, the "continuing the same topic" note, and the
  closing notes on summary, compare and plan replies. What remains in an answer
  is the locator, the quote, and - for a quiz - the instruction to the student.
- Quote boundaries made explicit: locator and quote sit on one line as
  «ص. 19 (الفصل الثالث): «…»», and nothing is appended after the closing
  guillemet on that line.
- A quote now starts where the asked term is introduced, instead of inheriting the
  tail of the previous paragraph («تعريف الرصيد: هو المبلغ المتبقي…» rather than
  «تكون في والعكس بالنسبة للصنف السابع…»).
- A second page is cited only when it carries a term the first page's quote does
  not, and never when that quote is a table of numbers.
- Locator no longer repeats itself: «ص. 19» instead of «ص. 19 من الكتاب (صفحة
  الملف 19)». A document id is never shown to a student as the book's name.
- The two remaining strings carrying a shadda («جرّب», «برّه») were rewritten
  without it: ر + shadda renders as a dot cluster at small sizes and was read as
  «بزّا». Not corruption in the source - the codepoints were ر U+0631 + shadda
  U+0651 - but it reads as a typo, so it is gone.

No change to retrieval, gates or the answer schema. Numbers after the change:
probes refused 1, right 23, wrong 0; eval hit@1 8/8, refusals 2/2.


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
