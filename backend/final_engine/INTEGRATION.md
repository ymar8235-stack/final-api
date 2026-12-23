# Integrating the Final engine

Arabic-first retrieval and cited answering over a student's own uploaded book.
Every academic sentence it returns carries a page and a verbatim quote; when it
cannot cite, it refuses and says which word or page defeated it.

## Install

    pip install -r requirements.txt            # numpy only
    pip install "final-engine[dense]"          # optional, see below

Zero paid APIs, zero accounts, zero keys. Nothing in this package calls a paid
service. If a future change needs one, it does not belong in this package.

Dense retrieval is an optional extra because it is heavy: `sentence-transformers`
pulls `torch` (CPU wheel ~200 MB), and the model `intfloat/multilingual-e5-small`
downloads ~471 MB on first run into the Hugging Face cache, then works offline.
No token is needed. Speech-to-text is **not** in this package: the caller sends a
transcript (faster-whisper `small`, ~484 MB, produced it in our prototype).

## Call it

    from final_engine import Engine, answer

    engine = Engine.open("/srv/final/data", ["accounting1"], dense=False,
                         doc_names={"accounting1": "مبادئ المحاسبة"})

    state = None
    r1 = answer("إيه تعريف الرصيد؟", "accounting1", state, engine=engine)
    state = r1["session_state"]                  # persist this, per conversation

    r2 = answer("وبعدين؟", "accounting1", state, engine=engine)
    assert r2["binding"]["label"]                 # «الرصيد» — what «ده» pointed to

`answer()` returns the object described by `schema.json`:

    status      "answered" | "refused"     (branch on this, never on Arabic text)
    text        the message to show, quotes inline with their page
    citations   [{page, page_label, heading, quote}]  — verbatim, per claim
    binding     {label, page, page_label} | null      — set on a follow-up
    intent      define|question|causal|howto|compare|summary|quiz|plan|nextstep|refused
    refusal     {reason, unknown[], nearest[]} | null
    session_state  opaque; store it and pass it back

## The evidence unit is a paragraph — the caller supplies lines

The ingest lane hands over line-level segments, because a line is what a crop can
point at. This engine answers from **paragraph-sized evidence units**, assembled
from those lines per page in reading order (`assemble.py`, on by default:
`Engine.open(..., assemble_segments=True, target_words=80)`). A unit never crosses
a page, and `table` / `table_row` segments stay atomic so a row can be quoted
whole.

Do not turn assembly off to "keep the raw segments". Fed line-level input
directly, on the same book and the same gates:

| input | probes (24 colloquial questions) | eval (8 answerable + 2 refusals) |
|---|---|---|
| line-level, no assembly (0.1.x behaviour) | refused 4, right 17, wrong 3 | hit@1 6/8, refusals 2/2 |
| paragraph assembly (0.2.0, ingest 0.1.3) | refused 1, right 23, wrong 0 | hit@1 8/8, refusals 2/2 |
| `block_id` used raw, no merging (ingest 0.1.4) | refused 2, right 22, wrong 0 | hit@1 6/8, refusals 2/2 |
| `block_id` merged to paragraph size (0.2.1) | refused 1, right 23, wrong 0 | hit@1 8/8, refusals 2/2 |

A median segment of 2 words is a line, and a line cannot carry a question or a
quotable sentence: with assembly off, the product answers «امتى بستخدم ح/401؟»
with the fragment «هو استخدام».

## Data layout

    <data_dir>/<doc_id>.segments.jsonl      one JSON object per line
    <data_dir>/<doc_id>_dense.npy           optional, only when dense=True

Required segment fields: `id`, `page` (1-based, inside the uploaded file),
`page_label` (string or null), `heading`, `text`. Optional but used when present:
`kind` (`paragraph`, `table`, `table_row`, …), `reading_order`, `n_words`. A
segment must never span two pages, otherwise a citation can point at the wrong
page.

