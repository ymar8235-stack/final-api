"""What may enter the store, and why the rest may not.

A booklet built on request is a draft: the next run replaces it, and a defect
costs one bad download. A chapter in the store is *the* chapter - it is served to
every student of that book for as long as the entry lives, so a defect that used
to cost one student now costs the whole library, permanently, and nobody is left
to notice it. That is the whole reason this file exists.

The verifier answers one question: **is this chapter grounded in the book?** This
answers a different one: **is this chapter complete enough to be the only copy we
ever serve?** A chapter can be perfectly grounded and still be unfit to keep -
grounded prose that teaches four of the plan's six objectives is a chapter nobody
should be handed twice.

The checks are the defects seen on real pages, not a wish list:

  every topic in the plan has a section
      a plan that says «العرض والطلب» and a chapter that never teaches it: the
      student gets a booklet that promises more than it covers.
  the question count meets the threshold
      thirteen of fifteen is a question bank; four of fifteen is a chapter that
      ran out of room, and the next run might not.
  no section is a one-sentence fragment
      twenty one-sentence lines on a page read as a summary dump and leave a
      third of the page empty. It is also the shape that repeats itself.
  every question has an answer with a page
      a question the student cannot check is a question that teaches him to
      doubt the booklet.
  nothing is printed twice
      the same objective or question twice on one page, which `drop_duplicates`
      should already have removed - this is the belt, because the store is
      forever.
  the chapter has sections at all
      a chapter with a plan and no prose is not thin, it is empty.

What this gate cannot see: the page. A definitions card clipped off the bottom of
the page, a table that renders past the margin, a heading over nothing - those
live in the PDF, not in the chapter. They are not left to an eye either: the
renderer can walk the laid-out boxes and assert that every one of them sits
inside the content box, which is the same class of check as the ones above and
just as deterministic. That check belongs to whoever owns `to_pdf_balanced`; this
file owns the contract, so `admit()` takes its verdict as `render=` and refuses
on it. **A chapter is admitted when it passes these checks and its render passes
the bounds check. Two gates, one verdict.**
"""

from __future__ import annotations

import re

from . import booklet_verify as verify

# Below this a chapter has no question bank at all, whatever the brief asked for:
# the hybrid path lifts the book's own questions, and this book's chapter carried
# thirteen of the fifteen asked.
MIN_QUESTIONS = 5

# How much of the brief's question count has to arrive. Not all of it: the book
# supplies the questions and the book does not always have fifteen. Thirteen of
# fifteen passes, four of fifteen does not.
QUESTION_SHARE = 0.6

# A topic title has to be at least this long before "one contains the other" is
# allowed to mean "taught": a three-letter title matches half the chapter.
MIN_TITLE_CHARS = 8


# Pairs that mean the opposite of each other. Small on purpose: this is a
# deterministic check for one defect, not a thesaurus, and a word that only
# sometimes means the opposite of another would make it wrong.
OPPOSITE_PAIRS = (
    ("طردي", "عكسي"),
    ("طرديا", "عكسيا"),
    ("موجب", "سالب"),
    ("موجبه", "سالبه"),
    ("يزيد", "ينقص"),
    ("زياده", "نقصان"),
    ("اعلي", "اقل"),
    ("اكبر", "اصغر"),
    ("صحيح", "خطا"),
)

# «تام/ضعيف» is deliberately NOT in that list, and it is the pair that taught me
# why the list has to stay small: «الارتباط التام» and «الارتباط الضعيف» are two
# different things described in two different sentences, not one claim and its
# negation, and folding them would refuse a chapter that is right. A pair belongs
# here only when one word is the opposite of the other in every sentence that
# carries it.

_CITATION = re.compile(r"\(\s*ص\s*[٠-٩0-9]+\s*\)")

# A contradiction this check can see is a *label* stated one way and then the
# other: «يسمى الارتباط طرديًا» and «يسمى الارتباط عكسيًا». The verb is what makes
# it a label rather than a property, and without it the check refuses chapters that
# are right - the real statistics chapter says both «القيمة ١ هي أعلى قيمة
# للارتباط الطردي» and «... للارتباط العكسي», and both are true, because 1 is the
# maximum for either sign. Folding those two would cost the chapter for nothing.
_NAMING = ("يسمي", "تسمي", "يعتبر", "تعتبر", "يعرف", "تعرف", "يطلق", "تطلق",
           "معناه", "معناها")


