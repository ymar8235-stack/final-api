"""The chain that writes a booklet.

Five steps, each one a separate call with one job:

    extract      the ingest lane, already done before this module runs
    understand   per chapter: what does it actually say (booklet_prompts.UNDERSTAND)
    brief        the student's shape, applied to every later prompt
    write        per chapter: the booklet text (booklet_prompts.WRITE)
    verify       booklet_verify; a failure goes back as a repair, never out the door

Why per chapter rather than per book: a 1000-page book does not fit in a context
window, and a model asked to summarise a book it cannot see writes a plausible
book instead. One chapter at a time is the only unit that fits and the only unit
whose failures can be repaired without rewriting everything.

What the model is not allowed to do: invent. Every page reference, number and
quotation is checked against the book's own text by booklet_verify, and a chapter
that cannot pass after its repair is dropped from the booklet with a note, rather
than shipped with a claim the book does not carry.
"""

from __future__ import annotations

import re
from typing import Callable

from . import booklet as extract
from . import booklet_prompts as prompts
from . import booklet_plan as planner
from . import booklet_spec as spec
from . import booklet_verify as verify
from . import llm

Progress = Callable[[str, int], None]


class NoSuchChapter(ValueError):
    """The book has chapters, and not the one that was asked for.

    Carries a sentence a student can read and act on: a bare ValueError from the
    engine reaching the worker is a traceback in a log and nothing a person can
    use.
    """

    def __init__(self, wanted: int, available: list[int]):
        self.wanted = wanted
        self.available = available
        names = "، ".join(str(n) for n in available)
        super().__init__(f"الكتاب ده فيه فصول {names}، مفيش فصل {wanted}.")

# How much of a chapter goes into one prompt. Gemini Flash handles far more, but
# a smaller, well-marked window keeps the model's attention on the page it is
# citing instead of the middle of a 200-page chapter.
CHAPTER_CHAR_BUDGET = 26000


def chapter_text(pages_text: dict[int, str], start: int, end: int, budget: int = CHAPTER_CHAR_BUDGET) -> str:
    """The chapter as the prompt sees it: paragraph, then the page it came from."""
    parts: list[str] = []
    used = 0
    for page in range(start, end + 1):
        text = (pages_text.get(page) or "").strip()
        if not text:
            continue
        chunk = f"{prompts.PAGE_MARK.format(page=page)}\n{text}\n"
        if used + len(chunk) > budget:
            parts.append(f"{prompts.PAGE_MARK.format(page=page)}\n[باقي الفصل مقصوص لتوفير المساحة]\n")
            break
        parts.append(chunk)
        used += len(chunk)
    return "\n".join(parts)


def pages_from_segments(segments: list[dict]) -> dict[int, str]:
    """Clean paragraphs per page, built the same way the extractive path did."""
    out: dict[int, str] = {}
    for para in extract.page_paragraphs(segments):
        out.setdefault(para["page"], "")
        out[para["page"]] = (out[para["page"]] + " " + para["text"]).strip()
    return out


def _clean_english_titles(chapters_en: dict[int, str] | None, n: int) -> str:
    return (chapters_en or {}).get(n, "")


def write_chapter(
    *,
    n: int,
    title_ar: str,
    page_start: int,
    page_end: int,
    text: str,
    brief: dict,
    book_title: str,
    chapters_en: dict[int, str] | None = None,
    plan: dict | None = None,
    spine: list[dict] | None = None,
    max_repairs: int = 1,
) -> tuple[dict | None, dict]:
    """Plan, write, verify, repair. Returns the chapter and its report.

    The plan is the step that decides what gets taught and in what order; without
    one the writer follows the book's page order, which is the difference between
    a booklet and a dump. A planner that fails falls back to a plan built from the
    understand step, so a provider hiccup costs the ordering and never the chapter.
    """
    understanding = llm.complete_json(
        prompts.UNDERSTAND_PROMPT.format(
            book_title=book_title,
            page_start=page_start,
            page_end=page_end,
            page_mark=prompts.PAGE_MARK.format(page="12"),
            brief=spec.brief_text(brief),
            chapter_text=text,
        ),
        system=prompts.UNDERSTAND_SYSTEM,
        max_tokens=4096,
    )
    if plan is None:
        try:
            plan = planner.build_plan(
                n=n, title_ar=title_ar, page_start=page_start, page_end=page_end,
                understanding=understanding, brief=brief, spine=spine,
            )
        except Exception:  # a planner that fails must not cost the chapter
            plan = planner.fallback_plan(
                n=n, title_ar=title_ar, page_start=page_start, page_end=page_end,
                understanding=understanding, brief=brief,
            )
    plan = planner.fix_budget(plan, max(2, round(brief.get("pages", 0) / max(1, brief.get("chapters", 12))) or 6))
    teaching_brief = planner.writer_view(plan) + "\n\nاللي فهمناه من الفصل:\n" + _compact(understanding)

    chapter = llm.complete_json(
        prompts.WRITE_PROMPT.format(
            n=n,
            title_ar=title_ar,
            page_start=page_start,
            page_end=page_end,
            brief=spec.brief_text(brief),
            understanding=teaching_brief,
            chapter_text=text,
            questions_per_chapter=brief.get("questions_per_chapter", 10),
            question_types="، ".join(brief.get("question_types") or ["short"]),
            chapter_pages=max(2, round(brief.get("pages", 40) / max(1, brief.get("chapters", 12)))),
        ),
        system=prompts.WRITE_SYSTEM,
        max_tokens=16384,
    )
    # which model actually wrote it: a booklet written by the fallback model must
    # never be mistaken for the pinned one's output.
    chapter["model"] = llm.used_model()
    chapter.setdefault("n", n)
    chapter.setdefault("title_ar", title_ar)
    chapter.setdefault("page_start", page_start)
    chapter.setdefault("page_end", page_end)
    chapter["plan"] = plan
    if not chapter.get("title_en"):
        chapter["title_en"] = _clean_english_titles(chapters_en, n)

    pages = {p: text for p, text in _pages_of(text)}
    report = verify.verify_chapter(
        chapter, pages_text=pages, source_pages=page_end, brief=brief
    )
    repairs = 0
    while not report["ok"] and repairs < max_repairs:
        repairs += 1
        try:
            chapter = llm.complete_json(
                prompts.REPAIR_PROMPT.format(
                    failures=verify.repair_prompt_failures(report),
                    chapter_text=text,
                    chapter_json=_compact(chapter, limit=24000),
                ),
                system=prompts.REPAIR_SYSTEM,
                max_tokens=16384,
            )
        except (llm.LLMError, llm.LLMNotConfigured):
            break
        chapter.setdefault("n", n)
        chapter.setdefault("title_ar", title_ar)
        report = verify.verify_chapter(
            chapter, pages_text=pages, source_pages=page_end, brief=brief
        )
    report["repairs"] = repairs
    # A repair that did not fix it is not a pass. The chapter is dropped and
    # named in the booklet's verification block, never shipped with a claim the
    # book does not carry.
    return (chapter if report["ok"] else None), report


