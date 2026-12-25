"""The planner: the step that decides what a chapter teaches before it is written.

Everything before this module turns a PDF into text. This is the first step that
turns text into teaching, and it is deliberately its own call with its own
output, because the alternative (letting the writer decide the order while it
writes) produces a chapter that follows the book's page order and drops whatever
sat in the middle.

What it emits, and why each field is load-bearing:

    thesis           one sentence the whole chapter must serve. The writer sees
                     it first, so a section that does not serve it is visibly
                     out of place.
    topics[]         the units of teaching, in teaching order, each with the
                     pages it rests on. `importance` is what makes "do not drop
                     important ideas" checkable: every core topic must come back
                     from the writer as a section.
    page_budget      pages per topic, summing to the chapter's page target. The
                     six pages are allocated before a word is written, so the
                     writer cannot spend four pages on the introduction.
    assessment_focus topics the questions must cover.
    unanswerable[]   topics the book cannot support. These become the refusal
                     state, not an invented explanation.

The planner is also the cheapest place to fail: if the model returns something
that does not validate, `fallback_plan` builds a usable plan from the understand
step's own output, and the chapter is still written. A planner outage must not
cost a chapter, and must never silently degrade into book order.
"""

from __future__ import annotations

import re

from . import booklet_prompts as prompts
from . import llm

IMPORTANCE = ("core", "supporting", "context")
MIN_TOPICS, MAX_TOPICS = 3, 9


class PlanError(ValueError):
    """The plan is unusable and the caller should fall back or repair."""


# ---------------------------------------------------------------------------
# Building


def build_plan(
    *,
    n: int,
    title_ar: str,
    page_start: int,
    page_end: int,
    understanding: dict,
    brief: dict,
    spine: list[dict] | None = None,
    question_topics: list[str] | None = None,
) -> dict:
    """One model call: read the understanding, decide the teaching order."""
    from . import booklet_spec as spec

    raw = llm.complete_json(
        prompts.PLAN_PROMPT.format(
            n=n,
            title_ar=title_ar,
            page_start=page_start,
            page_end=page_end,
            brief=spec.prose_brief_text(brief),
            chapter_pages=chapter_pages(brief),
            spine=spine_text(spine),
            understanding=_compact(understanding),
            question_topics="، ".join(question_topics or []) or "لا شيء بعد",
        ),
        system=prompts.PLAN_SYSTEM,
        max_tokens=4096,
    )
    plan = normalize(raw, n=n, title_ar=title_ar, page_start=page_start, page_end=page_end)
    found = problems(plan, page_start=page_start, page_end=page_end, brief=brief)
    if found:
        raise PlanError("; ".join(found))
    return plan


def fallback_plan(
    *,
    n: int,
    title_ar: str,
    page_start: int,
    page_end: int,
    understanding: dict,
    brief: dict,
) -> dict:
    """A usable plan without a second call, from the understand step alone.

    Order is the book's, which is the thing the planner exists to improve, so the
    result is marked `source: "fallback"` and the docs say so. It is still a
    complete plan: topics, importance, budget, and the same validation.
    """
    ideas = [i for i in (understanding.get("main_ideas") or []) if isinstance(i, dict)]
    topics: list[dict] = []
    for index, idea in enumerate(ideas[:MAX_TOPICS]):
        text = str(idea.get("idea") or "").strip()
        if not text:
            continue
        page = _int(idea.get("page"), page_start)
        topics.append(
            {
                "id": f"t{len(topics) + 1}",
                "title": text[:90],
                "pages": [page],
                "importance": "core" if index < 3 else "supporting",
                "prereq": [],
                "why_it_matters": str(idea.get("why") or "").strip()[:200],
                "misconception": "",
            }
        )
    if not topics:
        topics = [
            {
                "id": "t1",
                "title": title_ar,
                "pages": [page_start],
                "importance": "core",
                "prereq": [],
                "why_it_matters": "",
                "misconception": "",
            }
        ]
    target = chapter_pages(brief)
    plan = {
        "n": n,
        "title_ar": title_ar,
        "thesis": (understanding.get("main_ideas") or [{}])[0].get("why") or title_ar,
        "topics": topics,
        "scope": {"included": [t["id"] for t in topics], "excluded": []},
        "page_budget": {},
        "assessment_focus": [t["id"] for t in topics if t["importance"] == "core"],
        "unanswerable": [],
        "source": "fallback",
    }
    plan["page_budget"] = _split_budget([t["id"] for t in topics], target)
    return normalize(plan, n=n, title_ar=title_ar, page_start=page_start, page_end=page_end)