def _sentences(chapter: dict) -> list[tuple[str, str]]:
    """(where, normalised sentence) for every sentence of prose in the chapter."""
    out: list[tuple[str, str]] = []
    blocks: list[tuple[str, str]] = []
    for index, section in enumerate(chapter.get("sections") or []):
        if not isinstance(section, dict):
            continue
        paragraphs = section.get("explanation") or []
        if isinstance(paragraphs, str):
            paragraphs = [paragraphs]
        blocks.append((f"sections[{index}]", " ".join(str(p) for p in paragraphs)))
    for index, point in enumerate(chapter.get("points") or []):
        if isinstance(point, dict) and point.get("text"):
            blocks.append((f"points[{index}]", str(point["text"])))
    for index, item in enumerate(chapter.get("definitions") or []):
        if isinstance(item, dict) and item.get("text"):
            blocks.append((f"definitions[{index}]", str(item["text"])))
    for where, text in blocks:
        clean = _CITATION.sub(" ", text)
        for sentence in re.split(r"(?<=[.!؟])\s+", clean):
            sentence = verify.normalize(sentence)
            if len(sentence.split()) >= 5:
                out.append((where, sentence))
    return out


def contradictions(chapter: dict, limit: int = 6) -> list[dict]:
    """Two statements that are the same apart from an opposite pair.

    The defect this exists for, read off page 2 of a real chapter:

        «إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان، يسمى
          الارتباط طرديًا (ص ٨).»
        «إذا تغير أحد المتغيرين نحو الزيادة واتجه الآخر نحو النقصان، يسمى
          الارتباط عكسيًا (ص ٨).»

    Same condition, opposite labels, one line apart, and the first one teaches the
    opposite of the truth. No semantics are needed to catch it: strip the page
    citation, normalise, and if two sentences become identical once an opposite
    pair is folded to one side, one of them is wrong and the chapter cannot be the
    copy we keep. Which one is right is not this function's business - a chapter
    that contains both is refused either way.
    """
    sentences = _sentences(chapter)
    folded: dict[str, tuple[str, str]] = {}
    found: list[dict] = []
    for where, sentence in sentences:
        if not any(word in sentence for word in _NAMING):
            continue
        shape = sentence
        used = []
        for left, right in OPPOSITE_PAIRS:
            if left in shape or right in shape:
                used.append((left, right))
                shape = shape.replace(left, "\u0000").replace(right, "\u0000")
        if not used:
            continue
        if shape in folded:
            first_where, first_sentence = folded[shape]
            if first_sentence != sentence:
                found.append(
                    {
                        "code": "contradicts_itself",
                        "where": where,
                        "detail": (
                            f"«{sentence[:70]}» says the opposite of "
                            f"{first_where}: «{first_sentence[:70]}»"
                        ),
                    }
                )
        else:
            folded[shape] = (where, sentence)
        if len(found) >= limit:
            break
    return found


def questions_required(brief: dict | None) -> int:
    """How many questions a chapter needs to be worth storing."""
    asked = int((brief or {}).get("questions_per_chapter") or 0)
    if asked <= 0:
        return MIN_QUESTIONS
    return max(MIN_QUESTIONS, round(asked * QUESTION_SHARE))


def _title(text) -> str:
    return verify.normalize(str(text or ""))


def _taught(topic_title: str, section_titles: list[str]) -> bool:
    """Whether some section teaches this topic.

    Exact match first, then containment, because a topic split across two sections
    comes back titled «قسم 1 (١ من ٢)» and a topic the writer renamed keeps the
    plan's words in its own title. Containment is only trusted above
    MIN_TITLE_CHARS, since a short title is a substring of everything.
    """
    want = _title(topic_title)
    if not want:
        return False
    for title in section_titles:
        if title == want:
            return True
    if len(want) < MIN_TITLE_CHARS:
        return False
    return any(want in title or title in want for title in section_titles if title)


_ARABIC_WORD = re.compile(r"[\u0621-\u064A]+")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def _arabic_body(text: str) -> bool:
    """Whether a line belongs in an Arabic booklet.

    The student's rule is Arabic only, with English on a term and nowhere else. A
    definition or a point that is mostly Latin words is a sentence the writer
    took from somewhere the book never said, and a student reading four of them
    stops reading the booklet.
    """
    body = str(text or "")
    return len(_ARABIC_WORD.findall(body)) >= len(_LATIN_WORD.findall(body))


