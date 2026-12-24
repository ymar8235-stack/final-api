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

import contextvars
import copy
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from . import booklet as extract
from . import booklet_prompts as prompts
from . import booklet_plan as planner
from . import booklet_spec as spec
from . import booklet_verify as verify
from . import llm

Progress = Callable[[str, int], None]

# What the verifier is allowed to see. `plan` is the writer's own scaffolding and
# `model`/`models` say who wrote it: neither is rendered, so neither is a claim the
# book has to carry. They were being checked as content, which made a year in the
# planner's thesis a blocking failure that dropped a chapter the renderer never
# reads.
NOT_SHIPPED = ("plan", "model", "models")

# What the chapter's own answer keeps, when a repair returns a whole chapter.
# Everything else about the chapter is ours and cannot come back from a model that
# was never told it: the page span, the plan, the attribution. Losing them was how
# a repaired chapter reached the app with an empty model and no thesis.
CHAPTER_CONTENT = ("intro", "sections", "points", "definitions", "questions")

# What a second verification cannot rediscover. A duplicate is removed before the
# first check, so the check that runs after a repair sees a clean chapter and would
# report that none was ever there.
CARRIED = ("duplicates_removed", "items_fixed")


def _shipped(chapter: dict) -> dict:
    return {k: v for k, v in chapter.items() if k not in NOT_SHIPPED}


def _carry(previous: dict, report: dict) -> dict:
    """Keep what the chapter already did to itself across a re-verification."""
    for key in CARRIED:
        if previous.get(key) is not None and report.get(key) is None:
            report[key] = previous[key]
    removed = [w for w in (previous.get("warnings") or []) if w.get("code") == "duplicate"]
    if removed:
        report["warnings"] = removed + list(report.get("warnings") or [])
    return report


def _verify(chapter: dict, *, pages_map: dict[int, str], source_pages: int,
            brief: dict | None) -> dict:
    """Verify what a student will read, with the evidence the chapter had."""
    return verify.verify_chapter(
        _shipped(chapter), pages_text=pages_map, source_pages=source_pages, brief=brief
    )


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


class NothingToShip(RuntimeError):
    """Every chapter was dropped, so there is no booklet to print.

    This exists because of a real failure: the only chapter was dropped for a
    long sentence, and the job still ended `done` with a PDF that was a cover
    page reading «الفصول: ٠». A document that looks like a deliverable and
    contains nothing is the worst outcome available, worse than an error, because
    the student has to open it to find out.

    The sentence is the student's, in Arabic, and it says what happened without
    blaming him.
    """

    def __init__(self, dropped: list[dict]):
        self.dropped = dropped or []
        reasons = "، ".join(
            f"فصل {d.get('n')}: {d.get('reason') or 'ما عدّاش التحقق'}"
            for d in self.dropped[:3]
            if isinstance(d, dict)
        )
        super().__init__(
            "الكتاب اتقرا، بس مفيش فصل عدّى مراجعة المحتوى فمافيش مذكرة تتعرض. "
            f"السبب: {reasons or 'مفيش نص كفاية في الكتاب'}. "
            "جرّب تاني، ولو حصل نفس الحاجة ارفع نسخة أوضح من الكتاب."
        )

# How much of a chapter goes into one prompt. Gemini Flash handles far more, but
# a smaller, well-marked window keeps the model's attention on the page it is
# citing instead of the middle of a 200-page chapter.
_EXAMPLE_LABEL = re.compile(r"^(مثال|نشاط|تمرين|تدريب)\b")

CHAPTER_CHAR_BUDGET = 26000


def chapter_text(pages_text: dict[int, str], start: int, end: int, budget: int | None = None) -> str:
    """The chapter as the prompt sees it: paragraph, then the page it came from.

    It used to stop at a character budget and print «[باقي الفصل مقصوص لتوفير
    المساحة]» in place of the rest — a marker in a student's booklet and a chapter
    whose last third was never read. The chapter is read whole now: `chapter_windows`
    splits a long one into consecutive page ranges, so nothing needs cutting and
    nothing needs marking. `budget` is kept in the signature for callers that still
    pass it, and ignored.
    """
    parts: list[str] = []
    for page in range(start, end + 1):
        text = (pages_text.get(page) or "").strip()
        if not text:
            continue
        parts.append(f"{prompts.PAGE_MARK.format(page=page)}\n{text}\n")
    return "\n".join(parts)


def chapter_windows(pages_text: dict[int, str], start: int, end: int,
                    budget: int = CHAPTER_CHAR_BUDGET) -> list[tuple[int, int, str]]:
    """The chapter cut into consecutive page ranges, each inside the budget.

    The old `chapter_text` stopped at the budget and marked the rest as cut. A
    twelve-page Arabic chapter is about 30,000 characters, so on a real textbook
    the model read six sevenths of the chapter and the last pages were dropped
    with a marker nobody reads: a booklet that quietly omits the end of a chapter
    looks finished and is wrong, and nothing errors.

    Reading it in windows costs one call per window and loses nothing: the pages
    are already numbered, so the split is free and every claim still carries the
    page it came from.
    """
    windows: list[tuple[int, int, str]] = []
    ws: int | None = None
    parts: list[str] = []
    used = 0
    for page in range(start, end + 1):
        text = (pages_text.get(page) or "").strip()
        if not text:
            continue
        chunk = f"{prompts.PAGE_MARK.format(page=page)}\n{text}\n"
        if parts and used + len(chunk) > budget:
            windows.append((ws or page, page - 1, "\n".join(parts)))
            ws, parts, used = page, [], 0
        if ws is None:
            ws = page
        parts.append(chunk)
        used += len(chunk)
    if parts:
        windows.append((ws or start, end, "\n".join(parts)))
    return windows or [(start, end, "")]