def plan_from_understanding(
    understanding: dict,
    *,
    n: int,
    title_ar: str,
    page_start: int,
    page_end: int,
    brief: dict,
) -> dict:
    """The plan the reading call already wrote, or the one built from it.

    The planner used to be a second model call whose only input was the first
    call's own summary: it re-read the chapter second hand, at the price of a
    request per chapter, to decide something the reader already knew. The reader
    now returns `plan` in the same object, so this takes that plan when it holds
    up and otherwise builds the fallback - never a third call. `source` says which
    of the two a chapter got, because they are not the same quality and a
    question about the teaching order should be answerable from the chapter.
    """
    raw = understanding.get("plan") if isinstance(understanding, dict) else None
    if isinstance(raw, dict) and raw.get("topics"):
        try:
            plan = normalize(dict(raw), n=n, title_ar=title_ar,
                             page_start=page_start, page_end=page_end)
            found = problems(plan, page_start=page_start, page_end=page_end, brief=brief)
        except PlanError:
            found = ["the plan in the reading did not parse"]
        if not found:
            # `normalize` calls any plan it is given "model"; the useful question
            # is whether this chapter got the plan its reading wrote or the
            # fallback, so the source says which.
            plan["source"] = "understand"
            return plan
    return fallback_plan(
        n=n, title_ar=title_ar, page_start=page_start, page_end=page_end,
        understanding=understanding if isinstance(understanding, dict) else {}, brief=brief,
    )


def _compact(payload: dict, limit: int = 12000) -> str:
    import json

    text = json.dumps(payload, ensure_ascii=False)
    return text[:limit]


def spine_text(spine: list[dict] | None) -> str:
    if not spine:
        return "لا يوجد"
    return "، ".join(f"فصل {c['n']}: {c['title_ar']} (ص {c['page_start']}-{c['page_end']})" for c in spine[:24])


def chapter_pages(brief: dict) -> int:
    total = int(brief.get("pages") or 0)
    chapters = max(1, int(brief.get("chapters") or 12))
    if not total:
        return 6
    return max(2, min(10, round(total / chapters)))


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Normalising and checking


def normalize(plan: dict, *, n: int, title_ar: str, page_start: int, page_end: int) -> dict:
    """Coerce whatever came back into the shape the rest of the chain expects.

    Every field is repaired rather than trusted: a model that returns pages as
    strings, an importance it invented, or topics without ids still produces a
    plan the writer can use, and `problems()` is what decides whether it is good
    enough to ship.
    """
    if not isinstance(plan, dict):
        raise PlanError("plan is not an object")

    topics: list[dict] = []
    seen_ids: set[str] = set()
    raw_topics = plan.get("topics") if isinstance(plan.get("topics"), list) else []
    for item in raw_topics[:MAX_TOPICS]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        topic_id = re.sub(r"[^a-z0-9_]", "", str(item.get("id") or "").lower()) or f"t{len(topics) + 1}"
        while topic_id in seen_ids:
            topic_id = f"{topic_id}_{len(topics) + 1}"
        seen_ids.add(topic_id)
        # A page outside the chapter is not quietly pulled into range: an invented
        # reference is the failure this whole chain exists to catch, so it stays in
        # the plan and `problems()` rejects it. Only an empty list gets the
        # chapter's first page, because a topic with no page cannot be checked.
        pages = [p for p in (_int(x, -1) for x in (item.get("pages") or [])) if p > 0] or [page_start]
        importance = str(item.get("importance") or "supporting").lower()
        topics.append(
            {
                "id": topic_id,
                "title": title[:120],
                "pages": sorted(set(pages))[:3],
                "importance": importance if importance in IMPORTANCE else "supporting",
                "prereq": [str(x) for x in (item.get("prereq") or []) if str(x).strip()][:4],
                "why_it_matters": str(item.get("why_it_matters") or "").strip()[:300],
                "misconception": str(item.get("misconception") or "").strip()[:300],
            }
        )

    # teaching order: what the model said, then document order for the rest
    order = {}
    raw_order = plan.get("teach_order") or []
    if isinstance(raw_order, list):
        for index, topic_id in enumerate(raw_order):
            order[str(topic_id)] = index
    for index, topic in enumerate(topics):
        topic["teach_order"] = order.get(topic["id"], index)
    topics.sort(key=lambda t: t["teach_order"])
    for index, topic in enumerate(topics):
        topic["teach_order"] = index

    budget = plan.get("page_budget") if isinstance(plan.get("page_budget"), dict) else {}
    clean_budget = {}
    for topic in topics:
        value = budget.get(topic["id"])
        if value is None:
            continue
        pages = _int(value, 0)
        if pages > 0:
            clean_budget[topic["id"]] = pages

    scope = plan.get("scope") if isinstance(plan.get("scope"), dict) else {}
    unanswerable = []
    for item in plan.get("unanswerable") or []:
        if isinstance(item, dict) and str(item.get("topic") or "").strip():
            unanswerable.append(
                {"topic": str(item["topic"]).strip()[:120], "why": str(item.get("why") or "").strip()[:300]}
            )

    return {
        "n": n,
        "title_ar": str(plan.get("title_ar") or title_ar)[:120],
        "thesis": str(plan.get("thesis") or "").strip()[:400],
        "topics": topics,
        "scope": {
            "included": [str(x) for x in (scope.get("included") or [t["id"] for t in topics])],
            "excluded": [
                {"topic": str(e.get("topic") or "")[:120], "why": str(e.get("why") or "")[:200]}
                for e in (scope.get("excluded") or [])
                if isinstance(e, dict)
            ][:6],
        },
        "page_budget": clean_budget,
        "assessment_focus": [str(x) for x in (plan.get("assessment_focus") or []) if str(x).strip()][:8],
        "unanswerable": unanswerable,
        "source": str(plan.get("source") or "model"),
    }


