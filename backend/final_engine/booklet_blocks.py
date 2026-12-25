"""The block schema a booklet is made of, and where each block comes from.

The renderer used to take one shape: a chapter with an `intro`, six `sections` of
flowing prose, and a list of questions at the end. That shape cannot produce the
booklet a student actually trusts — the reference booklet is 20 pages of numbered
topics, definitions, comparison tables, bullet lists, figures, a question bank and
an answer key, and a chapter of it fits in two pages.

So the unit is a **block**, and every block declares where it comes from:

    extract   the book already says it, and a parser can lift it: definitions,
              comparison tables, lists, figures, the questions the book itself
              carries, the answer key
    model     the book does not say it in a usable form: a short explanatory
              paragraph, a note about the common mistake

That distinction is not decoration. A `defs` block that can only be filled by a
model costs a call per topic, and a booklet is ~100 calls; the same block filled
by a rule over a textbook definition is free. The schema exists so the cheap path
is the default and the model is asked only for what it alone can do.

Every block is plain JSON. Nothing here imports the model or the renderer.
"""

from __future__ import annotations

import re
from typing import Any

# What a block is allowed to be, and whether a parser or a model fills it.
BLOCK_SOURCE: dict[str, str] = {
    "defs": "extract",      # [{term, text}] — «تعريف علم الاقتصاد (روبنز): هو العلم…»
    "para": "model",        # [str] — the explanation a book does not write
    "table": "extract",     # comparison table, first column the axis
    "list": "extract",      # bullets, with nested numbered items
    "figure": "extract",    # a chart or diagram the ingest lane already found
    "note": "model",        # one line: the mistake this topic prevents
}

QUESTION_KINDS = ("mcq", "truefalse", "short", "calc", "term")
QUESTION_TAGS = {
    "mcq": "اختيار",
    "truefalse": "صح/خطأ",
    "short": "نظري",
    "calc": "تطبيقي",
    "term": "مصطلح",
}

_REQUIRED: dict[str, tuple[str, ...]] = {
    "defs": ("items",),
    "para": ("paragraphs",),
    "table": ("header", "rows"),
    "list": ("items",),
    "figure": ("caption",),
    "note": ("text",),
}


