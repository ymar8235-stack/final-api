"""Filling the store for a whole book, one chapter at a time.

The product is a booklet made once per book and stored. That turns the job from
"write a booklet when somebody asks" into "fill the store for this book", and this
is the engine side of it: which chapter to write next, and what a written booklet
becomes as rows.

Three rules, and each one is a decision the store depends on:

**`standard` only.** Four tiers per chapter is four times the cost of the whole
library, and most students will take the default. The other three are written the
first time somebody asks for one and cached from then on, so the variants we end
up holding are the ones people wanted. A tier nobody has filled is a queue
position, not an error - which is what `waiting_reason` says.

**A chapter is written once per key.** `(blob_id, chapter_n, quality_tier,
prompt_version)` - so a fill that is interrupted resumes at the first chapter the
store does not have, and a prompt change makes every old chapter unreachable
instead of serving it as current.

**Nothing enters the store that has not passed both gates.** A chapter that fails
the chapter gate or the render gate is refused with its reasons and left out of
the fill; it is never written "for now" to be fixed later, because there is no
later - a stored chapter is served to every student of that book for as long as
the entry lives.
"""

from __future__ import annotations

from . import booklet_spec as spec
from . import booklet_store as store

# The tier a fill writes. Everything else is written on demand.
FILL_TIER = "standard"


def next_chapter(spans: list[dict], *, stored: list[int], tier: str = FILL_TIER) -> int | None:
    """The next chapter this book needs, or None when the fill is complete.

    The first span the store has no row for, in book order. Book order and not
    cheapest-first on purpose: a fill that is interrupted should leave a readable
    book with a missing end, not chapters scattered through it.
    """
    have = {int(n) for n in stored}
    for span in sorted(spans, key=lambda s: int(s.get("n") or 0)):
        n = int(span.get("n") or 0)
        if n >= 1 and n not in have:
            return n
    return None