def merge_understandings(parts: list[dict], *, title_ar: str) -> dict:
    """One understanding from several windows: a dedupe of what each window said.

    Same rule as the questions: an idea that two windows both report is one idea,
    and it keeps the page of the first window that saw it. Nothing is invented to
    fill a window that came back thin.
    """
    merged: dict = {
        "title_ar": title_ar, "main_ideas": [], "sections": [], "terms": [],
        "differences": [], "depends_on": [], "leads_to": [], "exam_likely": [], "skip": [],
    }
    seen: dict[str, set] = {k: set() for k in ("main_ideas", "sections", "terms",
                                               "differences", "depends_on", "leads_to",
                                               "exam_likely", "skip")}

    def key_of(item) -> str:
        if isinstance(item, dict):
            for field in ("idea", "title", "term", "between", "topic"):
                if item.get(field):
                    return " ".join(str(item[field]).split())[:120]
            return " ".join(str(sorted(item.items()))[:1])[:120]
        return " ".join(str(item).split())[:120]

    for part in parts:
        if not isinstance(part, dict):
            continue
        for field, bucket in merged.items():
            if field == "title_ar":
                continue
            for item in (part.get(field) or []):
                k = key_of(item)
                if not k or k in seen[field]:
                    continue
                seen[field].add(k)
                bucket.append(item)
    return merged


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
    book_pages: dict[int, str] | None = None,
    plan: dict | None = None,
    spine: list[dict] | None = None,
    max_repairs: int = 1,
    draft: dict | None = None,
    on_draft: Callable[[dict], None] | None = None,
    on_progress: Progress | None = None,
) -> tuple[dict | None, dict]:
    """Plan, write, verify, repair. Returns the chapter and its report.

    The plan is the step that decides what gets taught and in what order; without
    one the writer follows the book's page order, which is the difference between
    a booklet and a dump. A planner that fails falls back to a plan built from the
    understand step, so a provider hiccup costs the ordering and never the chapter.
    """
    # The book's own pages when the caller has them. The verifier allows a claim
    # from the page before or after the chapter, and it can only honour that
    # allowance if it can read those pages: a window narrower than the check turns
    # a true quotation into a blocking failure.
    pages_map = book_pages or {page: body for page, body in _pages_of(text)}

    windows = chapter_windows(pages_map, page_start, page_end)
    if len(windows) == 1 and not windows[0][2]:
        windows = [(page_start, page_end, text)]
    readings: list[dict] = []
    for ws, we, window_text in windows:
        readings.append(llm.complete_json(
            prompts.UNDERSTAND_PROMPT.format(
                book_title=book_title,
                page_start=ws,
                page_end=we,
                page_mark=prompts.PAGE_MARK.format(page="12"),
                brief=spec.brief_text(brief),
                chapter_text=window_text,
            ),
            system=prompts.UNDERSTAND_SYSTEM,
            max_tokens=2000,
        ))
    understanding = readings[0] if len(readings) == 1 else merge_understandings(readings, title_ar=title_ar)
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
    skeleton = planner.writer_view(plan)
    topics = [t for t in (plan.get("topics") or []) if isinstance(t, dict)]
    if not topics:
        # A plan with no topics is still a chapter: write it in one section over
        # the whole range rather than failing the student.
        topics = [{"title": title_ar, "pages": [page_start, page_end],
                   "importance": "core", "why_it_matters": "", "misconception": ""}]
    if len(topics) == 1:
        # One topic is one giant call, which is the shape that fails. A planner
        # that fell back to the understand step gives one topic, and that must not
        # turn a chapter back into a single 6,000-token request.
        topics = _split_span(topics[0], page_start, page_end)

    # The chapter is written one section at a time. One call for the whole object
    # was the shape that failed: glm stops itself around 4,700 output tokens and a
    # six-page chapter with tables and fifteen questions is more than that. A
    # truncated object is worthless; a truncated section costs one retry.
    draft = dict(draft or {})
    sections: list[dict] = [s for s in (draft.get("sections") or []) if isinstance(s, dict)]
    written = {str(sec.get("title") or "").strip() for sec in sections}
    body_model = draft.get("body_model") or ""
    total_topics = max(1, len(topics))

    def write_one(topic: dict) -> dict:
        """One section: its own pages, the shared skeleton, the do-not-repeat line."""
        topic_title = str(topic.get("title") or "").strip() or title_ar
        span = [int(p) for p in (topic.get("pages") or []) if _as_page(p) in pages_map]
        lo = min(span) if span else page_start
        hi = max(span) if span else page_end
        source_text = chapter_text(pages_map, lo, hi)
        if not source_text.strip():
            raise _NoSectionText(topic_title)
        section = llm.complete_json(
            prompts.SECTION_PROMPT.format(
                n=n,
                title_ar=title_ar,
                brief=spec.brief_text(brief),
                skeleton=skeleton,
                topic_title=topic_title,
                pages="، ".join(str(p) for p in (span or [lo])) or str(lo),
                why=topic.get("why_it_matters") or "",
                misconception=topic.get("misconception") or "",
                source_text=source_text,
                already=_already_said(sections),
                first_page=lo,
            ),
            system=prompts.WRITE_SYSTEM,
            max_tokens=4096,
            retries=2,  # a 429 under concurrency is the rate limit, not a bad ask
        )
        section.setdefault("title", topic_title)
        section.setdefault("page", lo)
        section["_model"] = llm.used_model()
        return section

    def keep(section: dict, index: int) -> None:
        with _draft_lock:
            sections.append(section)
            draft["sections"] = sections
            draft["body_model"] = section.get("_model") or draft.get("body_model") or ""
            if on_draft:
                on_draft(draft)
        if on_progress:
            # the row has to show how far a chapter got, or a six-call chapter is
            # indistinguishable from one that never started
            on_progress("writing", 10 + int(55 * len(sections) / total_topics))

    pending = [t for t in topics if (str(t.get("title") or "").strip() or title_ar) not in written]
    failed: list[tuple[dict, Exception]] = []
    if len(pending) <= 1 or SECTION_CONCURRENCY <= 1:
        for topic in pending:
            try:
                keep(write_one(topic), 0)
            except _NoSectionText:
                continue
            except llm.LLMError as exc:
                failed.append((topic, exc))
    else:
        with ThreadPoolExecutor(
            max_workers=min(SECTION_CONCURRENCY, len(pending)),
            thread_name_prefix="booklet-section",
        ) as pool:
            futures = {}
            for topic in pending:
                # the deadline and the call log are per context: a plain thread
                # would run with no deadline and record nothing
                ctx = contextvars.copy_context()
                futures[pool.submit(ctx.run, write_one, topic)] = topic
            for future in as_completed(futures):
                topic = futures[future]
                try:
                    keep(future.result(), 0)
                except _NoSectionText:
                    continue
                except Exception as exc:  # one section failing must not cancel the rest
                    failed.append((topic, exc))

    # A section that failed is retried once, alone: under concurrency the usual
    # cause is the provider's rate limit, and the pool has already backed off.
    for topic, _exc in failed:
        try:
            keep(write_one(topic), 0)
        except Exception:
            pass

    if not sections:
        # nothing survived: the provider is the reason, and the caller has to see
        # the chain's own error rather than a generic empty chapter
        if failed and isinstance(failed[0][1], llm.LLMError):
            raise failed[0][1]
        return None, {
            "ok": False, "repairs": 0,
            "failures": [{"kind": "empty", "detail": "no section could be written from the chapter's text"}],
        }

    # The intro is written after the sections, so it summarises the chapter that
    # exists instead of the one that was planned.
    frame = draft.get("frame") or {}
    if not frame:
        frame = llm.complete_json(
            prompts.FRAME_PROMPT.format(
                title_ar=title_ar,
                brief=spec.brief_text(brief),
                thesis=plan.get("thesis") or "",
                sections_written="\n".join(
                    f"- {sec.get('title')}: " + " | ".join(str(c) for c in (sec.get("claims") or [])[:2])
                    for sec in sections
                ),
                unanswerable=_unanswerable_note(plan),
            ),
            system=prompts.WRITE_SYSTEM,
            max_tokens=2048,
        )
        draft["frame"] = frame
        if on_draft:
            on_draft(draft)

    questions = [q for q in (draft.get("questions") or []) if isinstance(q, dict)]
    questions_model = draft.get("questions_model") or ""
    if not questions:
        got = llm.complete_json(
            prompts.QUESTIONS_PROMPT.format(
                title_ar=title_ar,
                brief=spec.brief_text(brief),
                body=_compact({"intro": frame.get("intro"), "points": frame.get("points")}, limit=6000),
                questions_per_chapter=brief.get("questions_per_chapter", 10),
                question_types="، ".join(brief.get("question_types") or ["short"]),
            ),
            system=prompts.WRITE_SYSTEM,
            max_tokens=4096,
        )
        questions = [q for q in (got.get("questions") or []) if isinstance(q, dict)]
        questions_model = llm.used_model() or ""
        draft["questions"] = questions
        draft["questions_model"] = questions_model
        if on_draft:
            on_draft(draft)

    sections.sort(key=lambda sec: _as_page(sec.get("page")) or 0)
    for sec in sections:
        sec.pop("_model", None)
    chapter = {
        "n": n,
        "title_ar": title_ar,
        "title_en": "",
        "page_start": page_start,
        "page_end": page_end,
        "intro": frame.get("intro") or "",
        "sections": sections,
        "points": [p for p in (frame.get("points") or []) if isinstance(p, dict)],
        "definitions": [d for d in (frame.get("definitions") or []) if isinstance(d, dict)],
        "questions": questions,
        # which model actually wrote it: the prose and the questions can come from
        # different rungs of the chain, and a chapter must never be credited to a
        # model that did not write it.
        "model": body_model or llm.used_model(),
        "models": {"body": body_model, "questions": questions_model},
        "plan": plan,
    }
    if not chapter.get("title_en"):
        chapter["title_en"] = _clean_english_titles(chapters_en, n)

    # A repeated question is removed before anything else looks at the chapter:
    # keeping the first copy is the whole fix, and it is deterministic.
    chapter, duplicates = verify.drop_duplicates(chapter)
    report = _verify(chapter, pages_map=pages_map, source_pages=page_end, brief=brief)
    if duplicates:
        report.setdefault("warnings", []).extend(
            {
                "code": "duplicate",
                "where": f"{d['list']}[{d['index']}]",
                "detail": f"متكرر وشال نفسه: {d['text']}",
                "fix": "النسخة الأولى هي اللي فضلت",
                "severity": "warn",
            }
            for d in duplicates
        )
        report["duplicates_removed"] = len(duplicates)
    repairs = 0
    while not report["ok"] and repairs < max_repairs:
        repairs += 1
        before_repair = copy.deepcopy(chapter)
        try:
            repaired = llm.complete_json(
                prompts.REPAIR_PROMPT.format(
                    # blocking only: a long sentence has its own cheaper repair
                    # below, and it must not drag the whole chapter through a
                    # rewrite that risks the parts that were already right
                    failures=verify.repair_prompt_failures(report, blocking_only=True),
                    chapter_text=text,
                    chapter_json=_compact(chapter, limit=24000),
                ),
                system=prompts.REPAIR_SYSTEM,
                max_tokens=8192,
            )
        except (llm.LLMError, llm.LLMNotConfigured):
            break
        if not isinstance(repaired, dict):
            break
        chapter = {**before_repair, **{k: v for k, v in repaired.items() if k in CHAPTER_CONTENT}}
        report = _carry(report, _verify(chapter, pages_map=pages_map, source_pages=page_end, brief=brief))

    # A blocking failure that survived the whole-chapter rewrite gets one
    # targeted chance: only the items that failed, in a call whose output is a
    # few hundred tokens.
    #
    # This is not a second opinion, it is a fix for a broken repair. The
    # whole-chapter rewrite asks for the entire chapter JSON at once, and that is
    # the exact shape that truncated every time on these models: the profile caps
    # glm at 3,500 output tokens and qwen at 4,000, and a chapter with three
    # sections and ten questions does not fit. A repair that truncates is not a
    # repair, and the chapter was being dropped after a call that could never have
    # worked.
    if not report["ok"] and report.get("blocking"):
        chapter, report = _repair_blocking_items(
            chapter,
            report,
            title_ar=title_ar,
            text=text,
            pages_map=pages_map,
            source_pages=page_end,
            brief=brief,
        )

    # Readability is repaired, never a veto. One section goes back with the
    # measurement it failed; what the model returns is the same content in
    # shorter sentences. Whatever is still long after that ships, named in the
    # report, because a chapter with a hard sentence is worth having and a cover
    # page with zero chapters is not.
    if report.get("warnings"):
        chapter, report = _repair_readability(
            chapter,
            report,
            pages_map=pages_map,
            source_pages=page_end,
            brief=brief,
            title_ar=title_ar,
        )

    report["repairs"] = repairs
    # A blocking failure that survived its repair is not a pass. The chapter is
    # dropped and named in the booklet's verification block, never shipped with a
    # claim the book does not carry.
    return (chapter if report["ok"] else None), report