def _page_inside(page, start, end) -> bool | None:
    """Whether a cited page is this chapter's, or None when the chapter has no span."""
    try:
        page = int(page)
    except (TypeError, ValueError):
        return None
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    # one page of slack each way, the same window the verifier reads: a writer
    # citing the page before the span is still citing a page it read
    return start - 1 <= page <= end + 1


def _section_sentences(section: dict) -> int:
    paragraphs = section.get("explanation") or []
    if isinstance(paragraphs, str):
        paragraphs = [paragraphs]
    text = " ".join(str(p) for p in paragraphs)
    return int(verify.readability_metrics(text)["sentences"])


def admit(
    chapter: dict,
    *,
    plan: dict | None = None,
    brief: dict | None = None,
    render: dict | None = None,
    findings: list[dict] | None = None,
) -> dict:
    """Whether this chapter may be stored, and every reason it may not.

    Returns the verdict as a plain object so it can be written to the ops row or
    into the store entry beside the chapter it describes:

        {"admitted": bool,
         "reasons": [{"code": ..., "where": ..., "detail": ...}],
         "checks": {...the numbers it was decided on...}}

    `render` is the renderer's bounds verdict, `{"ok": bool, "problems": [...]}`.
    Omitted means "not rendered yet", which is not a pass: a caller that stores on
    an unrendered chapter is storing something nobody has looked at, and the
    `checks` say `"rendered": False` so the row shows it.

    `reasons` is empty when admitted. A caller that stores anyway has to ignore a
    non-empty list, which is exactly the kind of thing a reviewer can see.
    """
    chapter = chapter if isinstance(chapter, dict) else {}
    plan = plan if isinstance(plan, dict) else (chapter.get("plan") or {})
    sections = [s for s in (chapter.get("sections") or []) if isinstance(s, dict)]
    questions = [q for q in (chapter.get("questions") or []) if isinstance(q, dict)]
    topics = [t for t in (plan.get("topics") or []) if isinstance(t, dict)]
    section_titles = [_title(s.get("title")) for s in sections]
    reasons: list[dict] = []

    if sections and not topics:
        # Completeness cannot be checked without a plan, and a chapter with prose
        # and no plan is a chapter whose objectives nobody wrote down. In a store
        # that is served for as long as the entry lives, "we cannot check it" is a
        # refusal, not a pass.
        reasons.append(
            {
                "code": "plan_missing",
                "where": "plan.topics",
                "detail": "the chapter has sections and no plan topics to check them against",
            }
        )

    if not sections:
        reasons.append(
            {
                "code": "no_sections",
                "where": "sections",
                "detail": "the chapter has a plan and no prose",
            }
        )

    for index, topic in enumerate(topics):
        title = str(topic.get("title") or "")
        if not _taught(title, section_titles):
            reasons.append(
                {
                    "code": "topic_not_taught",
                    "where": f"plan.topics[{index}]",
                    "detail": f"«{title[:60]}» is planned and no section teaches it",
                }
            )

    for index, section in enumerate(sections):
        if _section_sentences(section) > 1:
            continue
        # One sentence is a fragment unless the section carries something else
        # that teaches: a worked example or a comparison table makes the sentence
        # a lead-in, not the whole section.
        if section.get("example") or section.get("table"):
            continue
        reasons.append(
            {
                "code": "fragment_section",
                "where": f"sections[{index}]",
                "detail": (
                    f"«{str(section.get('title') or '')[:40]}» is one sentence with "
                    "no example and no table"
                ),
            }
        )

    need = questions_required(brief or {})
    if len(questions) < need:
        reasons.append(
            {
                "code": "too_few_questions",
                "where": "questions",
                "detail": f"{len(questions)} questions, {need} required",
            }
        )

    # Definitions and points are the two fields nothing checked. They are printed
    # in the student's booklet beside everything that was checked, so a definition
    # in English with a page that does not hold reads exactly like a definition
    # that does - and the store is for as long as the entry lives.
    #
    # The page rule allows the same one-page window the verifier reads. The
    # language rule allows an English term: the book's own glossary prints
    # «Correlation» and «Regression», and a term is a heading, which the student's
    # rule allows in English. What it does not allow is the definition itself.
    start, end = chapter.get("page_start"), chapter.get("page_end")
    for field, code in (("definitions", "definition"), ("points", "point")):
        for index, item in enumerate([i for i in (chapter.get(field) or []) if isinstance(i, dict)]):
            body = str(item.get("text") or "").strip()
            if body and not _arabic_body(body):
                reasons.append(
                    {
                        "code": f"{code}_not_arabic",
                        "where": f"{field}[{index}].text",
                        "detail": (
                            f"«{body[:60]}» is not Arabic: a {code} is written from "
                            "the book's own words, and the book is Arabic"
                        ),
                    }
                )
            inside = _page_inside(item.get("page"), start, end)
            if inside is False:
                reasons.append(
                    {
                        "code": f"{code}_page_outside",
                        "where": f"{field}[{index}].page",
                        "detail": (
                            f"{code} cites page {item.get('page')}, outside the "
                            f"chapter {start}-{end}"
                        ),
                    }
                )

    for index, question in enumerate(questions):
        answer = str(question.get("a") or "").strip()
        page = question.get("page")
        if not answer:
            reasons.append(
                {
                    "code": "question_without_answer",
                    "where": f"questions[{index}]",
                    "detail": "no answer",
                }
            )
        elif not isinstance(page, int) or isinstance(page, bool) or page < 1:
            reasons.append(
                {
                    "code": "question_without_answer",
                    "where": f"questions[{index}]",
                    "detail": "an answer with no page to check it against",
                }
            )

    seen: dict[str, str] = {}
    for name, key in (("questions", "q"), ("points", "text")):
        for index, item in enumerate(chapter.get(name) or []):
            if not isinstance(item, dict):
                continue
            marker = _title(item.get(key))
            if not marker:
                continue
            if marker in seen:
                reasons.append(
                    {
                        "code": "printed_twice",
                        "where": f"{name}[{index}]",
                        "detail": f"the same text is already at {seen[marker]}",
                    }
                )
            else:
                seen[marker] = f"{name}[{index}]"

    reasons.extend(contradictions(chapter))

    # The reader's findings, which the caller has already checked against the
    # chapter's own text: a finding whose quotes are not in the chapter never
    # reaches here, so anything in this list is a sentence that is really in the
    # booklet and really wrong.
    for finding in (findings or [])[:5]:
        if not isinstance(finding, dict):
            continue
        reasons.append(
            {
                "code": "contradicts_or_unsupported",
                "where": "sections",
                "detail": (
                    f"«{str(finding.get('statement') or '')[:80]}» — "
                    f"{str(finding.get('why') or finding.get('against') or '')[:100]}"
                ),
            }
        )

    if render is not None:
        problems = [p for p in (render.get("problems") or []) if p]
        if render.get("ok") is False or problems:
            reasons.append(
                {
                    "code": "render_out_of_bounds",
                    "where": "pdf",
                    "detail": "; ".join(str(p)[:120] for p in problems[:3])
                    or "the renderer refused the page",
                }
            )

    return {
        "admitted": not reasons,
        "reasons": reasons,
        "checks": {
            "rendered": render is not None,
            "topics": len(topics),
            "sections": len(sections),
            "questions": len(questions),
            "questions_required": need,
            # the two fields that had no count of their own: a chapter with no
            # definitions reads the same as one whose definitions were refused
            "definitions": len([d for d in (chapter.get("definitions") or []) if isinstance(d, dict)]),
            "points": len([p for p in (chapter.get("points") or []) if isinstance(p, dict)]),
            "fragment_sections": sum(
                1
                for index in range(len(sections))
                if any(r["where"] == f"sections[{index}]" for r in reasons)
            ),
        },
    }


def why_not(verdict: dict, limit: int = 4) -> str:
    """The reasons as one line, for a log or an ops row. Never for a student."""
    reasons = [r for r in (verdict or {}).get("reasons") or [] if isinstance(r, dict)]
    if not reasons:
        return ""
    shown = "; ".join(f"{r['code']} at {r['where']}: {r['detail']}" for r in reasons[:limit])
    return shown + (f" (+{len(reasons) - limit} more)" if len(reasons) > limit else "")