class SchemaError(ValueError):
    """A booklet document that cannot be drawn. Carries every reason at once."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems[:6]))


def block(kind: str, **fields) -> dict:
    """One block, with the field that says who is allowed to fill it."""
    if kind not in BLOCK_SOURCE:
        raise SchemaError([f"unknown block type {kind!r}"])
    return {"type": kind, "source": BLOCK_SOURCE[kind], **fields}


def topic(n: int, title: str, blocks: list[dict]) -> dict:
    return {"n": n, "title": title, "blocks": blocks}


def question(n: int, kind: str, stem: str, *, options: list[str] | None = None,
             answer: str = "", page=None, answer_index: int | None = None) -> dict:
    """One question, with the page it came from.

    The page is what proves the question belongs to this chapter: a question
    citing page 140 in a chapter that runs 8-23 did not come from that chapter.
    Without it the filter that drops such a question could never fire, which made
    it a comment that looked like a check.
    """
    if kind not in QUESTION_KINDS:
        raise SchemaError([f"unknown question kind {kind!r}"])
    return {"n": n, "kind": kind, "tag": QUESTION_TAGS[kind], "stem": stem,
            "options": list(options or []), "answer": answer, "page": page,
            "answer_index": answer_index}


ORDINALS = ("الأول", "الثاني", "الثالث", "الرابع", "الخامس", "السادس", "السابع",
            "الثامن", "التاسع", "العاشر")


def chapter(n: int, title_ar: str, topics: list[dict], *,
            title_en: str = "", page_start: int | None = None,
            page_end: int | None = None, questions: list[dict] | None = None,
            answer_key: str = "", label: str = "") -> dict:
    return {
        "n": n,
        "label": label or f"الفصل {ORDINALS[n - 1] if 1 <= n <= len(ORDINALS) else n}",
        "title_ar": title_ar,
        "title_en": title_en,
        "page_start": page_start,
        "page_end": page_end,
        "topics": topics,
        "questions": questions or [],
        "answer_key": answer_key,
    }


def part(title: str, chapters: list[dict]) -> dict:
    return {"title": title, "chapters": chapters}


def document(*, title_ar: str, eyebrow: str, subtitle: str, parts: list[dict],
             footer_title: str = "") -> dict:
    return {
        "title_ar": title_ar,
        "eyebrow": eyebrow,
        "subtitle": subtitle,
        "footer_title": footer_title or title_ar,
        "parts": parts,
    }


def validate(doc: dict) -> list[str]:
    """Everything wrong with a document, so a build fails once and says why."""
    problems: list[str] = []
    for key in ("title_ar", "parts"):
        if not doc.get(key):
            problems.append(f"document.{key} is required")
    if not isinstance(doc.get("parts"), list):
        return problems + ["document.parts must be a list"]

    seen_chapters = 0
    for pi, part_doc in enumerate(doc["parts"]):
        where = f"parts[{pi}]"
        if not str(part_doc.get("title") or "").strip():
            problems.append(f"{where}.title is required")
        chapters = part_doc.get("chapters") or []
        if not chapters:
            problems.append(f"{where} has no chapters")
        for ci, ch in enumerate(chapters):
            seen_chapters += 1
            cwhere = f"{where}.chapters[{ci}]"
            if not str(ch.get("title_ar") or "").strip():
                problems.append(f"{cwhere}.title_ar is required")
            topics = ch.get("topics") or []
            if not topics:
                problems.append(f"{cwhere} has no topics")
            for ti, tp in enumerate(topics):
                twhere = f"{cwhere}.topics[{ti}]"
                if not str(tp.get("title") or "").strip():
                    problems.append(f"{twhere}.title is required")
                if not tp.get("blocks"):
                    problems.append(f"{twhere} has no blocks")
                for bi, blk in enumerate(tp.get("blocks") or []):
                    problems.extend(_block_problems(blk, f"{twhere}.blocks[{bi}]"))
            for qi, q in enumerate(ch.get("questions") or []):
                qwhere = f"{cwhere}.questions[{qi}]"
                if q.get("kind") not in QUESTION_KINDS:
                    problems.append(f"{qwhere}.kind {q.get('kind')!r} is not one of {QUESTION_KINDS}")
                if not str(q.get("stem") or "").strip():
                    problems.append(f"{qwhere}.stem is empty")
                if q.get("kind") == "mcq" and len(q.get("options") or []) < 2:
                    problems.append(f"{qwhere} is a multiple choice with no options")
    if not seen_chapters:
        problems.append("the document has no chapters")
    return problems


def _block_problems(blk: Any, where: str) -> list[str]:
    if not isinstance(blk, dict):
        return [f"{where} is not an object"]
    kind = blk.get("type")
    if kind not in BLOCK_SOURCE:
        return [f"{where}.type {kind!r} is not a block type"]
    problems = [
        f"{where}.{field} is required for a {kind} block"
        for field in _REQUIRED[kind]
        if not blk.get(field)
    ]
    if kind == "table":
        header = blk.get("header") or []
        for ri, row in enumerate(blk.get("rows") or []):
            if not isinstance(row, list) or len(row) != len(header):
                problems.append(f"{where}.rows[{ri}] has {len(row or [])} cells for {len(header)} columns")
    if kind == "figure" and not blk.get("figure_id") and not blk.get("spec"):
        problems.append(f"{where} needs a figure_id or a spec to draw")
    return problems


def require(doc: dict) -> dict:
    problems = validate(doc)
    if problems:
        raise SchemaError(problems)
    return doc


# ---------------------------------------------------------------------------
# Extraction-friendly adapters


def from_chapter(ch: dict) -> dict:
    """Today's chapter shape as blocks, so a real chapter can be drawn in the new
    design before the writer changes.

    Not the target shape: it puts every explanation paragraph in a `para` block
    (a model block) because that is what the writer produces today. The point is
    to see the page, not to pretend the cost is solved.
    """
    topics: list[dict] = []
    for i, section in enumerate(ch.get("sections") or [], 1):
        blocks: list[dict] = []
        paragraphs = [str(p).strip() for p in (section.get("explanation") or []) if str(p).strip()]
        if paragraphs:
            blocks.append(block("para", paragraphs=paragraphs))
        table = section.get("table") or None
        if isinstance(table, dict) and table.get("header") and table.get("rows"):
            blocks.append(block("table", caption=table.get("caption") or "",
                                header=list(table["header"]), rows=[list(r) for r in table["rows"]],
                                axis=True))
        example = section.get("example") or None
        if isinstance(example, dict) and example.get("prompt"):
            steps = [str(s) for s in (example.get("steps") or [])]
            blocks.append(block("list", lead=str(example.get("prompt")),
                                items=[{"text": s} for s in steps]))
        topics.append(topic(i, str(section.get("title") or ""), blocks))

    questions = []
    for i, q in enumerate(ch.get("questions") or [], 1):
        options = [str(o) for o in (q.get("options") or [])]
        kind = "mcq" if options else "short"
        questions.append(question(i, kind, str(q.get("q") or ""), options=options,
                                  answer=str(q.get("a") or "")))

    points = [str(p.get("text") or "").strip() for p in (ch.get("points") or []) if p.get("text")]
    defs = [
        {"term": str(d.get("term") or ""), "text": str(d.get("text") or "")}
        for d in (ch.get("definitions") or []) if d.get("term")
    ]
    if defs:
        topics.append(topic(len(topics) + 1, "تعريفات الفصل", [block("defs", items=defs)]))
    if points:
        topics.append(topic(len(topics) + 1, "النقاط الأساسية",
                            [block("list", lead="", items=[{"text": p} for p in points])]))

    answer_key = " | ".join(
        f"({q['n']}: {q['answer'][:80]})" for q in questions if q.get("answer")
    )
    return chapter(
        int(ch.get("n") or 1),
        str(ch.get("title_ar") or ""),
        topics,
        title_en=str(ch.get("title_en") or ""),
        page_start=ch.get("page_start"),
        page_end=ch.get("page_end"),
        questions=questions,
        answer_key=answer_key,
    )


def to_prose_chapter(chapter: dict) -> dict:
    """A block chapter in the shape the one renderer reads.

    There were two renderers, and every defect fixed in the prose one came back
    in the block one: cards overflowing the content box, a citation printed on
    every line instead of once per paragraph, a footer numbering the last page
    zero, a page half empty. Two renderers means fixing the same six defects
    twice, and the second time in front of a student.

    So the block writer keeps its own shape - topics with typed blocks, because
    that is how extraction and the model divide the work - and this adapts it at
    the boundary into the chapter the prose renderer already knows: sections with
    an explanation, definitions, points, one table, and questions.
    """
    sections: list[dict] = []
    definitions: list[dict] = []
    points: list[dict] = []
    for topic in chapter.get("topics") or []:
        explanation: list[str] = []
        table = None
        page = None
        for blk in topic.get("blocks") or []:
            kind = blk.get("type")
            page = page or blk.get("page")
            if kind == "para":
                explanation.extend(str(p).strip() for p in (blk.get("paragraphs") or []) if str(p).strip())
            elif kind == "note":
                text = str(blk.get("text") or "").strip()
                if text:
                    explanation.append(text)
            elif kind == "list":
                items = [str(i).strip() for i in (blk.get("items") or []) if str(i).strip()]
                explanation.extend(items)
                points.extend({"text": i, "page": blk.get("page")} for i in items)
            elif kind == "defs":
                for item in blk.get("items") or []:
                    term = str(item.get("term") or "").strip()
                    text = str(item.get("text") or "").strip()
                    if term and text:
                        definitions.append({"term": term, "text": text, "page": blk.get("page")})
                        explanation.append(f"{term}: {text}")
            elif kind == "table" and table is None:
                table = {
                    "caption": str(blk.get("caption") or topic.get("title") or ""),
                    "header": [str(c) for c in (blk.get("header") or [])],
                    "rows": [[str(c) for c in row] for row in (blk.get("rows") or [])],
                    "page": blk.get("page"),
                }
        if not explanation and not table:
            continue
        # A section's page is the page its material came from, and the gate refuses
        # a section whose page is not a number. `None` was reaching it: the key
        # existed and carried nothing, so a chapter that rendered perfectly was
        # refused at admission for a page the writer never filled. The fallbacks
        # are the topic's own first page, then the chapter's opening page - both
        # real pages of this chapter, and never a number nobody can check.
        page = page or topic.get("page") or chapter.get("page_start")
        sections.append(
            {
                "title": topic.get("title") or "",
                "page": page,
                "explanation": explanation,
                "example": None,
                "table": table,
            }
        )
    questions = [
        {
            "n": q.get("n"),
            "kind": q.get("kind") or "short",
            "q": q.get("stem") or q.get("q") or "",
            "options": list(q.get("options") or []),
            "a": q.get("answer") or q.get("a") or "",
            "page": q.get("page"),
            "answer_index": q.get("answer_index"),
        }
        for q in chapter.get("questions") or []
    ]
    return {
        "n": chapter.get("n"),
        "title_ar": chapter.get("title_ar") or "",
        "title_en": chapter.get("title_en") or "",
        "page_start": chapter.get("page_start"),
        "page_end": chapter.get("page_end"),
        "intro": "",
        "sections": sections,
        "points": points,
        "definitions": definitions,
        "questions": questions,
        "answer_key": chapter.get("answer_key") or "",
    }


def arabic_count(n: int, forms: tuple[str, str, str, str]) -> str:
    """A count the way Arabic counts: singular, dual, plural, then the accusative.

    `forms` is (singular, dual, plural 3-10, accusative 11-99), e.g.
    ("سؤال", "سؤالان", "أسئلة", "سؤالاً"). «١ سؤالاً» is not Arabic, and a booklet
    that writes it in its own header is the first thing a student notices.
    """
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    singular, dual, few, many = forms
    if n == 0:
        return f"لا {few}"
    if n == 1:
        return f"{singular} واحد"
    if n == 2:
        return dual
    if 3 <= n <= 10:
        return f"{n} {few}"
    if 11 <= n <= 99:
        return f"{n} {many}"
    return f"{n} {singular}"


def strip_page_markers(text: str) -> str:
    """«(ص 1)» belongs in the data, not on the printed line.

    His booklet carries no page decorations inside a table cell or a sentence; the
    reference to the book lives beside the topic, once. Removing the marker here
    keeps it in the block's data for the app and out of the page for the printer.
    """
    return re.sub(
        r"\s*\((?:ص|صفحة)\s*[٠-٩0-9]+(?:\s*[،,\-–]\s*[٠-٩0-9]+)*\s*\)",
        "",
        text or "",
    ).strip()