# How many sections one chapter may send back for a readability rewrite. The
# verifier flags sections, and a chapter has a handful; a cap keeps a pathological
# chapter from spending its budget on prose.
MAX_READABILITY_FIXES = 4


# The lists whose items can be repaired one at a time. Sections are not here:
# their failures are usually a claim inside the explanation, and that is what the
# section-level readability repair already rewrites.
ITEM_LISTS = ("questions", "points", "definitions")


def _repair_blocking_items(
    chapter: dict,
    report: dict,
    *,
    title_ar: str,
    text: str,
    pages_map: dict[int, str],
    source_pages: int,
    brief: dict,
) -> tuple[dict, dict]:
    """Repair only the questions, points and definitions the verifier refused.

    One call per list, carrying the failing items with the reason each one failed
    and the chapter's own text, so the model corrects a figure or a page against
    the book instead of rewriting a chapter it cannot fit in its output budget.
    """
    prior = report
    blocking = report.get("blocking") or []
    groups: dict[str, set[int]] = {}
    for failure in blocking:
        match = re.match(r"^(questions|points|definitions)\[(\d+)\]", str(failure.get("where")))
        if match and match.group(1) in ITEM_LISTS:
            groups.setdefault(match.group(1), set()).add(int(match.group(2)))
    if not groups:
        return chapter, report

    before = copy.deepcopy(chapter)
    for name, indices in groups.items():
        items = chapter.get(name) or []
        payload = []
        for index in sorted(indices):
            if index >= len(items) or not isinstance(items[index], dict):
                continue
            payload.append(
                {
                    "index": index,
                    "item": items[index],
                    "failures": [
                        f"{f.get('detail')} → {f.get('fix')}"
                        for f in blocking
                        if str(f.get("where", "")).startswith(f"{name}[{index}]")
                    ],
                }
            )
        if not payload:
            continue
        try:
            got = llm.complete_json(
                prompts.ITEM_FIX_PROMPT.format(
                    title_ar=title_ar,
                    items=_compact(payload, limit=6000),
                    chapter_text=text,
                ),
                system=prompts.ITEM_FIX_SYSTEM,
                max_tokens=2000,
            )
        except (llm.LLMError, llm.LLMNotConfigured):
            return chapter, report
        for entry in got.get("items") or []:
            if not isinstance(entry, dict):
                continue
            try:
                index = int(entry.get("index"))
            except (TypeError, ValueError):
                continue
            item = entry.get("item")
            if 0 <= index < len(items) and isinstance(item, dict) and item:
                items[index] = item
        chapter[name] = items

    report = _carry(prior, _verify(chapter, pages_map=pages_map, source_pages=source_pages, brief=brief))
    # Same rule as the readability rewrite: a repair must never make the chapter
    # worse than it was. A fixed question that introduced a new unsupported figure
    # is thrown away.
    before_blocking = {(f.get("code"), f.get("where")) for f in blocking}
    new_blocking = {
        (f.get("code"), f.get("where"))
        for f in (report.get("blocking") or [])
        if (f.get("code"), f.get("where")) not in before_blocking
    }
    if len(report.get("blocking") or []) > len(blocking) or new_blocking:
        reverted = _carry(prior, _verify(before, pages_map=pages_map, source_pages=source_pages, brief=brief))
        reverted["items_reverted"] = sorted(new_blocking)[:5]
        return before, reverted
    report["items_fixed"] = sum(len(v) for v in groups.values())
    return chapter, report


