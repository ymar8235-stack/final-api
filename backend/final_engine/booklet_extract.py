"""Fill blocks from the book before asking a model.

The writer used to produce a chapter in ~10 calls: one to understand, one to plan,
one per section, one for the intro, one for the questions, then repairs. A booklet
of nine chapters at that rate is ~100 calls, which is why a student would need
their own key.

Most of what his booklet prints is already in the book. Definitions are sentences
of the form «المصطلح: تعريفه». Comparison tables are tables in the book. Lists are
lists in the book. So the cheap path is: lift those with rules, and call a model
only for a topic the book leaves unexplained, and for the one-line note.

This module is the rules. It returns blocks and a count of the model calls the
chapter would still need, so the cost is visible before anything is spent.
"""

from __future__ import annotations

import re

from . import booklet_blocks as B

# «تعريف علم الاقتصاد (روبنز): هو العلم الذي…» / «الندرة النسبية vs الندرة المطلقة: …»
_TERM = re.compile(r"^\s*([^:：\n]{3,80}?)\s*[:：]\s*(.{25,})$", re.MULTILINE)
# a numbered item inside a topic: «١. موارد حرة …» / «1. …»
_NUMBERED = re.compile(r"^\s*[(]?[٠-٩0-9]{1,2}[.)]\s+(.{12,})$", re.MULTILINE)
_NUMBERED_RTL = re.compile(r"^\s*[.)]\s*[٠-٩0-9]{1,2}\s+(.{12,})$", re.MULTILINE)
_BULLET = re.compile(r"^\s*[•▪●\-–]\s+(.{12,})$", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!؟])\s+")
_TABLE_MARK = re.compile(r"جدول|وجه المقارنة|المقارنة بين")


_CITATION = re.compile(r"\s*(?:\[[0-9]{1,3}\])+")


def _clean(text: str) -> str:
    text = _CITATION.sub(" ", text or "")
    return B.strip_page_markers(re.sub(r"\s+", " ", text)).strip()


def defs_from_text(text: str, *, limit: int = 6) -> list[dict]:
    """Definition sentences the book already writes as «term: explanation»."""
    out: list[dict] = []
    seen: set[str] = set()
    for term, body in _TERM.findall(text or ""):
        term = _clean(term)
        body = _clean(body)
        if not term or not body or term in seen:
            continue
        # a page marker, a heading with a stray colon, or a numbered list item is
        # not a term: «١. موارد حرة: …» is an item of the list, and lifting it as a
        # definition printed the same line twice
        if len(term.split()) > 6 or term.endswith("؟"):
            continue
        if re.match(r"^[(]?[٠-٩0-9]", term) or term[0] in "•▪●-–":
            continue
        if inline_enumeration(body, min_items=3):
            # the body is an enumeration; the list block is its shape, and
            # keeping it here as well printed the same points twice
            continue
        seen.add(term)
        out.append({"term": term, "text": body})
        if len(out) >= limit:
            break
    return out


# «١.» as printed, and «.١» as a browser sometimes hands it back: the number and
# its dot swap order in a right-to-left run, and a rule that only knows the first
# shape fixes the fixture and not the upload.
_INLINE_ENUM = re.compile(r"(?:^|\s)([٠-٩0-9]{1,2})[.)]\s+")
_INLINE_ENUM_RTL = re.compile(r"(?:^|\s)[.)]\s*([٠-٩0-9]{1,2})\s+")


def inline_enumeration(text: str, *, min_items: int = 3) -> list[str]:
    """«١. … ٢. … ٣. …» inside one paragraph.

    A source printed from a web page keeps the numbers and loses the line breaks,
    so an enumeration arrives as a wall of prose. Enumerations are what a revision
    booklet is made of, so they are cut back out — but only when the numbers run
    1, 2, 3 in order, because years and citation brackets also look like numbers.
    """
    raw = _clean(text)
    marks = list(_INLINE_ENUM.finditer(raw))
    reversed_marks = list(_INLINE_ENUM_RTL.finditer(raw))
    if len(reversed_marks) > len(marks):
        marks = reversed_marks
    if len(marks) < min_items:
        return []
    numbers = [
        m.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")) for m in marks
    ]
    start = next((i for i, n in enumerate(numbers) if n == "1"), None)
    if start is None:
        return []
    run = []
    expected = 1
    for mark, number in zip(marks[start:], numbers[start:]):
        if int(number) != expected:
            break
        run.append(mark)
        expected += 1
    if len(run) < min_items:
        return []
    out = []
    for i, mark in enumerate(run):
        end = run[i + 1].start() if i + 1 < len(run) else len(raw)
        item = raw[mark.end():end].strip(" .،؛")
        if item:
            out.append(item)
    return out