def rows_for(
    model: dict,
    *,
    blob_id,
    quality_tier: str = FILL_TIER,
    prompt_version: str,
    brief: dict | None = None,
    render: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """A written booklet as store rows, and the chapters it refused.

    Returns `(rows, refused)`. A refusal carries the chapter number and the whole
    admission verdict, so the fill can say which chapter of which book is missing
    and why, instead of leaving a hole with no explanation. `render` is the
    renderer's bounds verdict for the booklet; it is passed to every chapter,
    because the booklet was rendered as one document and a page that went outside
    its bounds belongs to the chapter it is on.
    """
    rows: list[dict] = []
    refused: list[dict] = []
    if not isinstance(render, dict):
        # No bounds verdict means nobody has looked at the page, and a chapter in
        # the store is served to every student of that book for as long as the
        # entry lives. Refusing is the only safe answer: the renderer's verdict is
        # half the admission, and a fill that stores without it is a fill of
        # unverified pages.
        return [], [
            {
                "n": chapter.get("n"),
                "verdict": {
                    "admitted": False,
                    "reasons": [
                        {
                            "code": "render_missing",
                            "where": "pdf",
                            "detail": "no bounds verdict: the page was never checked",
                        }
                    ],
                },
                "cost": chapter.get("cost") or {},
            }
            for chapter in (model.get("chapters") or [])
            if isinstance(chapter, dict)
        ]
    for chapter in model.get("chapters") or []:
        if not isinstance(chapter, dict):
            continue
        try:
            row = store.entry(
                chapter,
                blob_id=blob_id,
                chapter_n=int(chapter.get("n") or 0),
                quality_tier=quality_tier,
                prompt_version=prompt_version,
                brief=brief,
                render=render,
            )
        except store.NotStorable as exc:
            refused.append(
                {
                    "n": chapter.get("n"),
                    "verdict": exc.verdict,
                    "cost": chapter.get("cost") or {},
                }
            )
            continue
        except ValueError as exc:
            # a chapter number or a tier that cannot be a key: our bug, and it
            # must not be mistaken for a content problem
            refused.append({"n": chapter.get("n"), "verdict": {"reasons": [
                {"code": "bad_key", "where": "key", "detail": str(exc)}]}})
            continue
        cost = chapter.get("cost") or {}
        # A row is columns and only columns: a key the table does not have is an
        # insert that fails at three in the morning, and a cost kept in a dict the
        # insert cannot use is a column of zeroes that looks like a measurement.
        row = {k: v for k, v in row.items() if k not in ("key", "cost")}
        row["llm_calls"] = int(cost.get("calls") or 0)
        row["neurons"] = int(cost.get("neurons") or 0)
        rows.append(row)
    return rows, refused


def tiers_offered() -> tuple[str, ...]:
    """The tiers the product offers. The fill writes the first one only."""
    return spec.QUALITY_TIERS


# ---------------------------------------------------------------------------
# What a student gets while the fill is still running

WAITING_AR = (
    "المذكرة لسه بتتعمل: فاضل {missing}. هتتجهز لوحدها، ومش محتاج تطلبها تاني."
)


def waiting_reason(missing: list[int], *, tier: str = FILL_TIER) -> str:
    """The sentence a student reads when the chapter they want is not stored yet.

    A tier nobody has filled is a queue position, not an error: the work is
    already in the queue and it will happen without them. Saying so costs nothing
    and it is the difference between "come back later" and "something is broken".
    """
    from .booklet import arabic_digits
    from .booklet_blocks import arabic_count

    count = len(missing)
    chapters = arabic_digits(arabic_count(count, ("فصل", "فصلان", "فصول", "فصلاً")))
    if tier == FILL_TIER:
        return WAITING_AR.format(missing=chapters)
    return (
        f"النسخة «{tier}» من المذكرة لسه بتتعمل: فاضل {chapters}. "
        "هتتجهز لوحدها، ومش محتاج تطلبها تاني."
    )


def stored_range_impossible(chapter: dict, *, spans: list[dict], page_count: int | None) -> bool:
    """Whether a stored chapter's pages cannot describe the book it is in.

    The test is against the chapter's own span, with one page of slack each way,
    because the verifier reads a page of context around a chapter and a writer
    may cite it. Inside that window the prose came from the right pages whatever
    else is true of it; outside it, the prose was written from pages that are not
    this chapter's, and a rebuild is the only honest fix.

    **Drift is not impossibility.** A stored chapter at 52-88 against a
    resolution of 52-87 has read one page too many and is still the right unit;
    refilling it would spend a chapter of a free pool re-making something that
    was already correct. A chapter stored at 1-148 in a five-unit book is not
    drift: it claims the whole book, and every range and citation check on it is
    decorative.

    A book whose units could not be resolved gives no own span to test against,
    so the fallback is the two answers that are impossible on their own: a range
    outside the book, and a range that collides with another unit's.
    """
    try:
        start = int(chapter.get("page_start") or 0)
        end = int(chapter.get("page_end") or 0)
    except (TypeError, ValueError):
        return True
    if start < 1 or end < start:
        return True
    if page_count and end > int(page_count):
        return True
    own = int(chapter.get("n") or 0)
    mine = next(
        (s for s in (spans or []) if isinstance(s, dict) and int(s.get("n") or 0) == own),
        None,
    )
    if mine is not None:
        try:
            own_start = int(mine.get("page") or mine.get("page_start") or 0)
            own_end = int(mine.get("page_end") or own_start)
        except (TypeError, ValueError):
            own_start = own_end = 0
        if own_start >= 1 and own_end >= own_start:
            return start < own_start - 1 or end > own_end + 1
    for span in spans or []:
        if not isinstance(span, dict) or int(span.get("n") or 0) == own:
            continue
        try:
            other_start = int(span.get("page") or span.get("page_start") or 0)
            other_end = int(span.get("page_end") or other_start)
        except (TypeError, ValueError):
            continue
        if start <= other_end and other_start <= end:
            return True
    return False


def assembly(
    stored: dict[int, dict],
    *,
    spans: list[dict],
    brief: dict,
    student: str,
    title_ar: str,
    source_pages: int,
    book_title: str = "",
) -> dict:
    """The student's booklet from the store, or an honest "not yet".

    `stored` is chapter number to chapter, exactly what the store returns. When a
    chapter is missing the answer is not an error and not a partial booklet: it is
    `{"status": "waiting"}` with the sentence and the chapter numbers, which is
    what the app shows. A booklet with three of five chapters is worse than a
    queue position, because a student reads it and never learns what is missing.
    """
    wanted = [int(s.get("n") or 0) for s in spans if int(s.get("n") or 0) >= 1]
    have = {int(k) for k in stored}
    # A stored chapter whose pages cannot be this book's is not a chapter we can
    # serve: its prose came from the wrong pages. It is treated as not made yet,
    # which is the truth, and the fill will make it again.
    stale = [
        n for n in wanted
        if n in have and stored_range_impossible(
            stored[n], spans=spans, page_count=source_pages
        )
    ]
    missing = [n for n in wanted if n not in have] + stale
    if missing:
        reason = waiting_reason(missing, tier=spec.tier_of(brief))
        if stale:
            reason = (
                "فصل اتعمل على صفحات مش بتاعته، وبيتعمل من جديد. " + reason
            )
        return {
            "status": "waiting",
            "missing": sorted(missing),
            "stale": stale,
            "reason": reason,
        }
    model = store.assemble(
        [stored[n] for n in wanted],
        brief=brief,
        student=student,
        title_ar=title_ar,
        source_pages=source_pages,
        book_title=book_title,
    )
    return {"status": "ready", "model": model, "chapters": wanted}


def run_fill(
    *,
    spans: list[dict],
    stored: list[int],
    build,
    save,
    tier: str = FILL_TIER,
    max_chapters: int | None = None,
    on_beat=None,
) -> dict:
    """Fill a book's store, one chapter at a time, and say what happened.

    `build(n)` returns a booklet model for chapter `n` (one chapter, built on its
    own so a failure costs a chapter and not a book), rendered, with the
    renderer's bounds verdict under `model["render"]`. `save(rows)` writes the rows
    the store accepted. Both are the caller's, because the worker owns how a
    chapter is built and how a row is written - what lives here is the order, the
    refusals and the record, which is the part that has to be right.

    `on_beat` is called between chapters: a fill writing five chapters in a row has
    to touch its row or the stall watchdog will kill a fill that is working
    perfectly. That is not a courtesy, it is the same lesson as the section
    heartbeat, one level up.

    Returns `{"written": [...], "refused": [...], "stopped": str | None}`. A
    refusal does not stop the fill - the other chapters are still worth having -
    and a build that raises stops it, because the next chapter would raise too.
    """
    from . import booklet_prompts as prompts

    done = [int(n) for n in stored]
    written: list[dict] = []
    refused: list[dict] = []
    stopped: str | None = None
    budget = max_chapters if max_chapters is not None else len(spans)
    for _ in range(max(0, budget)):
        n = next_chapter(spans, stored=done, tier=tier)
        if n is None:
            break
        try:
            model = build(n)
        except Exception as exc:  # a dry pool, a refused provider, a dead book
            stopped = f"chapter {n}: {type(exc).__name__}: {exc}"[:300]
            break
        rows, refusals = rows_for(
            model,
            blob_id=(model.get("source") or {}).get("blob_id"),
            quality_tier=tier,
            prompt_version=prompts.PROMPT_VERSION,
            # the builder renders the chapter and hands its verdict back with the
            # model: a chapter whose page was never checked is not storable, and
            # the fill must not be the place that decides to skip the check
            render=model.get("render"),
        )
        if rows:
            save(rows)
            for row in rows:
                written.append(
                    {
                        "n": row["chapter_n"],
                        "key": store.store_key(
                            row["blob_id"], row["chapter_n"], row["quality_tier"],
                            row["prompt_version"],
                        ),
                        "cost": {"calls": row["llm_calls"], "neurons": row["neurons"]},
                    }
                )
                done.append(int(row["chapter_n"]))
        for refusal in refusals:
            refused.append(refusal)
            # a chapter the gate refused is still "attempted": without this the
            # loop would try the same chapter for ever
            done.append(int(refusal.get("n") or 0))
        if on_beat:
            on_beat(n)
    return {"written": written, "refused": refused, "stopped": stopped}
