"""The store: one chapter per book, assembled for each reader.

The product decision is that a booklet is made once per book, kept, and served as
a file. This module is the shape of that store as code, before it is a table:

    store_key()   what identifies one stored chapter, and nothing else
    entry()       what may be written under that key - a chapter that failed
                  admission never is
    assemble()    one student's booklet from stored chapters, with no model call

The key is `(blob_id, chapter_n, quality_tier, prompt_version)` and it is closed
on purpose. Not the student, not the brief, not the goal, not the notes: those
steer the assembly and the callout, and a chapter whose prose depended on them
could not be shared with the next student of the same book. `prose_brief_text`
in `booklet_spec` is what keeps the prose on the right side of that line, and
`test_no_students_word_reaches_a_prompt_that_writes_prose` is what keeps it true.

What the store holds is the chapter, not the PDF. A PDF carries a name on the
cover and a footer on every page, so a stored PDF would be one student's booklet
served to another. Rendering happens at assembly, from the stored chapter, and it
costs seconds instead of a model call.
"""

from __future__ import annotations

from . import booklet_admission as admission
from . import booklet_spec as spec


class NotStorable(ValueError):
    """This chapter may not be kept, and the reason is a list, not a sentence.

    Carries the admission verdict so a caller can write the reasons to the row
    instead of leaving a `false` for somebody to interpret at three in the
    morning.
    """

    def __init__(self, verdict: dict):
        self.verdict = verdict
        super().__init__(admission.why_not(verdict) or "the chapter was not admitted")


def store_key(
    blob_id,
    chapter_n: int,
    quality_tier: str,
    prompt_version: str,
) -> str:
    """The one identity of a stored chapter.

    Four parts, and the tier is validated here because this is the boundary: a
    free-text tier would make a cache that never hits, and a tier nobody can spell
    is worse than no tier at all.
    """
    if quality_tier not in spec.QUALITY_TIERS:
        raise ValueError(
            f"quality_tier must be one of {', '.join(spec.QUALITY_TIERS)}; got {quality_tier!r}"
        )
    chapter = int(chapter_n)
    if chapter < 1:
        raise ValueError(f"chapter_n must be 1 or more; got {chapter_n!r}")
    version = str(prompt_version or "").strip()
    if not version:
        raise ValueError("prompt_version is required: a stored chapter without one cannot be invalidated")
    return f"{blob_id}:{chapter}:{quality_tier}:{version}"


def entry(
    chapter: dict,
    *,
    blob_id,
    chapter_n: int,
    quality_tier: str,
    prompt_version: str,
    brief: dict | None = None,
    render: dict | None = None,
) -> dict:
    """The row to write, or a refusal carrying every reason.

    The admission gate runs here and not in the caller, so there is exactly one
    way into the store and no way around it. `render` is the renderer's bounds
    verdict; omitting it stores a chapter nobody has looked at the page of, which
    the verdict records as `rendered: false` rather than hiding.
    """
    key = store_key(blob_id, chapter_n, quality_tier, prompt_version)
    verdict = admission.admit(
        chapter, plan=chapter.get("plan") or {}, brief=brief, render=render
    )
    if not verdict["admitted"]:
        raise NotStorable(verdict)
    return {
        "key": key,
        "blob_id": str(blob_id),
        "chapter_n": int(chapter_n),
        "quality_tier": quality_tier,
        "prompt_version": str(prompt_version),
        # `done` is not a claim about the write, it is what this row means: a row
        # only exists if it passed the gates above, and the read path looks for
        # `done`. Leaving it to the column default wrote admitted chapters as
        # `queued`, which the store then could not serve: the fill said "stored 1
        # chapter" and the reader got the 404 sentence for a chapter that was in
        # the table. A write nobody can read is not a write.
        "status": "done",
        "stage": "done",
        "chapter": chapter,
        "admission": verdict,
        # the bounds verdict the chapter was kept on, in its own column: the store
        # can then say, years later, that the page was checked and by what
        "render": render,
    }


def assemble(
    chapters: list[dict],
    *,
    brief: dict,
    student: str,
    title_ar: str,
    source_pages: int,
    title_en: str = "",
    book_title: str = "",
) -> dict:
    """One student's booklet from stored chapters. No model call, no waiting.

    The stored chapters are shared; the name on the footer, the callout at the top
    of the first page and the goal are this student's. That split is the product:
    the prose is written once per book, and the booklet is assembled per reader.

    The chapters are copied shallowly before the student's things are attached, so
    a caller cannot end up with a stored chapter that has a name baked into it -
    the one bug that would serve one student's booklet to another.
    """
    stored = [dict(c) for c in chapters if isinstance(c, dict)]
    if not stored:
        raise ValueError("a booklet needs at least one chapter")
    stored.sort(key=lambda c: c.get("n") or 0)
    callout = spec.assembly_brief_text(brief)
    return {
        "scope": "chapter" if len(stored) == 1 else "book",
        "writer": "model_first",
        "title_ar": title_ar,
        "title_en": title_en,
        "student": student,
        # the book the chapter came from, named as the book: a cover that says
        # «من كتاب: <the booklet's own title>» is the booklet citing itself
        "source": {"pages": source_pages, "title_ar": book_title or title_ar},
        "brief": brief,
        "chapters": stored,
        "totals": spec.totals({"chapters": stored}),
        # the student's own words, printed at the top of the first page and
        # nowhere else: it is the one place a booklet is allowed to be personal
        "callout": callout,
        "tier": spec.tier_of(brief),
    }