`block_id` (from ingest >= 0.1.4) is used when present: it is the extractor's own
paragraph grouping, and the engine merges consecutive blocks up to paragraph size
rather than treating a 15-word block as a finished unit. When it is null the
engine falls back to geometry for that run - null is never read as "one paragraph
per line".

Two behaviours depend on `kind`, so pass it through: table rows and table
containers stay atomic during assembly, and code-lookup questions («حساب 401
اسمه إيه؟») get a narrow ranking prior for rows that carry the queried code and at
least one Arabic word. Units whose words appear in the document only when mirrored
(visual-order Arabic from an extractor) are never quoted.

`page_label` is the number printed on the page, supplied by the extraction lane.
The engine only consumes it. If the backend hands over a nested structure instead
of a per-page value, reject it rather than unwrapping it: the engine will not
guess a printed number, and a wrong page number is worse than a missing one.
When it is null, every citation reads «ص. 12 من ملف الكتاب» and the JSON says
`"page_label": null`. No offset arithmetic happens anywhere.

## Two evidence items

When two pages carry the same evidence, the answer is not a refusal and not a
coin-flip: it returns two citations, each with its own locator and quote, and the
reply renders them as two labelled lines. `mode` in the engine result says which
shape was used. Comparison uses the same rendering, one labelled side per quote.

## What an answer looks like

    ص. 19 (الفصل الثالث: الحساب): «تعريف الرصيد: هو المبلغ المتبقي في حساب ما بعد…»

One locator, one verbatim quote, one line, nothing after the closing guillemet.
The engine writes no commentary about its own quoting, no "this is the book's
wording" note, and no summary of what it just did: the citations already carry
that. If a caller wants a wrapper sentence, it belongs in the client, not here.

## Quality counters

`Engine.doc_stats(doc_id)` returns what the engine excluded while loading, so a
student-facing quality banner does not need to re-implement any detection:

| field | meaning | suggested Arabic |
|---|---|---|
| `segments_in` / `units` | raw segments in, paragraph units out | - |
| `assembly` | `block_id`, `geometry` or `off` | - |
| `excluded_mirrored_segments` | dropped before assembly: visual-order text | «أجزاء من الكتاب اتقريت بالمقلوب ومش مستخدمة» |
| `excluded_mirrored_units` | kept in the index, never quoted as evidence | «صفحات فيها سطور مقلوبة مش هقتبس منها» |
| `dropped_empty_segments` | whitespace-only segments | - |

These are the only silent exclusions. Every other decline is in the answer object
(`status: refused` with `refusal.reason`, `refusal.unknown`, `refusal.nearest`).

## The third state: unreadable

`status` is one of `answered`, `refused`, `unreadable`. The last two are different
statements and must never be merged in the UI:

| status | what it means | what the student should do |
|---|---|---|
| `refused` | the material does not answer this | ask differently, or another chapter |
| `unreadable` | the engine could not read the page or the book well enough to answer | upload a clearer copy or a photo of that page |

Thresholds, and why these numbers: the ingest lane measured a real old Arabic
lithograph at mean OCR confidence 0.355 with 32 unreadable segments across 3
pages, and this project's clean digital accounting book at 0.99 with none. So a
page below **0.60** mean confidence (or with **3 or more** unreadable segments) is
not evidence, and a document below **0.55** cannot carry answers at all. Quality
is computed per page from the per-segment `confidence` the extractor sends,
word-weighted; a merged unit takes the minimum of its lines.

Copy for the UI, verbatim from the engine:

- whole book unreadable: «النسخة اللي رفعتها من الكتاب مش واضحة كفاية عندي، ومش
  هجاوب منها. الإجابة من كتاب مش مقروء بتبقى تخمين، وأنا مش هخمن في مادتك. لو فيه
  نسخة أوضح أو صور للصفحات، ارفعها وأنا أقراها من جديد.»