def _repair_readability(
    chapter: dict,
    report: dict,
    *,
    pages_map: dict[int, str],
    source_pages: int,
    brief: dict,
    title_ar: str,
) -> tuple[dict, dict]:
    """Rewrite the sections the readability rule flagged, and re-verify.

    Section by section, not chapter-wide: the failure is a paragraph's sentence
    length, and sending the whole chapter back for it is ten times the tokens for
    a worse result. The section keeps its page, its example and its table; only
    `explanation` is replaced.
    """
    prior = report
    sections = chapter.get("sections") or []
    before_chapter = copy.deepcopy(chapter)
    before_blocking = {(f.get("code"), f.get("where")) for f in (report.get("blocking") or [])}
    warned = {
        str(f.get("where")): f
        for f in (report.get("warnings") or [])
        if f.get("code") == "readability"
    }
    fixed = 0
    for index, section in enumerate(sections):
        if fixed >= MAX_READABILITY_FIXES:
            break
        where = f"sections[{index}]"
        if where not in warned or not isinstance(section, dict):
            continue
        failure = warned[where]
        try:
            got = llm.complete_json(
                prompts.SECTION_FIX_PROMPT.format(
                    section_json=_compact(
                        {
                            "title": section.get("title") or title_ar,
                            "page": section.get("page"),
                            "explanation": section.get("explanation") or [],
                        },
                        limit=8000,
                    ),
                    failures=f"- {failure.get('detail')} → {failure.get('fix')}",
                    limit=verify.MAX_MEAN_SENTENCE,
                ),
                system=prompts.SECTION_FIX_SYSTEM,
                max_tokens=3000,
            )
        except (llm.LLMError, llm.LLMNotConfigured):
            break
        explanation = [str(p).strip() for p in (got.get("explanation") or []) if str(p).strip()]
        if not explanation:
            # an empty rewrite is worse than a long sentence: keep what shipped
            continue
        sections[index] = {**section, "explanation": explanation}
        fixed += 1
    chapter["sections"] = sections
    report = _carry(prior, _verify(chapter, pages_map=pages_map, source_pages=source_pages, brief=brief))
    # A rewrite must never cost the chapter. If the new prose introduced a claim
    # the book does not carry — a number that changed, a page that moved — the
    # repair is thrown away and the chapter ships as it was written, with its long
    # sentence. Trading a style defect for a dropped chapter is exactly the bug
    # this whole path exists to fix.
    new_blocking = {
        (f.get("code"), f.get("where"))
        for f in (report.get("blocking") or [])
        if (f.get("code"), f.get("where")) not in before_blocking
    }
    if new_blocking:
        reverted = _carry(prior, _verify(before_chapter, pages_map=pages_map, source_pages=source_pages, brief=brief))
        reverted["readability_fixed"] = 0
        reverted["readability_reverted"] = sorted(new_blocking)[:5]
        return before_chapter, reverted
    report["readability_fixed"] = fixed
    return chapter, report


class _NoSectionText(Exception):
    """This topic's pages carry no readable text: skip it, do not fail the chapter."""


