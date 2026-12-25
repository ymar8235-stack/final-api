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
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from . import booklet as extract
from . import booklet_admission as admission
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
                brief=spec.prose_brief_text(brief),
                chapter_pages=planner.chapter_pages(brief),
                spine=planner.spine_text(spine),
                chapter_text=window_text,
            ),
            system=prompts.UNDERSTAND_SYSTEM,
            max_tokens=3000,
        ))
    understanding = readings[0] if len(readings) == 1 else merge_understandings(readings, title_ar=title_ar)
    _plan_clock = time.time()
    if plan is None:
        # The reading call plans the chapter it just read: it is the only call that
        # has the chapter, and a separate planner re-read its own summary for a
        # request per chapter. A windowed chapter has several readings and no
        # single plan, so it falls back to the plan the merged reading supports.
        plan = planner.plan_from_understanding(
            understanding, n=n, title_ar=title_ar,
            page_start=page_start, page_end=page_end, brief=brief,
        )
    print(f"[booklet] plan_from_understanding {time.time() - _plan_clock:.1f}s", flush=True)
    _plan_clock = time.time()
    plan = planner.fix_budget(plan, max(2, round(brief.get("pages", 0) / max(1, brief.get("chapters", 12))) or 6))
    skeleton = planner.writer_view(plan)
    print(f"[booklet] fix_budget+writer_view {time.time() - _plan_clock:.1f}s", flush=True)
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
        # The row moves before the call and after it, not only at the section
        # boundary. A call has its own timeout, so no single call can hang - but a
        # chain of five of them inside one section is five minutes of silence, and
        # silence is indistinguishable from a wedge: a chapter sat at «writing,
        # 10%» for half an hour tonight while it was working perfectly. `beat()`
        # touches the row so "no progress in fifteen minutes" means what it says.
        beat(topic_title)
        section = llm.complete_json(
            prompts.SECTION_PROMPT.format(
                n=n,
                title_ar=title_ar,
                brief=spec.prose_brief_text(brief),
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
        beat(topic_title)
        section.setdefault("title", topic_title)
        section.setdefault("page", lo)
        section["_model"] = llm.used_model()
        return section

    def beat(topic_title: str = "") -> None:
        """Touch the row so a slow chain of calls is never mistaken for a dead job.

        The percentage does not move: this is a heartbeat, not progress, and a
        number that jumps around while the work has not advanced is its own lie.
        The timestamp is the signal, and the call count is in `llm.calls()` for
        whoever writes the row.
        """
        if on_progress:
            on_progress("writing", 10 + int(55 * len(sections) / total_topics))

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
        except llm.LLMBudgetExhausted:
            # The pool is dry. Swallowing it here produced a chapter with missing
            # sections that still reported «done»: the caller has to see the
            # reason and park the job, not ship half a chapter.
            raise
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
                brief=spec.prose_brief_text(brief),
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
                brief=spec.prose_brief_text(brief),
                body=_compact({"intro": frame.get("intro"), "points": frame.get("points")}, limit=6000),
                questions_per_chapter=brief.get("questions_per_chapter", 10),
                question_types="، ".join(brief.get("question_types") or ["short"]),
                mcq_floor=int(brief.get("mcq_floor") or spec.MCQ_FLOOR),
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
        if _only_item_level(report):
            # The whole-chapter rewrite is the most expensive call in the pipeline
            # and the one that never landed on these models: the profile caps
            # output at about 4,000 tokens, a chapter with tables and questions
            # does not fit, and the truncation dropped the chapter after a call
            # that could not have worked. Item failures have a repair that costs a
            # few hundred tokens, so they go straight there.
            report["whole_chapter_repair"] = "skipped: item-level failures"
            break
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

    # Two statements that cannot both be true are worse than any style defect: a
    # student who reads only the wrong one learns the opposite of the truth. The
    # chapter gets one repair against the book's own table and definitions; if that
    # does not settle it, the store refuses it and a person looks.
    from . import booklet_admission as admission

    findings = admission.contradictions(chapter)
    if findings:
        chapter, report = _repair_contradiction(
            chapter, findings,
            pages_map=pages_map, source_pages=page_end, brief=brief,
        )
        if report.get("contradiction_unresolved"):
            report.setdefault("warnings", []).append(
                {
                    "code": "contradiction",
                    "where": "sections",
                    "detail": report["contradiction_unresolved"],
                    "fix": "مراجعة بشرية: الجملتين متناقضتين والكتاب مش بيحسم",
                    "severity": "warn",
                }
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


# A blocking failure on a single question, point or definition. Those are the
# failures a targeted repair can fix, and the ones the whole-chapter rewrite must
# not be paid for.
ITEM_LEVEL = re.compile(r"^(questions|points|definitions)\[\d+\]")


def _only_item_level(report: dict) -> bool:
    """Whether every blocking failure is an item, not a claim in the prose."""
    blocking = [f for f in (report.get("blocking") or []) if isinstance(f, dict)]
    return bool(blocking) and all(
        ITEM_LEVEL.match(str(f.get("where") or "")) for f in blocking
    )


def _repair_blocking_items(
    chapter: dict,
    report: dict,
    *,
    title_ar: str,
    pages_map: dict[int, str],
    source_pages: int,
    brief: dict,
) -> tuple[dict, dict]:
    """Repair only the questions, points and definitions the verifier refused.

    One call, carrying every failing item with the reason it failed and no chapter
    text. The chapter used to be re-sent with each list, which was three calls
    that each paid for the same twenty-four thousand characters to fix a figure -
    and the failing item already carries its page, while the verifier's reason
    names what the book says there. A repair that needs the whole chapter to fix
    three questions is a repair that is really a rewrite.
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
    payload = []
    for name, indices in groups.items():
        items = chapter.get(name) or []
        for index in sorted(indices):
            if index >= len(items) or not isinstance(items[index], dict):
                continue
            payload.append(
                {
                    "list": name,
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
        return chapter, report
    try:
        got = llm.complete_json(
            prompts.ITEM_FIX_PROMPT.format(
                title_ar=title_ar,
                items=_compact(payload, limit=8000),
            ),
            system=prompts.ITEM_FIX_SYSTEM,
            max_tokens=3000,
        )
    except (llm.LLMError, llm.LLMNotConfigured):
        return chapter, report
    # An answer that names no list is read as the only list that was sent: one
    # group is the common case, and the model has no reason to repeat it.
    only = next(iter(groups)) if len(groups) == 1 else ""
    for entry in got.get("items") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("list") or entry.get("name") or entry.get("which") or only)
        if name not in ITEM_LISTS:
            continue
        try:
            index = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        items = chapter.get(name) or []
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


def chapter_prose(chapter: dict) -> str:
    """The chapter's prose as one string, for quoting against and for the reader."""
    parts = [str(chapter.get("intro") or "")]
    for section in chapter.get("sections") or []:
        if isinstance(section, dict):
            parts.append(str(section.get("title") or ""))
            parts.extend(str(p) for p in (section.get("explanation") or []))
    for item in chapter.get("points") or []:
        if isinstance(item, dict):
            parts.append(str(item.get("text") or ""))
    for item in chapter.get("definitions") or []:
        if isinstance(item, dict):
            parts.append(f"{item.get('term') or ''} {item.get('text') or ''}")
    return "\n".join(p for p in parts if p.strip())


def adversary(
    chapter: dict,
    *,
    source_text: str,
    max_tokens: int = 2000,
) -> tuple[list[dict], int]:
    """One reader whose job is to find what is wrong. Returns (findings, discarded).

    The gate that cannot be written with string comparison: a definition with a
    condition missing, a rule stated backwards in words that share nothing with
    its contradiction. It is also the gate most likely to do harm, so a finding is
    kept only when **both quotes are verbatim substrings of the chapter**. A model
    that half-remembers a sentence and calls it a contradiction cannot stop a
    chapter from being stored, because its quote is not in the text.

    The findings are advisory until real chapters say otherwise: they are recorded
    on every chapter, and only a finding whose quotes both check out is allowed to
    refuse one.
    """
    prose = chapter_prose(chapter)
    if len(prose.split()) < 40:
        return [], 0
    try:
        got = llm.complete_json(
            prompts.ADVERSARY_PROMPT.format(
                chapter_text=prose[:9000],
                source_text=(source_text or "")[:9000],
            ),
            system=prompts.ADVERSARY_SYSTEM,
            max_tokens=max_tokens,
        )
    except (llm.LLMError, llm.LLMNotConfigured):
        return [], 0
    body = verify.normalize(prose)
    findings: list[dict] = []
    discarded = 0
    for entry in got.get("findings") or []:
        if not isinstance(entry, dict):
            continue
        statement = " ".join(str(entry.get("statement") or "").split())
        against = " ".join(str(entry.get("against") or "").split())
        quoted = verify.normalize(statement)
        if len(quoted) < 25 or quoted not in body:
            discarded += 1
            continue
        # A contradiction names another sentence, and that sentence has to be in
        # the chapter too - both quotes checked is the whole defence against a
        # model inventing a pair. An "unsupported" finding names a page or gives a
        # reason instead, and there is nothing to look up, so only the statement
        # itself is checked.
        if str(entry.get("kind") or "") == "contradiction":
            other = verify.normalize(against)
            if len(other) >= 25 and other not in body:
                discarded += 1
                continue
        findings.append(
            {
                "statement": statement[:200],
                "kind": str(entry.get("kind") or "")[:20],
                "against": against[:200],
                "why": str(entry.get("why") or "")[:200],
            }
        )
    return findings, discarded


def _contradiction_evidence(chapter: dict) -> str:
    """The book's own material in this chapter: its tables and its definitions.

    A contradiction inside the chapter is usually settled by something else in the
    chapter - the table that says direct means both move the same way. Sending the
    two sentences alone asks the model to pick a favourite; sending the evidence
    lets it point at the line that decides.
    """
    parts: list[str] = []
    for section in chapter.get("sections") or []:
        table = (section or {}).get("table") if isinstance(section, dict) else None
        if not isinstance(table, dict):
            continue
        header = " | ".join(str(h) for h in (table.get("header") or []))
        rows = " / ".join(" | ".join(str(c) for c in row) for row in (table.get("rows") or [])[:6])
        if header or rows:
            parts.append(f"جدول: {header} — {rows}")
    for item in (chapter.get("definitions") or [])[:8]:
        if isinstance(item, dict) and item.get("term"):
            parts.append(f"تعريف: {item.get('term')} — {str(item.get('text') or '')[:160]}")
    return _compact("\n".join(parts), limit=4000) if parts else "لا يوجد"


def _repair_contradiction(
    chapter: dict,
    findings: list[dict],
    *,
    pages_map: dict[int, str],
    source_pages: int,
    brief: dict,
) -> tuple[dict, dict]:
    """Fix the wrong half of a contradiction, or leave it for a person.

    The gate refuses a chapter that contradicts itself, and a faithful chapter of a
    book with a typo in it would be refused for ever - a defective chapter turning
    into a permanently unfillable one. So the finding gets one repair: which label
    the book's own table and definitions support, and the wrong sentence rewritten
    with the smallest change. A repair that cannot settle it leaves the chapter as
    it was and says so, and the store refuses it with a reason a person can read.
    """
    from . import booklet_admission as admission

    prior = report = _verify(chapter, pages_map=pages_map, source_pages=source_pages, brief=brief)
    before = copy.deepcopy(chapter)
    fixed_count = 0
    for finding in findings[:2]:
        detail = str(finding.get("detail") or "")
        match = re.match(r"«(.+?)» says the opposite of (\S+): «(.+?)»", detail)
        if not match:
            continue
        first_text, first_where, second_text = match.group(1), match.group(2), match.group(3)
        try:
            got = llm.complete_json(
                prompts.CONTRADICTION_FIX_PROMPT.format(
                    first=first_text,
                    first_where=finding.get("where") or "؟",
                    second=second_text,
                    second_where=first_where,
                    evidence=_contradiction_evidence(chapter),
                ),
                system=prompts.CONTRADICTION_SYSTEM,
                max_tokens=800,
            )
        except (llm.LLMError, llm.LLMNotConfigured):
            break
        wrong = str(got.get("wrong") or "").strip()
        fixed = str(got.get("fixed") or "").strip()
        if not wrong or not fixed:
            # nothing to apply: the book does not settle it, and guessing is how a
            # booklet teaches the wrong label twice instead of once
            report["contradiction_unresolved"] = detail[:200]
            break
        key = verify.normalize(wrong)[:60]
        replaced = False
        for section in chapter.get("sections") or []:
            if not isinstance(section, dict):
                continue
            explanation = section.get("explanation") or []
            for index, paragraph in enumerate(explanation):
                if key and key in verify.normalize(str(paragraph)):
                    explanation[index] = fixed
                    section["explanation"] = explanation
                    replaced = True
                    break
            if replaced:
                break
        if not replaced:
            report["contradiction_unresolved"] = detail[:200]
            break
        fixed_count += 1

    if not fixed_count:
        return before, report
    after = _verify(chapter, pages_map=pages_map, source_pages=source_pages, brief=brief)
    report = _carry(prior, after)
    # `_carry` merges the verifier's own fields, so the counter goes back on after
    # it: a repair that reports nothing repaired reads like a repair that never ran
    report["contradiction_fixed"] = fixed_count
    # the repair has to survive the gate it was made for: a rewrite that leaves a
    # contradiction, or that introduced a claim the book does not carry, is thrown
    # away and the chapter ships as written, refused by the store with its reason
    if admission.contradictions(chapter):
        reverted = _carry(prior, _verify(before, pages_map=pages_map, source_pages=source_pages, brief=brief))
        reverted["contradiction_reverted"] = "still contradicts itself after the repair"
        return before, reverted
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
    """Rewrite the sections the readability rule flagged, in one call.

    Section by section was the shape this started with, and it cost one call per
    flagged section - up to four - to fix sentence length in each. The sections
    are the same failure and the same instruction, so they go in one request: the
    section keeps its page, its example and its table, and only `explanation` is
    replaced.

    The rewrite is still not allowed to cost the chapter. If the new prose
    introduced a claim the book does not carry, the repair is thrown away and the
    chapter ships as it was written, with its long sentence.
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
    targets = [
        (index, section, warned[f"sections[{index}]"])
        for index, section in enumerate(sections)
        if f"sections[{index}]" in warned and isinstance(section, dict)
    ][:MAX_READABILITY_FIXES]
    if not targets:
        return chapter, report
    payload = [
        {
            "index": index,
            "title": section.get("title") or title_ar,
            "page": section.get("page"),
            "explanation": section.get("explanation") or [],
            "failures": [f"{failure.get('detail')} → {failure.get('fix')}"],
        }
        for index, section, failure in targets
    ]
    try:
        got = llm.complete_json(
            prompts.SECTION_FIX_PROMPT.format(
                items=_compact(payload, limit=10000),
                limit=verify.MAX_MEAN_SENTENCE,
            ),
            system=prompts.SECTION_FIX_SYSTEM,
            max_tokens=4000,
        )
    except (llm.LLMError, llm.LLMNotConfigured):
        return chapter, report
    by_index = {index: section for index, section, _f in targets}
    fixed = 0
    for entry in got.get("sections") or []:
        if not isinstance(entry, dict):
            continue
        try:
            index = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        section = by_index.get(index)
        if section is None:
            continue
        explanation = [str(p).strip() for p in (entry.get("explanation") or []) if str(p).strip()]
        if not explanation:
            # an empty rewrite is worse than a long sentence: keep what shipped
            continue
        sections[index] = {**section, "explanation": explanation}
        fixed += 1
    chapter["sections"] = sections
    report = _carry(prior, _verify(chapter, pages_map=pages_map, source_pages=source_pages, brief=brief))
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
    last_page = max((s.get("page") or 0) for s in segments) if segments else None
    first_page = min((int(s.get("page") or 1) for s in spans), default=1)
    if spans_impossible(spans, page_count=last_page):
        # The page numbers disagree with each other, so they are not evidence:
        # chapter 3 starting before chapter 1 ends means neither was read off a
        # contents page. The chapter count and titles are what the parse got
        # right, so the pages are divided from those and nothing is invented.
        spans = even_spans(spans, first_page=first_page, last_page=last_page or first_page)
    return as_partition(spans, last_page=last_page)


def _start(span: dict) -> int:
    """A span's first page, whichever name the caller used for it.

    The resolver's own output calls it `page`; a contents-page parse calls it
    `page_start`. Reading both means a caller can hand either shape in without
    silently getting zero and a chapter that claims every page of the book.
    """
    value = span.get("page")
    if value is None:
        value = span.get("page_start")
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _end(span: dict) -> int:
    value = span.get("page_end")
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def spans_impossible(spans: list[dict], *, page_count: int | None = None) -> bool:
    """Whether the ranges cannot describe this book at all.

    Two failures and only two: a chapter that starts inside the chapter before it,
    and a chapter outside the book. Both mean the range was never read off a
    contents page. **A range that is merely surprising is left alone** - an even
    division of the body would make every chapter worse than the one that was
    mistyped, so the arithmetic fallback never fires on suspicion.
    """
    if spans_overlap(spans):
        return True
    if page_count:
        for span in spans:
            if not isinstance(span, dict):
                continue
            start, end = _start(span), _end(span) or _start(span)
            if start < 1 or end > int(page_count) or end < start:
                return True
    return False


def spans_overlap(spans: list[dict]) -> bool:
    """Whether two chapters claim the same page, or one starts inside another.

    This is the shape that proves a range was guessed rather than read: chapter 1
    at 6-29 and chapter 3 at 25-78 overlap by five pages and cannot both be true.
    """
    ordered = sorted(
        (s for s in spans if isinstance(s, dict)),
        key=lambda s: (_start(s), int(s.get("n") or 0)),
    )
    previous_end = 0
    for span in ordered:
        start = _start(span)
        end = _end(span) or start
        if start <= previous_end:
            return True
        previous_end = max(previous_end, end)
    return False


def even_spans(spans: list[dict], *, first_page: int, last_page: int) -> list[dict]:
    """The same chapters, over pages divided evenly. No model, no guessing.

    When the parsed page numbers contradict each other the honest fallback is not
    a cleverer parse, it is arithmetic: the chapters keep their numbers and
    titles, and the book's body is divided between them. A chapter boundary may be
    a page or two off the book's own, which is a known and visible imprecision -
    unlike a chapter that claims a page range it cannot have.
    """
    ordered = sorted(
        (s for s in spans if isinstance(s, dict)),
        key=lambda s: int(s.get("n") or 0),
    )
    count = max(1, len(ordered))
    first = max(1, int(first_page))
    last = max(first, int(last_page))
    total = last - first + 1
    base, extra = divmod(total, count)
    out: list[dict] = []
    cursor = first
    for index, span in enumerate(ordered):
        size = base + (1 if index < extra else 0)
        end = cursor + max(1, size) - 1
        out.append({**span, "page": cursor, "page_end": min(end, last)})
        cursor = min(end, last) + 1
    if out:
        out[-1]["page_end"] = last
    return out


def as_partition(spans: list[dict], *, last_page: int | None = None) -> list[dict]:
    """Chapters that divide the book, not chapters that each guessed a range.

    A real case, measured: chapter 1 came back as pages 6-29 and chapter 3 as
    25-78, so chapter 3 began four pages before chapter 1 ended and claimed
    fifty-four pages where chapter 1 claimed twenty-four. Two spans like that
    cannot both describe one book, and the overlap is the proof that neither was
    read off a contents page - each was guessed on its own.

    So the ranges are made to be a partition, in three passes:

      - in page order, a chapter never starts before the one before it ends
      - a gap between two chapters belongs to the chapter before it: a book has no
        pages that belong to no chapter
      - the last chapter ends where the book ends, and every chapter keeps at
        least one page

    Chapter *numbers* are left alone. They are what the student asked for, and a
    partition is about pages; renumbering here would rename a chapter under a
    student who is already reading it.
    """
    ordered = sorted(
        (s for s in spans if isinstance(s, dict)),
        key=lambda s: (_start(s), int(s.get("n") or 0)),
    )
    out: list[dict] = []
    cursor = 0
    for span in ordered:
        start = max(1, _start(span) or 1)
        end = max(start, _end(span) or start)
        if out:
            # never begin inside the chapter before it
            start = max(start, cursor)
            end = max(end, start)
        out.append({**span, "page": start, "page_end": end})
        cursor = end + 1
    # a gap belongs to the chapter before it
    for index in range(len(out) - 1):
        gap = int(out[index + 1]["page"]) - int(out[index]["page_end"]) - 1
        if gap > 0:
            out[index]["page_end"] = int(out[index]["page_end"]) + gap
    if out and last_page:
        out[-1]["page_end"] = max(int(out[-1]["page_end"]), int(last_page))
    return sorted(out, key=lambda s: int(s.get("n") or 0))


def question_problem(
    stem: str,
    page,
    page_start: int | None,
    page_end: int | None,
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
    return None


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
            brief=spec.prose_brief_text(brief),
            body=(body or title_ar)[:12000],
            questions_per_chapter=want,
            question_types="\u060c ".join(brief.get("question_types") or ["short", "mcq"]),
            mcq_floor=int(brief.get("mcq_floor") or spec.MCQ_FLOOR),
        ),
        system=prompts.WRITE_SYSTEM,
        max_tokens=4096,
    )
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
        reason = question_problem(stem, page, page_start, page_end)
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
        answer = str(q.get("a") or q.get("answer") or "")
        questions.append(
            {
                "n": len(questions) + 1,
                "kind": "mcq" if options else "short",
                "q": stem,
                "options": options,
                "a": answer,
                "page": page,
                # the app marks a question only with this; without it the paper
                # drops it and nobody is told
                "answer_index": _answer_index(options, answer, q.get("answer_index")) if options else None,
            }
        )
        if len(questions) >= want:
            break
    return questions, dropped


def _answer_index(options: list[str], answer: str, given=None) -> int | None:
    """Which option is the answer, when the model did not say.

    The app's practice paper keeps only a question it can mark: kind mcq, four
    options, an answer_index, a page. Nothing in this engine emitted the index, so
    every MCQ we produced was dropped by the app without a trace. When the model
    gives one, keep it; when it does not, the answer text is matched against the
    options, and a match is a fact rather than a guess. No match means no index,
    and the question stays printable but unmarkable.
    """
    if isinstance(given, int) and 0 <= given < len(options):
        return given
    from ingest import arabic as arabic_text

    want = arabic_text.normalize(str(answer or ""))
    if not want:
        return None
    for position, option in enumerate(options):
        if arabic_text.normalize(str(option or "")) == want:
            return position
    return None


def quiz_shape(questions: list[dict]) -> dict:
    """How many questions the app's practice paper will actually keep.

    Its filter is `kind == "mcq"`, exactly four options, an `answer_index` and a
    `page`, and it drops the rest without a counter. So the row carries both
    numbers: what we produced and what survives, and a contract that drifts shows
    up at fill time instead of at a student's screen.
    """
    items = [q for q in (questions or []) if isinstance(q, dict)]
    ready = [
        q for q in items
        if q.get("kind") == "mcq"
        and isinstance(q.get("options"), list)
        and len(q["options"]) == 4
        and q.get("answer_index") is not None
        and q.get("page") is not None
    ]
    return {
        "produced": len(items),
        "quiz_ready": len(ready),
        "mcq": sum(1 for q in items if q.get("kind") == "mcq"),
    }


def _questions_from_the_book(
    chapter: dict,
    *,
    pages_text: dict[int, str],
    brief: dict,
    want: int,
) -> tuple[dict, int, list[dict], str]:
    """Replace the model's questions with the book's, and never leave none.

    The model explains; the book supplies the questions. If the book's range
    cannot produce a usable set the model's own questions stay, and if it has none
    - because the writer was told not to write any - the model writes them in one
    call on the chapter's own prose. The fourth value says which path produced the
    set, so the record never leaves a chapter with no questions and no reason.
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
    if len(questions) >= 5:
        replaced = dict(chapter)
        replaced["questions"] = questions
        replaced["answer_key"] = " | ".join(
            f"({q['n']}: {q['a'][:60]})" for q in questions if q.get("a")
        )
        return replaced, len(questions), dropped, "book"

    # The book's bank came up short. A chapter with no questions renders, admits,
    # and cannot feed «امتحن نفسك»: a student taps it and the product looks broken.
    # The writer was told not to write any because the book was supposed to supply
    # them, so the fallback is one call, on the chapter's own prose, and the report
    # names which path produced the set.
    existing = [q for q in (chapter.get("questions") or []) if isinstance(q, dict)]
    if len(existing) >= 5:
        return chapter, len(existing), dropped, "model"
    generated, gen_dropped = book_questions(
        title_ar=chapter.get("title_ar") or "",
        body=body,
        brief={**brief, "questions_per_chapter": want},
        want=want,
        page_start=start,
        page_end=end,
    )
    dropped = list(dropped) + list(gen_dropped)
    if generated:
        replaced = dict(chapter)
        replaced["questions"] = generated
        replaced["answer_key"] = " | ".join(
            f"({q['n']}: {q['a'][:60]})" for q in generated if q.get("a")
        )
        return replaced, len(generated), dropped, "model"
    return chapter, 0, dropped, "none"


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
    # The call log starts here, in the engine, and not only in the caller. It is a
    # ContextVar, so it belongs to the thread that makes the calls; a caller that
    # forgets to start it gets `calls() == []`, and then every chapter's cost reads
    # zero - a number that looks like a measurement and is the absence of one.
    # Three times tonight a function existed and its caller never called it, so
    # this is the one place that can be fixed for every caller at once.
    #
    # `neurons_spent()` reading zero is not the same thing: the pool can honestly
    # spend nothing (gemini reports no neurons). Zero because nothing was spent is
    # a fact; zero because nobody counted is a bug, and only the count tells them
    # apart.
    llm.start_calls()

    def _t(label: str, started: float) -> float:
        # Elapsed, not a marker. "entering planning" says where it stopped;
        # "planning 0.3s" against "planning 412s" says whether it is stuck or
        # merely slow, and those are different fixes. On a tenth of a core, slow
        # is the likelier of the two.
        now = time.time()
        print(f"[booklet] {label} {now - started:.1f}s", flush=True)
        return now

    _clock = time.time()
    pages_text = pages_from_segments(segments)
    _clock = _t("pages_from_segments", _clock)
    spans = resolve_chapter_spans(segments, title_ar=title_ar)
    _clock = _t("resolve_chapter_spans", _clock)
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
        _clock = time.time()
        text = chapter_text(pages_text, span["page"], span["page_end"])
        _clock = _t(f"chapter_text chapter {span['n']}", _clock)
        if not text.strip():
            dropped.append({"n": span["n"], "reason": "no readable text"})
            continue
        # What this chapter cost, measured where it was spent. The number decides
        # how many books fit in a day, so it is recorded per chapter and travels
        # with the chapter into the store row.
        cost_before = (len(llm.calls()), llm.neurons_spent())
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
            chapter, lifted, q_dropped, q_source = _questions_from_the_book(
                chapter,
                pages_text=pages_text,
                brief=brief,
                want=int(questions_wanted or brief.get("questions_per_chapter") or 15),
            )
            report["questions_from_book"] = lifted
            # book, model, or none: a chapter that reached the store with no
            # questions is a defect somebody can see in the record
            report["questions_source"] = q_source
            if lifted:
                report["questions_shortfall"] = max(
                    0,
                    int(questions_wanted or brief.get("questions_per_chapter") or 15) - lifted,
                )
            if q_dropped:
                report.setdefault("drops", []).extend(q_dropped)
        chapter["cost"] = {
            "calls": max(0, len(llm.calls()) - cost_before[0]),
            "neurons": max(0, llm.neurons_spent() - cost_before[1]),
        }
        # Whether this chapter is complete enough to be the only copy we ever
        # serve. Recorded on the chapter and not enforced here, because the store
        # is what refuses and it does not exist yet - but a verdict nobody can see
        # is a gate that is not there, and the first fill has to be measured
        # against it before a single chapter is kept.
        # One reader per chapter whose job is to find what is wrong, run here and
        # not inside the writer: it is an admission gate, and the writer's job is
        # to write. Advisory until real chapters say otherwise - every finding is
        # recorded, and only one whose quotes both appear in the chapter is
        # allowed to refuse it.
        findings, discarded = adversary(
            chapter,
            source_text=chapter_text(pages_text, chapter.get("page_start") or 1,
                                     chapter.get("page_end") or 1),
        )
        report["adversary"] = {"findings": findings, "discarded": discarded}
        chapter["admission"] = admission.admit(
            chapter,
            plan=chapter.get("plan") or {},
            brief=brief,
            findings=findings,
        )
        report["admission"] = {
            "admitted": chapter["admission"]["admitted"],
            "why": admission.why_not(chapter["admission"]),
            "checks": chapter["admission"]["checks"],
        }
        chapters.append(chapter)
        if on_chapter:
            on_chapter(chapter)

    chapters.sort(key=lambda c: c.get("n") or 0)
    if not chapters:
        # Every chapter was dropped. A booklet with zero chapters renders as a
        # cover page that says «الفصول: ٠», and a student has to open it to find
        # out there is nothing in it. Fail with a sentence instead.
        raise NothingToShip(dropped)
    # which path produced each chapter's questions, keyed by chapter number
    sources = {
        r.get("chapter"): r.get("questions_source")
        for r in reports
        if r.get("questions_source")
    }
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
            # Every shipped chapter, on every path. A diagnostic that is empty on
            # the common path teaches the next person that the common path has
            # nothing to say, and then they build against the empty shape.
            "questions": [
                {
                    "chapter": c.get("n"),
                    "source": sources.get(c.get("n")) or "written",
                    "count": len(c.get("questions") or []),
                    # the app keeps only these, and drops the rest without a
                    # counter: both numbers belong in the row
                    "quiz_ready": quiz_shape(c.get("questions") or [])["quiz_ready"],
                }
                for c in chapters
            ],
            "readability_fixed": sum(int(r.get("readability_fixed") or 0) for r in reports),
            "duplicates_removed": sum(int(r.get("duplicates_removed") or 0) for r in reports),
            "dropped": dropped,
            # How many chapters are complete enough to keep. The store refuses on
            # this; here it is the number a fill is judged by, because a booklet
            # that shipped with two of five chapters admitted is a booklet that
            # filled two fifths of the library.
            "admitted": sum(
                1 for c in chapters if (c.get("admission") or {}).get("admitted")
            ),
            "not_admitted": [
                {"n": c.get("n"), "why": admission.why_not(c.get("admission") or {})}
                for c in chapters
                if not (c.get("admission") or {}).get("admitted")
            ][:10],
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

    The prose verifier reads `sections`, and the mapping below gives the block
    chapter exactly that shape, so the gate runs here - the same one the prose
    writer's chapters go through, on the same pages. It used to be skipped with
    `verified: False`, which said "nobody read this" about a chapter the gate
    could read, and a store that reads the field treated a checked chapter as
    unchecked. The report carries what the gate actually found.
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
    # The chapter the gate and the store read, derived here and nowhere else. The
    # block writer keeps topics with typed blocks because that is how extraction
    # and the model divide the work; the prose sections are the same material in
    # the shape the gate checks and the store keeps, and the plan is those
    # sections' own names in order. One mapping, called at the point the chapter is
    # returned, so the two shapes cannot disagree - and so a block chapter is not
    # refused for having no plan when its plan is simply its sections.
    from . import booklet_blocks

    prose = booklet_blocks.to_prose_chapter(chapter)
    chapter["sections"] = prose.get("sections") or []
    chapter["plan"] = {
        "thesis": str(chapter.get("thesis") or span.get("title_ar") or ""),
        "topics": [
            {
                "id": f"t{index}",
                "title": str(section.get("title") or ""),
                "pages": [int(section.get("page") or span["page"])],
                "importance": "core",
            }
            for index, section in enumerate(chapter["sections"], 1)
        ],
        "source": "extraction_first",
    }
    printed = sum(
        len(b.get("paragraphs") or []) + len(b.get("items") or []) + len(b.get("rows") or [])
        for topic in chapter.get("topics") or []
        for b in topic.get("blocks") or []
    )
    # Now that the chapter is in prose shape, the gate can read it. The book's own
    # last page is the bound, not the chapter's: a cross-reference to a later page
    # is a correct sentence, and the verifier already tells a cross-reference from
    # a citation that closes a claim.
    gate = _verify(
        chapter,
        pages_map=pages_text,
        source_pages=max(pages_text) if pages_text else int(span["page_end"]),
        brief=brief,
    )
    report = {
        "ok": printed > 0 and not gate.get("blocking"),
        "chapter": span["n"],
        "writer": "extraction_first",
        "verified": True,
        "failures": gate.get("failures") or [],
        "blocking": gate.get("blocking") or [],
        "warnings": gate.get("warnings") or [],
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
                brief=spec.prose_brief_text(brief),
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
                brief=spec.prose_brief_text(brief),
                body=body or title_ar,
                questions_per_chapter=want,
                question_types="\u060c ".join(brief.get("question_types") or ["short", "mcq"]),
                mcq_floor=int(brief.get("mcq_floor") or spec.MCQ_FLOOR),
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
            answer = str(q.get("a") or "")
            questions.append(
                blocks_doc.question(
                    i,
                    "mcq" if options else "short",
                    stem,
                    options=options,
                    answer=answer,
                    # the page the model says the answer is on: it is what lets the
                    # range filter below do the job it advertises
                    page=q.get("page"),
                    answer_index=_answer_index(options, answer, q.get("answer_index")) if options else None,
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
