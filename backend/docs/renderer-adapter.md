# The renderer's adapter list: what the chapter dict has to survive

The renderer takes one thing: a chapter dict. Everything upstream — the planner,
the writer, the repair pass, the questions lifter — produces that dict, and the
renderer is the last place that can notice when it is wrong. This is the list of
places where the two halves do not yet meet, each one with where it lives and
whether it is open.

State as of `4fb15a5`. `final_engine/booklet_render.py` is
`819e4ba5f87d59df73e672a8b757dfe92f73f26f2fa66e9ebd15acb024b2a84a` at that commit;
line numbers are from that file.

## 1. Key-point dedupe — closed (paint-time, `ceea510`+1)

`_chapter()` prints `ch["points"]` as they arrive (`booklet_render.py:631`), with
one guard: a point whose text is not Arabic is dropped (`is_arabic_line`, line
633). Nothing removes a point that repeats an earlier one.

The engine dedupes three other things properly, and that is what makes this a gap
rather than a policy: `sentences()` (`booklet.py:225`), `pick_definitions()`
(`booklet.py:359`) and `build_questions()` (`booklet.py:457`) each keep a `seen`
set and drop repeats. Points do not, so a writer that restates a topic in two
sections prints it twice, and the student reads the same sentence twice in one
chapter.

**Fixed** in `_one_of_each_point()`: two points collapse when their normalised
forms share their first sixty characters or when one is a prefix of the other, and
the longer text is kept because the shorter one is the fragment. The survivor
keeps its first position. Same `arabic.normalize` key as `build_questions`, so the
two agree about what "the same point" is.

## 2. A questions heading never leaves its questions — closed

`.block-head` carries `break-after: avoid; break-inside: avoid`
(`booklet_render.py:193`), and the questions block emits its heading and its
cards inside one section (`booklet_render.py:701`). A heading at the foot of a
page with its cards overleaf is the defect this pair prevents.

It is worth keeping the pair together as a rule: the heading is only safe because
the CSS and the markup agree, and either one alone would let it drift.

## 3. LTR isolates for Latin runs — closed (paint-time)

There is no `dir="ltr"`, no `<bdi>`, no `unicode-bidi: isolate` anywhere in
`booklet_render.py`. Latin text inside an Arabic paragraph — a model name, an
English term, a formula, a page number written in Latin digits — is placed by the
renderer's own bidi algorithm with no help.

`final_engine/arabic.py:14` goes the other way: it *strips* the bidi control
characters (U+200E/F, U+202A–E, U+061C, U+2066–9, U+FEFF) from incoming text, which
is right for the text layer and leaves the renderer with no isolates to work with.

**Fixed** in `_esc()`, which is the one funnel every piece of prose goes through:
`_isolate_latin()` treats a whitespace-separated token with no Arabic letter and at
least one Latin letter or digit as Latin, joins consecutive ones into a single
`<bdi dir="ltr">` run, and leaves the sentence's own space and full stop outside
it. Because the rule is about what the text is, a field nobody thought of is
covered without being listed. `<title>` uses `_esc_text()` instead, where a tag
would be text.

## 4. One normaliser for the block path — open

There are four normalisers in the engine — `arabic.normalize`,
`booklet_spec.normalize`, `booklet_plan.normalize`, `booklet_verify.normalize` —
and none of them is the one the renderer needs, because the renderer does not
normalise at all: `_chapter()` reads the dict as it arrives and guards field by
field (`is_arabic_line` on `explain` at line 626, on `points` at 633).

Per-field guards are why a field nobody thought of is the one that prints wrong.
A single `normalise_chapter(ch) -> ch` that fills missing keys with empty values,
drops blocks with no Arabic, and clamps the ranges would make the renderer's
contract explicit, and the guards could then be assertions rather than filters.

## 5. Per-run records — closed

The call log starts inside `build_booklet` (`booklet_agent.py`, from 0058), so
every caller gets it, and the cost travels with the chapter into the store row.
Measured on the live build: chapter 3 of the statistics book wrote `calls: 22,
neurons: 0`, and chapter 2 wrote `calls: 11, neurons: 0`. `neurons: 0` is the
honest zero — gemini reports no neurons — and is not the same thing as the
`calls: 0` that every chapter reported before the recorder was started.

## What this list is for

**All three of items 1, 3 and 4 are paint-time, not write-time.** They change what
is rendered from a stored chapter, not what the chapter row holds, so a chapter
written before them is corrected by rendering it again - no re-fill and no extra
model calls. Item 4 (the normaliser) is the only one still open.

Items 1, 3 and 4 are the three ways a chapter can be right in the engine and wrong
on the page. They are cheap to fix and they are invisible until somebody reads the
page closely, which is exactly why they are written down here instead of being
remembered.