SECTION_PAGES = 4

# Three sections in flight. Each one has its own pages, its own schema and the
# same shared skeleton, so they are independent by construction; three at once
# turns a ten-minute chapter into a four-minute one. Not higher: the free tier's
# rate limit is what concurrency finds, and the sections are not the only calls.
SECTION_CONCURRENCY = 3

# The draft is read-modify-write, so concurrent sections must not interleave.
# In-process is enough: `claim()` guarantees one worker per job.
_draft_lock = threading.Lock()


def _split_span(topic: dict, page_start: int, page_end: int) -> list[dict]:
    """Cut one topic's page range into section-sized pieces.

    The planner is the step that decides the teaching order, and when it falls
    back there is one topic for the whole chapter. Writing that as one section is
    the 6,000-token request that truncates, so the range is cut here instead.
    """
    first = _as_page((topic.get("pages") or [page_start])[0]) or page_start
    first = max(page_start, min(first, page_end))
    span = page_end - first + 1
    if span <= SECTION_PAGES:
        return [topic]
    pieces = max(2, min(6, round(span / SECTION_PAGES)))
    step = span / pieces
    out = []
    for index in range(pieces):
        lo = first + int(round(index * step))
        hi = first + int(round((index + 1) * step)) - 1
        if index == pieces - 1:
            hi = page_end
        out.append({
            "title": f"{topic.get('title') or 'الفصل'} ({index + 1} من {pieces})",
            "pages": list(range(lo, hi + 1)),
            "importance": topic.get("importance") or "core",
            "why_it_matters": topic.get("why_it_matters") or "",
            "misconception": topic.get("misconception") or "",
        })
    return out