def list_from_text(text: str, *, min_items: int = 3, limit: int = 8) -> list[dict]:
    """A run of numbered or bulleted items — on their own lines or inside one
    paragraph — kept in the book's own order."""
    items = [_clean(m) for m in _NUMBERED.findall(text or "")]
    if len(items) < min_items:
        items = [_clean(m) for m in _NUMBERED_RTL.findall(text or "")]
    if len(items) < min_items:
        items = inline_enumeration(text or "", min_items=min_items)
    if len(items) < min_items:
        items = [_clean(m) for m in _BULLET.findall(text or "")]
    if len(items) < min_items:
        return []
    return [{"text": item} for item in items[:limit]]


def tables_from_segments(segments: list[dict], *, pages: set[int] | None = None) -> list[dict]:
    """The book's own tables, structure and all. No model writes a table here."""
    out: list[dict] = []
    for seg in segments or []:
        page = seg.get("page")
        if pages and page not in pages:
            continue
        table = seg.get("table")
        if not isinstance(table, dict):
            continue
        header = [str(h).strip() for h in (table.get("header") or [])]
        rows = [[str(c).strip() for c in row] for row in (table.get("rows") or []) if row]
        if len(header) < 2 or not rows:
            continue
        if any(len(row) != len(header) for row in rows):
            continue
        caption = str(table.get("caption") or "").strip()
        if not caption:
            first = (seg.get("text") or "")[:120]
            caption = first if _TABLE_MARK.search(first) else ""
        out.append(B.block("table", caption=caption, header=header, rows=rows, axis=True))
    return out


def topic_blocks(
    *,
    title: str,
    text: str,
    segments: list[dict] | None = None,
    pages: set[int] | None = None,
    model=None,
    brief: dict | None = None,
    reuse_book_prose: bool = False,
) -> tuple[list[dict], int]:
    """Blocks for one topic, and how many model calls it cost.

    Order of preference, and it is the whole cost argument:

        the book's tables   -> a table block, no call
        the book's defs     -> a defs block, no call
        the book's lists    -> a list block, no call
        a paragraph the book already writes -> a para block, no call
        otherwise           -> one model call for the paragraph

    `model` is a callable taking a prompt and returning {"paragraphs": [...]}.
    Without one, a topic the book leaves unexplained gets no paragraph and the
    caller sees the call it would have cost in the second return value.
    """
    blocks: list[dict] = []
    calls = 0

    for table in tables_from_segments(segments or [], pages=pages):
        blocks.append(table)

    defs = defs_from_text(text)
    if defs:
        blocks.append(B.block("defs", items=defs))

    items = list_from_text(text)
    if items:
        blocks.append(B.block("list", items=items))

    if not defs and not items:
        sentences = [s.strip() for s in _SENTENCE_END.split(_clean(text)) if len(s.split()) >= 6]
        reused = reuse_book_prose and len(sentences) >= 2
        if reused:
            # only when asked: the book's own sentences, not a paraphrase
            blocks.append(B.block("para", paragraphs=[" ".join(sentences[:4])]))
        elif model is not None:
            calls += 1
            got = model(title=title, text=text, brief=brief or {})
            paragraphs = [str(p).strip() for p in (got.get("paragraphs") or []) if str(p).strip()]
            if paragraphs:
                blocks.append(B.block("para", paragraphs=paragraphs))

    if not blocks:
        blocks.append(B.block("para", paragraphs=[_clean(text)[:400] or title]))
    return blocks, calls


def plan_for_budget(page_budget: int, source_topics: int) -> dict:
    """What a chapter of `page_budget` pages has to carry.

    Density comes from the plan, not from how much text the book happens to hold:
    a thin chapter in a 50-page booklet still owes the student its pages. Topics
    are the book's own headings and cannot be invented or dropped, so the budget
    is spent on the two things that scale — questions, and the depth of the
    explanation each topic gets.
    """
    pages = max(1, int(page_budget or 1))
    topics = max(1, int(source_topics or 1))
    return {
        "topics": topics,
        # his reference carries 30 questions in about two pages
        "questions": max(4, min(60, round(pages * 12))),
        # a page of revision per topic is the shape of his booklet
        "min_paragraphs_per_topic": 2 if pages >= topics else 1,
    }