- one page unreadable: «ص. {page} هي اللي فيها الإجابة، بس مش واضحة كفاية عندي، فمش
  هقتبس منها. مش هقول إن الكتاب مش فيه الإجابة، لأن المشكلة في القراءة مش في
  الكتاب. لو تقدر ترفع نسخة أوضح أو تصور الصفحة دي، هقراها وأجاوبك عليها.»

No confidence figure, no segment count, no jargon in either message: the numbers
stay in the JSON (`unreadable.confidence`, `unreadable.unreadable_segments`) for
diagnostics, never in front of the student.

`doc_stats()` carries `mean_confidence` and `pages_below_threshold` so the upload
screen can warn before the first question is asked.

## Refusal reasons

    term_not_in_book     a content word of the question never appears in the document
    core_term_missing    the question's rarest word is not on the page we would quote
    low_coverage         the page carries too little of the question to answer from
    no_terms             nothing searchable survived normalization
    no_candidates        the index returned nothing, or the chapter/quiz has nothing to build from
    end_of_material      we were on the right page and the document simply has no next
                         section (a «وبعدين؟» at the end of a chapter)
    no_citation          defensive: an answered result reached the boundary without
                         evidence. Should be unreachable; if it appears, a code path
                         forgot to attach its page and quote.

Every path that returns `answered` builds its citations by construction, and a
boundary guard re-checks them (integer page >= 1, non-empty quote) before the
object leaves the engine; a result that fails the check is turned into a refusal
rather than served. Version 0.1.1 closed exactly this class of bug: `nextstep` at
the end of a document used to return `answered` with no citations.

A refusal is a valid answer, not an error: show `text` (it names the missing word
and the nearest pages). Do not retry with a looser gate at the API layer.

## Known defects (measured tonight, not hidden)

1. **A worked example outranks the chart of accounts.** «حساب 401 اسمه إيه؟» is
   fixed (page 30, quoting the row). «امتى بستخدم ح/401؟» still answers p97, an
   entry that uses the account, instead of p30 where the account is defined. That
   is a ranking problem, not segmentation, and it is open.
2. **Entity labels come from a string trick.** The label for «ده» is read from
   the head of the quoted line («تعريف الرصيد:» → «الرصيد»), with ordinals and
   dashes stripped. It reads well, but it is not entity extraction; a quote that
   opens with an unknown pattern yields a coarse label.
3. **Quotes inherit PDF/OCR damage.** Expect «خالل» for خلال, «اهتالك» for
   اهتلاك, reversed parentheses. The engine repairs lam-alef swaps using the
   document's own vocabulary, nothing more. The fix belongs at the source.

## What degrades without the dense extra

Measured on the 151-page book before the assembly change (0.1.x, paragraph
segments from a plain text layer), same gates, only the embedding switched off:

    eval set (8 answerable + 2 refusals):  hit@1 8/8, refusals 2/2   (same)
    probe set (24 colloquial questions):   refused 1, right 21, wrong 2
    with dense:                            refused 1, right 20, wrong 3

So on this book the dense model added nothing measurable; lexical retrieval plus
the gates carried it. Treat the extra as unproven for Arabic textbooks rather
than as an upgrade, and re-measure before paying its 670 MB.

## What the caller must never do

- **Never pass a document the user has not verified they own.** The engine has no
  idea whose book it is; ownership and the right to process it are the caller's
  responsibility, before any upload reaches this code.
- Never display a citation without its page and quote, and never re-word a quote.
- Never treat `status == "refused"` as a failure to retry silently; it is the
  product's promise working.
- Never carry `session_state` across users or conversations: it holds the last
  quote and page the student was reading.
- Never fabricate a `page_label` to make a citation look prettier.

## Limits

Arabic only. Egyptian dialect coverage is partial: of 24 colloquial accounting
questions, 1 still refuses though the book answers it, and 3 answer from a page
that is on-topic but not the best one. One document per call; multi-document
answering is not implemented.