def problems(plan: dict, *, page_start: int, page_end: int, brief: dict) -> list[str]:
    """What would make this plan unsafe to write from. Empty list means good."""
    found: list[str] = []
    topics = plan.get("topics") or []
    if len(topics) < MIN_TOPICS:
        found.append(f"topics: {len(topics)} < {MIN_TOPICS}")
    if not str(plan.get("thesis") or "").strip():
        found.append("thesis is empty")
    if not any(t["importance"] == "core" for t in topics):
        found.append("no core topic")
    for topic in topics:
        pages = topic.get("pages") or []
        if not pages:
            found.append(f"{topic['id']}: no page")
        outside = [p for p in pages if not (page_start <= p <= page_end)]
        if outside:
            found.append(f"{topic['id']}: pages {outside} outside {page_start}-{page_end}")
        if not topic.get("title"):
            found.append(f"{topic['id']}: no title")
    ids = {t["id"] for t in topics}
    for topic in topics:
        unknown = [p for p in topic.get("prereq") or [] if p not in ids]
        if unknown:
            found.append(f"{topic['id']}: prereq {unknown} not in plan")
    target = chapter_pages(brief)
    budget = plan.get("page_budget") or {}
    if budget:
        total = sum(budget.values())
        if abs(total - target) > 1:
            found.append(f"page_budget sums to {total}, target {target}")
        missing = ids - set(budget)
        if missing:
            found.append(f"page_budget missing {sorted(missing)}")
    return found


def _split_budget(topic_ids: list[str], target: int) -> dict[str, int]:
    """Split pages across topics, front-loading the remainder onto core ones."""
    if not topic_ids:
        return {}
    base = max(1, target // len(topic_ids))
    budget = {topic_id: base for topic_id in topic_ids}
    remainder = target - base * len(topic_ids)
    index = 0
    while remainder > 0:
        budget[topic_ids[index % len(topic_ids)]] += 1
        remainder -= 1
        index += 1
    return budget


def fix_budget(plan: dict, target: int) -> dict:
    """Make the budget sum to the target, keeping the model's proportions."""
    topics = plan.get("topics") or []
    if not topics:
        return plan
    budget = dict(plan.get("page_budget") or {})
    core = [t["id"] for t in topics if t["importance"] == "core"] or [t["id"] for t in topics]
    for topic in topics:
        budget.setdefault(topic["id"], 1)
    total = sum(budget.values())
    while total > target:
        # A pass that cannot reduce anything must end the loop. Every core topic
        # sitting at 1 with the target below the topic count is the ordinary case
        # for a plan with more topics than pages, and without this the `while`
        # spins forever with no output: on a tenth of a core that is a job that
        # hangs after its last model call, prints nothing, and looks exactly like
        # a wedged worker. It cost every chapter written tonight.
        changed = False
        for topic_id in reversed(core):
            if total <= target:
                break
            if budget[topic_id] > 1:
                budget[topic_id] -= 1
                total -= 1
                changed = True
        if not changed:
            break
    while total < target:
        for topic_id in core:
            if total >= target:
                break
            budget[topic_id] += 1
            total += 1
    plan["page_budget"] = budget
    return plan


def writer_view(plan: dict) -> str:
    """The plan as the writer's prompt sees it: order, budget, and the reason."""
    lines = [f"الفكرة الحاكمة للفصل: {plan['thesis']}", "", "أقسام الفصل بالترتيب (اكتب قسم لكل بند):"]
    budget = plan.get("page_budget") or {}
    for topic in plan.get("topics") or []:
        pages = "، ".join(str(p) for p in topic["pages"])
        share = budget.get(topic["id"])
        extra = []
        if share:
            extra.append(f"نحو {share} صفحة")
        if topic["importance"] == "core":
            extra.append("أساسي")
        if topic.get("why_it_matters"):
            extra.append(f"ليه: {topic['why_it_matters']}")
        if topic.get("misconception"):
            extra.append(f"غلط شائع لازم تتجنبه: {topic['misconception']}")
        lines.append(f"- {topic['title']} (ص {pages}) " + (" | ".join(extra) if extra else ""))
    if plan.get("scope", {}).get("excluded"):
        dropped = "، ".join(f"{e['topic']} ({e['why']})" for e in plan["scope"]["excluded"])
        lines.append(f"\nمستبعد من الفصل: {dropped}")
    if plan.get("unanswerable"):
        missing = "، ".join(f"{u['topic']} ({u['why']})" for u in plan["unanswerable"])
        lines.append(f"\nالكتاب مبيغطيش: {missing}. اكتب إن الكتاب مبيتناولش دي بدل ما تخترع.")
    return "\n".join(lines)