def topics_from_segments(
    segments: list[dict],
    *,
    page_start: int,
    page_end: int,
    model=None,
    brief: dict | None = None,
    reuse_book_prose: bool = False,
    max_topics: int = 8,
) -> tuple[list[dict], int]:
    """Cut a chapter at its own headings, in document order.

    A block belongs to the **nearest heading before it**, not to the first heading
    in the chapter. The page that made this necessary filed the five objectives of
    accounting under «تاريخ المحاسبة», because the enumeration sat in the chapter's
    first chunk; a booklet that files a list under the wrong topic teaches the
    wrong association, and nothing about the page looks wrong.
    """
    ordered = sorted(
        (seg for seg in (segments or []) if isinstance(seg, dict)),
        key=lambda seg: (seg.get("page") or 0, seg.get("reading_order") or 0, seg.get("order_index") or 0),
    )
    groups: list[dict] = []
    current: dict | None = None
    for seg in ordered:
        page = seg.get("page")
        if page is None or page < page_start or page > page_end:
            continue
        if seg.get("kind") == "heading":
            current = {"title": _clean(seg.get("text"))[:90], "pages": set(), "text": []}
            groups.append(current)
            continue
        if current is None:
            # content before the first heading still belongs to the chapter
            current = {"title": "", "pages": set(), "text": []}
            groups.append(current)
        current["pages"].add(page)
        if seg.get("kind") in ("paragraph", "list_item", "figure", "table"):
            current["text"].append(seg.get("text") or "")
    # a heading with no content under it is a section title for the next one
    groups = [g for g in groups if g["text"] or g["pages"]]

    topics: list[dict] = []
    calls = 0
    for group in groups[:max_topics]:
        title = group["title"] or _clean(" ".join(group["text"]))[:60]
        blocks, cost = topic_blocks(
            title=title,
            text="\n".join(group["text"]),
            segments=segments,
            pages=group["pages"],
            model=model,
            brief=brief,
            reuse_book_prose=reuse_book_prose,
        )
        calls += cost
        topics.append(B.topic(len(topics) + 1, title, blocks))
    return topics, calls


def chapter_blocks(
    *,
    title: str,
    pages: dict[int, str],
    page_start: int,
    page_end: int,
    segments: list[dict] | None = None,
    model=None,
    brief: dict | None = None,
    max_topics: int = 6,
    reuse_book_prose: bool = False,
) -> tuple[list[dict], int]:
    """A whole chapter of topics, and the model calls it needed.

    Topics are cut from the book's own headings where it has them; otherwise the
    chapter's pages are cut into equal spans, which is what a numbered textbook
    page allows without a model deciding the order.
    """
    headings = [seg for seg in (segments or []) if seg.get("kind") == "heading"]
    if headings:
        return topics_from_segments(
            segments,
            page_start=page_start,
            page_end=page_end,
            model=model,
            brief=brief,
            reuse_book_prose=reuse_book_prose,
            max_topics=max_topics,
        )

    span = list(range(page_start, page_end + 1))
    if not span:
        return [], 0
    per = max(1, round(len(span) / max(1, min(max_topics, len(span)))))
    chunks = [span[i:i + per] for i in range(0, len(span), per)]

    topics: list[dict] = []
    calls = 0
    for n, chunk in enumerate(chunks, 1):
        text = "\n".join(pages.get(p, "") for p in chunk)
        # the number is the topic's place in the part and belongs in the data
        topic_title = _first_heading(text) or title
        blocks, cost = topic_blocks(
            title=topic_title,
            text=text,
            segments=segments,
            pages=set(chunk),
            model=model,
            brief=brief,
            reuse_book_prose=reuse_book_prose,
        )
        calls += cost
        topics.append(B.topic(n, topic_title, blocks))
    return topics, calls


def _first_heading(text: str) -> str:
    for line in (text or "").splitlines():
        line = _clean(line)
        # two words is a heading in Arabic («تاريخ المحاسبة»); requiring three
        # pushed a real heading into the fallback title
        if 2 <= len(line.split()) <= 12 and not line.endswith((".", "،", ":")):
            return line[:90]
    return ""