def _pages_of(text: str) -> list[tuple[int, str]]:
    """Split the packed chapter back into {page: text} for the verifier."""
    out: list[tuple[int, str]] = []
    current, buf = None, []
    for line in text.splitlines():
        m = re.match(r"^‹ص (\d+)›$", line.strip())
        if m:
            if current is not None:
                out.append((current, "\n".join(buf)))
            current, buf = int(m.group(1)), []
        else:
            buf.append(line)
    if current is not None:
        out.append((current, "\n".join(buf)))
    return out


def _compact(value, limit: int = 12000) -> str:
    import json

    text = json.dumps(value, ensure_ascii=False, indent=1)
    return text[:limit]


def build_booklet(
    segments: list[dict],
    *,
    brief: dict | None = None,
    title_ar: str,
    student: str,
    source_pages: int,
    chapters_en: dict[int, str] | None = None,
    on_progress: Progress | None = None,
    on_chapter: Callable[[dict], None] | None = None,
    existing: list[dict] | None = None,
    max_repairs: int = 1,
    chapters: list[int] | None = None,
    max_chapters: int | None = None,
) -> dict:
    """Run the whole chain over an ingested book and return the booklet model."""
    if not llm.configured():
        raise llm.LLMNotConfigured(
            "the booklet writer needs a model: set FINAL_LLM_PROVIDER and FINAL_LLM_API_KEY"
        )
    brief = spec.normalize(brief)
    pages_text = pages_from_segments(segments)
    spans = extract.chapter_spans(segments)
    if not spans:
        # Most Arabic textbooks will not have clean numbered headings, and a
        # student who uploads one should still get a summary of the book rather
        # than an error. One span, numbered 1, titled from the document.
        pages = [s.get("page") or 1 for s in segments] or [1]
        spans = [
            {
                "n": 1,
                "title_ar": title_ar,
                "page": min(pages),
                "page_end": max(pages),
                "whole_book": True,
            }
        ]
    if chapters:
        # Chapter on demand is the default shape: a student asks for the chapter
        # he is studying, which is two or three requests and fits any quota.
        wanted = {int(n) for n in chapters}
        chosen = [s for s in spans if s["n"] in wanted]
        if not chosen:
            raise NoSuchChapter(sorted(wanted)[0], [s["n"] for s in spans])
        spans = chosen
    if max_chapters:
        spans = spans[:max_chapters]
    brief["chapters"] = len(spans)
    brief = spec.resolve_pages(brief, len(spans))

    # A free tier runs out mid-book. A chapter already written is not written
    # again: it comes back in `existing`, which is what the job row keeps between
    # attempts.
    done = {c.get("n"): c for c in (existing or []) if isinstance(c, dict)}
    chapters, reports, dropped = [], [], []
    for n in sorted(done):
        chapters.append(done[n])
    total = max(1, len(spans))
    for i, span in enumerate(spans):
        if span["n"] in done:
            continue
        if on_progress:
            on_progress("writing", 10 + int(80 * i / total))
        text = chapter_text(pages_text, span["page"], span["page_end"])
        if not text.strip():
            dropped.append({"n": span["n"], "reason": "no readable text"})
            continue
        chapter, report = write_chapter(
            n=span["n"],
            title_ar=span["title_ar"],
            page_start=span["page"],
            page_end=span["page_end"],
            text=text,
            brief=brief,
            book_title=title_ar,
            chapters_en=chapters_en,
            max_repairs=max_repairs,
        )
        reports.append(report)
        if chapter is None:
            dropped.append({"n": span["n"], "reason": "failed verification", "failures": report["failures"][:5]})
            continue
        chapters.append(chapter)
        if on_chapter:
            on_chapter(chapter)

    chapters.sort(key=lambda c: c.get("n") or 0)
    model = {
        "scope": "chapter" if len(spans) == 1 else "book",
        "title_ar": title_ar,
        "title_en": "",
        "student": student,
        "source": {"pages": source_pages},
        "brief": brief,
        "chapters": chapters,
        "totals": spec.totals({"chapters": chapters}),
        "verification": {
            "ok": all(r["ok"] for r in reports),
            "chapters": len(reports),
            "failures": sum(len(r["failures"]) for r in reports),
            "dropped": dropped,
            "provider": llm.provider_label(),
        },
    }
    if on_progress:
        on_progress("done", 95)
    return model