def _as_page(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _already_said(sections: list[dict]) -> str:
    """What the previous sections already claimed, so this one does not repeat it."""
    claims: list[str] = []
    for section in sections[-3:]:
        for claim in (section.get("claims") or [])[:3]:
            text = str(claim).strip()
            if text:
                claims.append(text)
    if not claims:
        return "مافيش أقسام قبله: ده أول قسم في الفصل، فابدأ من الموضوع على طول."
    return "الأقسام اللي قبله قالت ده بالفعل، وما تعيدهوش:\n" + "\n".join(f"- {c}" for c in claims)


def _unanswerable_note(plan: dict) -> str:
    missing = plan.get("unanswerable") or []
    if not missing:
        return ""
    topics = "، ".join(f"{m.get('topic')} ({m.get('why')})" for m in missing if isinstance(m, dict))
    return f"الكتاب مبيغطيش: {topics}. ما تدّعيش إن الفصل شرحها."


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


def resolve_chapter_spans(segments: list[dict], *, title_ar: str = "") -> list[dict]:
    """The book's chapters, as page ranges, from the best evidence it offers.

    Three sources in order, and the order is the whole point: the book's own
    contents page first, then a regex over headings, then the whole book as one
    chapter. `chapter_spans` only recognises headings shaped «1: title», which a
    real Egyptian textbook does not use - it prints «الوحدة الأولى: الارتباط
    والانحدار» on a contents page with dot leaders - so on a 148-page book it
    found nothing and the whole book became one chapter.

    This lives on its own because two callers need the same answer: the writer,
    which asks for one chapter by number, and the worker, which tells the shelf
    how many chapters to expect before the first one is written. They disagreed
    once, and the shelf promised one chapter for a five-unit book.
    """
    from . import booklet_extract as _toc

    # the last unit ends where the book ends, and without this the contents-page
    # reader cannot know that: unit 5 came back as 120-120, a one-page chapter
    page_count = max((s.get("page") or 0) for s in segments) if segments else None
    spans = [
        {
            "n": chapter["n"],
            "title_ar": chapter["title_ar"],
            "page": chapter["page_start"],
            "page_end": chapter["page_end"],
        }
        for chapter in _toc.chapters_from_toc(segments, page_count=page_count)
    ]
    if not spans:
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
    return spans


# Words a question needs that a textbook's body may never print. Kept short and
# deliberately boring: every one is an instruction or an interrogative, and none
# of them can hide a corrupted word.
_ASKING_WORDS = {
    "ما", "ماذا", "لماذا", "كيف", "متى", "أين", "من", "أي", "هل", "إلى", "عن",
    "في", "على", "أن", "إن", "التي", "الذي", "هو", "هي", "بين", "اذكر", "اشرح",
    "عرّف", "عرف", "قارن", "وضح", "احسب", "اذكر", "عدد", "أكمل", "اختر", "صح",
    "خطأ", "حسب", "ورد", "وردت", "المذكورة", "التالية", "التالي", "مما", "يلي",
}


_HARAKAT = None


def _word_key(word: str) -> str:
    """A word reduced to the part a shaper cannot change."""
    global _HARAKAT
    if _HARAKAT is None:
        import re as _re

        _HARAKAT = _re.compile(r"[\u064b-\u0652\u0670\u0653-\u0655\u06d6-\u06ed]")
    return (
        _HARAKAT.sub("", str(word))
        .replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
        .replace("ى", "ي").replace("ة", "ه")
        .replace("\u0640", "")
    )


def source_words(text: str) -> set[str]:
    """Every word the book itself prints, as a set of normalised keys."""
    import re as _re

    return {
        _word_key(w)
        for w in _re.findall(r"[\u0621-\u064A]+", text or "")
        if len(w) > 2
    }


def question_problem(
    stem: str,
    page,
    page_start: int | None,
    page_end: int | None,
    words: set[str] | None = None,
) -> str | None:
    """Why this question must not be printed, or None when it may be.

    Every reason here is a defect seen on a real page: a citation outside the
    chapter, markup the writer emitted, text that came back mirrored from the
    PDF's visual order, and a stem that stops mid-sentence so the student is
    asked something that is not a question.
    """
    from ingest import arabic as arabic_text

    if not stem:
        return "empty stem"
    if "\\" in stem or "$" in stem:
        return "carries markup"
    if arabic_text.looks_reversed(stem):
        return "looks mirrored"
    if page is not None and page_start is not None and page_end is not None:
        try:
            if not (int(page_start) <= int(page) <= int(page_end)):
                return f"cites page {page}, outside the chapter {page_start}-{page_end}"
        except (TypeError, ValueError):
            return f"page {page!r} is not a number"
    tail = stem.rstrip(" \u200f\u200e")
    if not tail.endswith(("؟", "?", ":", "\u061f")):
        return "stem does not end in a question"
    if words:
        # The book is the lexicon, and the test is a near miss rather than a
        # membership test. A question's framing words - «تعريف», «الحالة» - need
        # not appear in the body, so "unknown" alone would drop good questions.
        # What a corrupted lift looks like is different: a word the book never
        # prints that is one edit away from a word it does print - «منحماً» for
        # «متهماً». That is the signature of a bad OCR pass, it needs no
        # dictionary, and it cannot fire on a word that is simply new.
        import re as _re

        for word in _re.findall(r"[\u0621-\u064A]+", stem):
            if len(word) <= 3 or word in _ASKING_WORDS:
                continue
            key = _word_key(word)
            if key in words:
                continue
            near = _near_miss(key, words)
            if near:
                return f"«{word}» looks corrupted: the book prints «{near}»"
    return None


def _near_miss(key: str, words: set[str]) -> str | None:
    """The book's word this one is one edit away from, if there is one."""
    for candidate in words:
        if abs(len(candidate) - len(key)) > 1:
            continue
        if _edits_apart(key, candidate) <= 1:
            return candidate
    return None


def _edits_apart(a: str, b: str) -> int:
    """Edit distance, capped at 2 - only the answer matters, not the number."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 3
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ca != cb),
                )
            )
        previous = current
    return previous[-1]


def book_questions(
    *,
    title_ar: str,
    body: str,
    brief: dict,
    want: int,
    page_start: int | None = None,
    page_end: int | None = None,
) -> tuple[list[dict], list[dict]]:
    """The chapter's questions, asked of the book's own text.

    A question bank is the one thing an Egyptian textbook writes in usable form:
    «أسئلة الفصل» at the end of the unit, with the answers in the teacher's
    edition. The model is shown that text and asked to turn it into questions -
    it is not asked to invent any - and a question citing a page outside the
    chapter is dropped, because a citation outside the range is the cheapest
    proof that the question did not come from the chapter.

    Returns the questions and what was dropped, so the drop is never silent.
    """
    if want <= 0:
        return [], []
    got = llm.complete_json(
        prompts.QUESTIONS_PROMPT.format(
            title_ar=title_ar,
            brief=spec.brief_text(brief),
            body=(body or title_ar)[:12000],
            questions_per_chapter=want,
            question_types="\u060c ".join(brief.get("question_types") or ["short", "mcq"]),
        ),
        system=prompts.WRITE_SYSTEM,
        max_tokens=4096,
    )
    words = source_words(body)
    questions: list[dict] = []
    dropped: list[dict] = []
    for q in got.get("questions") or []:
        if not isinstance(q, dict):
            continue
        stem = str(q.get("q") or q.get("question") or q.get("stem") or "").strip()
        if not stem:
            continue
        page = q.get("page")
        # The gate a lifted question has to pass is the same gate the generated
        # ones get, because the book's own questions are sometimes worse than the
        # model's: badly OCR'd, mirrored, or cut off mid-sentence. A question that
        # fails is dropped and the count reports the shortfall - never printed to
        # fill a number.
        reason = question_problem(stem, page, page_start, page_end, words=words)
        if reason:
            dropped.append(
                {
                    "dropped": "question",
                    "page": page,
                    "why": reason,
                    "text": stem[:90],
                }
            )
            continue
        options = [str(o) for o in (q.get("options") or [])]
        questions.append(
            {
                "n": len(questions) + 1,
                "kind": "mcq" if options else "short",
                "q": stem,
                "options": options,
                "a": str(q.get("a") or q.get("answer") or ""),
                "page": page,
            }
        )
        if len(questions) >= want:
            break
    return questions, dropped


def _questions_from_the_book(
    chapter: dict,
    *,
    pages_text: dict[int, str],
    brief: dict,
    want: int,
) -> tuple[dict, int, list[dict]]:
    """Replace the model's questions with the book's, keeping the chapter if not.

    The model explains; the book supplies the questions. If the book's range
    cannot produce a usable set the model's own questions stay, because a chapter
    with no questions is worse than one whose questions were written rather than
    lifted.
    """
    start = chapter.get("page_start")
    end = chapter.get("page_end")
    body = chapter_text(pages_text, int(start or 1), int(end or start or 1))
    questions, dropped = book_questions(
        title_ar=chapter.get("title_ar") or "",
        body=body,
        brief=brief,
        want=want,
        page_start=start,
        page_end=end,
    )
    if len(questions) < 5:
        return chapter, 0, dropped
    replaced = dict(chapter)
    replaced["questions"] = questions
    replaced["answer_key"] = " | ".join(
        f"({q['n']}: {q['a'][:60]})" for q in questions if q.get("a")
    )
    return replaced, len(questions), dropped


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
    drafts: dict | None = None,
    on_draft: Callable[[int, dict], None] | None = None,
    writer: str = "model_first",
    page_budget: int | None = None,
    questions_from_book: bool = False,
    questions_wanted: int | None = None,
) -> dict:
    """Run the whole chain over an ingested book and return the booklet model.

    `writer` chooses how a chapter is made, and both writers ship because the
    answer is empirical. `model_first` is the chain this product ran on: a model
    writes the chapter, the verifier repairs and drops what it cannot stand
    behind. `extraction_first` lifts the book's own tables, definitions and
    lists with rules and asks a model for a paragraph only where the book leaves
    a topic unexplained - closer to «المحتوى من الكتاب بس», and far cheaper, but
    it only wins if a student learns as much from the page it prints.
    """
    if not llm.configured():
        raise llm.LLMNotConfigured(
            "the booklet writer needs a model: set FINAL_LLM_MODELS and the provider's key"
        )
    brief = spec.normalize(brief)
    if questions_from_book:
        # The book supplies the questions, so the model is not asked for them and
        # the verifier does not demand them: a chapter that carried the book's own
        # question bank failed verification for «0 سؤالًا بدل 15» and was dropped
        # before the bank was ever attached.
        brief = {**brief, "questions_per_chapter": 0}
    pages_text = pages_from_segments(segments)
    spans = resolve_chapter_spans(segments, title_ar=title_ar)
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
    if chapters:
        # A chapter job prints the chapter that was asked for. `existing` carries
        # every finished chapter of the document so a whole-book job resumes, and
        # a chapter job was appending them all: a book with chapter 1 already
        # built rendered chapter 1 into the chapter-3 booklet, and the block
        # renderer then refused a prose chapter it has no way to read.
        wanted_n = {int(n) for n in chapters}
        done = {n: c for n, c in done.items() if n in wanted_n}
    # A chapter written by the other writer cannot be printed by this one: the
    # two produce different shapes (topics and blocks against prose sections),
    # and each has its own renderer.
    if writer == "extraction_first":
        done = {n: c for n, c in done.items() if c.get("topics")}
    else:
        done = {n: c for n, c in done.items() if not c.get("topics")}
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
        if writer == "extraction_first":
            chapter, report = _chapter_extraction_first(
                span=span,
                pages_text=pages_text,
                segments=segments,
                brief=brief,
                page_budget=page_budget,
                on_progress=on_progress,
            )
        else:
            chapter, report = write_chapter(
                n=span["n"],
                title_ar=span["title_ar"],
                page_start=span["page"],
                page_end=span["page_end"],
                text=text,
                brief=brief,
                book_title=title_ar,
                chapters_en=chapters_en,
                book_pages=pages_text,
                max_repairs=max_repairs,
                # a chapter that died at section five resumes at section five
                draft=(drafts or {}).get(str(span["n"])),
                on_draft=(lambda d, _n=span["n"]: on_draft(_n, d)) if on_draft else None,
                on_progress=on_progress,
            )
        reports.append(report)
        if chapter is None:
            dropped.append({"n": span["n"], "reason": "failed verification", "failures": report["failures"][:5]})
            continue
        if questions_from_book and chapter is not None:
            chapter, lifted, q_dropped = _questions_from_the_book(
                chapter,
                pages_text=pages_text,
                brief=brief,
                want=int(questions_wanted or brief.get("questions_per_chapter") or 15),
            )
            report["questions_from_book"] = lifted
            if lifted:
                report["questions_shortfall"] = max(
                    0,
                    int(questions_wanted or brief.get("questions_per_chapter") or 15) - lifted,
                )
            if q_dropped:
                report.setdefault("drops", []).extend(q_dropped)
        chapters.append(chapter)
        if on_chapter:
            on_chapter(chapter)

    chapters.sort(key=lambda c: c.get("n") or 0)
    if not chapters:
        # Every chapter was dropped. A booklet with zero chapters renders as a
        # cover page that says «الفصول: ٠», and a student has to open it to find
        # out there is nothing in it. Fail with a sentence instead.
        raise NothingToShip(dropped)
    model = {
        "scope": "chapter" if len(spans) == 1 else "book",
        # the worker renders differently for each writer, and a booklet has to
        # say which one made it: two runs of the same chapter are compared on
        # this field
        "writer": writer,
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
            # A count with nothing under it cannot be checked: a finished run read
            # `failures: 1` and there was no way to learn which failure it meant.
            "items": [
                {
                    "chapter": r.get("chapter"),
                    "code": f.get("code"),
                    "where": f.get("where"),
                    "severity": f.get("severity"),
                    "detail": str(f.get("detail") or "")[:200],
                }
                for r in reports
                for f in (r.get("failures") or [])
            ][:40],
            "blocking": sum(len(r.get("blocking") or []) for r in reports),
            "failures": sum(len(r["failures"]) for r in reports),
            "warnings": sum(len(r.get("warnings") or []) for r in reports),
            "readability_fixed": sum(int(r.get("readability_fixed") or 0) for r in reports),
            "duplicates_removed": sum(int(r.get("duplicates_removed") or 0) for r in reports),
            "dropped": dropped,
            "provider": llm.provider_label(),
        },
    }
    if on_progress:
        on_progress("done", 95)
    return model


# ---------------------------------------------------------------------------
# The extraction-first chapter: blocks from the book, a model only where it earns
# its place


def _chapter_extraction_first(
    *,
    span: dict,
    pages_text: dict[int, str],
    segments: list[dict],
    brief: dict,
    page_budget: int | None,
    on_progress: Progress | None = None,
) -> tuple[dict | None, dict]:
    """One chapter built mostly from the book, and the report that says so.

    The prose verifier reads `sections`, which a block chapter does not have, so
    running it here would report a clean chapter it never read. The report says
    `verified: False` instead, and the guard this path does have is named: the
    vocabulary lint inside `write_chapter_blocks` refuses a paragraph carrying a
    word the book does not contain, and a question citing a page outside the
    chapter is dropped before it is printed.
    """
    calls: list[dict] = []
    built = write_chapter_blocks(
        n=span["n"],
        title_ar=span["title_ar"],
        pages_text=pages_text,
        page_start=span["page"],
        page_end=span["page_end"],
        segments=segments,
        brief=brief,
        model_calls=calls,
        reuse_book_prose=bool(brief.get("reuse_book_prose")),
        page_budget=page_budget,
    )
    chapter = built["chapter"]
    printed = sum(
        len(b.get("paragraphs") or []) + len(b.get("items") or []) + len(b.get("rows") or [])
        for topic in chapter.get("topics") or []
        for b in topic.get("blocks") or []
    )
    report = {
        "ok": printed > 0,
        "chapter": span["n"],
        "writer": "extraction_first",
        "verified": False,
        "failures": [],
        "blocking": [],
        "warnings": [],
        "drops": built["drops"],
        "calls": built["call_count"],
        "topics": built["topics"],
        "extracted_topics": built["extracted_topics"],
        "printed_items": printed,
    }
    if on_progress:
        on_progress("writing", 90)
    return (chapter if printed else None), report


def write_chapter_blocks(
    *,
    n: int,
    title_ar: str,
    pages_text: dict[int, str],
    page_start: int,
    page_end: int,
    segments: list[dict] | None = None,
    brief: dict | None = None,
    max_topics: int = 6,
    model_calls: list | None = None,
    reuse_book_prose: bool = False,
    page_budget: int | None = None,
) -> dict:
    """One chapter as typed blocks, and the number of model calls it took.

    Extraction first: the book's tables, definitions and lists are lifted with
    rules, and a model is asked for a paragraph only for a topic the book leaves
    unexplained. Questions are one call for the chapter, because a question bank
    is the one thing a book rarely writes in usable form.

    Returns the chapter and the calls it cost. The count is the product's cost
    model, so it is returned rather than logged.
    """
    from . import booklet_blocks as blocks_doc
    from . import booklet_extract as extract

    calls: list[dict] = model_calls if model_calls is not None else []
    brief = brief or {}

    from . import booklet_lint as lint

    book_text = "\n".join(pages_text.get(p, "") for p in range(page_start, page_end + 1))
    vocabulary = lint.Vocabulary(book_text)

    def model(**kwargs) -> dict:
        topic_title = kwargs.get("title") or ""
        source_text = (kwargs.get("text") or "")[:12000]
        want = max(1, int(kwargs.get("want") or 1))
        for attempt in (1, 2):
            calls.append({"call": "paragraph", "topic": topic_title, "attempt": attempt,
                          "paragraphs_wanted": want})
            prompt = prompts.PARAGRAPH_PROMPT.format(
                title_ar=title_ar,
                topic_title=topic_title,
                brief=spec.brief_text(brief),
                source_text=source_text,
            )
            if want > 1:
                prompt += (
                    f"\n\nاكتب {want} فقرات، كل فقرة عن جزء مختلف من النص: "
                    "تعريف، خاصية، مثال، تحذير، مقارنة. ما تكررش نفس الفكرة في فقرتين، "
                    "ولو النص مش كفاية لجزء منهم اكتب اللي تقدر عليه بس."
                )
            got = llm.complete_json(
                prompt,
                system=prompts.PARAGRAPH_SYSTEM,
                max_tokens=1200 + 500 * max(0, want - 1),
            )
            paragraphs = [
                str(x).strip() for x in (got.get("paragraphs") or []) if str(x).strip()
            ]
            verdict = lint.check_paragraphs(paragraphs, vocabulary)
            if verdict["ok"]:
                return {"paragraphs": paragraphs}
            # a word the book does not have, in a sentence a student is meant to
            # learn from: ask again rather than print it
            calls[-1]["rejected"] = verdict["bad"]
        return {"paragraphs": []}

    drops: list[dict] = []
    # The depth floor, decided before the chapter is cut: a 24-page unit with six
    # topics owes four paragraphs each. It is a floor against the source, not a
    # licence to pad — a topic whose pages support two writes two and says so.
    min_paragraphs = 1
    if page_budget:
        candidates = sum(
            1 for seg in (segments or [])
            if seg.get("kind") == "heading"
            and page_start <= (seg.get("page") or 0) <= page_end
            and extract.is_topic_heading(seg.get("text") or "")
        ) or 1
        min_paragraphs = max(1, round(int(page_budget) / candidates))
    topics, paragraph_calls = extract.chapter_blocks(
        title=title_ar,
        pages=pages_text,
        page_start=page_start,
        page_end=page_end,
        segments=segments,
        model=model,
        brief=brief,
        max_topics=max_topics,
        reuse_book_prose=reuse_book_prose,
        min_paragraphs=min_paragraphs,
        drops=drops,
    )

    questions: list[dict] = []
    want = int(brief.get("questions_per_chapter") or 0)
    plan = None
    if page_budget and not want:
        # the budget decides how much a chapter carries, not the source's length —
        # but only up to what the book can actually answer
        facts = sum(
            len(b.get("items") or []) + len(b.get("rows") or []) + len(b.get("paragraphs") or [])
            for t in topics
            for b in t["blocks"]
        )
        # the book's own worked examples: «مثال», «نشاط», «تمرين» are how an
        # Egyptian textbook marks one, and a revision booklet needs them
        examples = sum(
            1 for seg in (segments or [])
            if page_start <= (seg.get("page") or 0) <= page_end
            and _EXAMPLE_LABEL.match((seg.get("text") or "").strip())
        )
        plan = extract.plan_for_budget(page_budget, len(topics), source_facts=facts,
                                       worked_examples=examples)
        want = plan["questions"]
    if want:
        calls.append({"call": "questions", "topic": title_ar})
        body = " ".join(
            str(p)
            for t in topics
            for b in t["blocks"]
            for p in (b.get("paragraphs") or [])
        )[:8000]
        got = llm.complete_json(
            prompts.QUESTIONS_PROMPT.format(
                title_ar=title_ar,
                brief=spec.brief_text(brief),
                body=body or title_ar,
                questions_per_chapter=want,
                question_types="\u060c ".join(brief.get("question_types") or ["short", "mcq"]),
            ),
            system=prompts.WRITE_SYSTEM,
            max_tokens=4096,
        )
        asked = []
        for q in (got.get("questions") or [])[:want]:
            if not isinstance(q, dict):
                continue
            stem = str(q.get("q") or q.get("question") or q.get("stem") or "").strip()
            if not stem:
                # a question with no question in it: the block schema refuses an
                # empty stem, and one empty stem failed a whole chapter at the
                # render step with «questions[0].stem is empty»
                continue
            asked.append((stem, q))
        for i, (stem, q) in enumerate(asked, 1):
            options = [str(o) for o in (q.get("options") or [])]
            questions.append(
                blocks_doc.question(
                    i,
                    "mcq" if options else "short",
                    stem,
                    options=options,
                    answer=str(q.get("a") or ""),
                )
            )

    # A question that cites a page outside this chapter did not come from this
    # chapter. The page number is the cheapest proof of provenance there is: a
    # statistics chapter cannot answer a question about accounting standards, and
    # a citation of page 140 in a chapter that runs 8-23 says so in one field.
    kept_questions = []
    for q in questions:
        page = q.get("page")
        if page is None or page_start <= int(page) <= page_end:
            kept_questions.append(q)
        else:
            drops.append({"dropped": "question", "page": page,
                          "why": f"cites page {page}, outside the chapter {page_start}-{page_end}",
                          "text": str(q.get("q") or "")[:90]})
    questions = kept_questions

    answer_key = " | ".join(
        f"({q['n']}: {q['answer'][:60]})" for q in questions if q.get("answer")
    )
    chapter = blocks_doc.chapter(
        n,
        title_ar,
        topics,
        page_start=page_start,
        page_end=page_end,
        questions=questions,
        answer_key=answer_key,
    )
    return {
        "chapter": chapter,
        "plan": plan,
        "calls": calls,
        "call_count": len(calls),
        "paragraph_calls": paragraph_calls,
        # what the book offered and the engine refused to print, and why: a table
        # whose words do not verify is dropped, and the drop is not silent
        "drops": drops,
        "extracted_topics": sum(
            1 for t in topics if any(b.get("source") == "extract" for b in t["blocks"])
        ),
        "topics": len(topics),
    }
