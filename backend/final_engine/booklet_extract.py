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

import collections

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


_LABEL_HEADINGS = {
    "تعريف", "تعريف:", "مثال", "مثال:", "نشاط", "نشاط:", "ملاحظة", "ملاحظات",
    "تمرين", "تمارين", "تدريب", "مقدمة", "مقدمة:", "أهداف", "الوحدة", "الفصل",
    "تقويم", "أسئلة", "المفاهيم", "مصطلحات",
}


_EXERCISE_START = re.compile(
    r"^(أوجد|اوجد|بيّن|بين|احسب|ناقش|اكتب|ضع|أكمل|اختر|ارسم|مثل|عدد|اوجد|استنتج|قارن)\b"
)


def is_topic_heading(text: str) -> bool:
    """Whether a `heading` segment names a topic a student would revise.

    The segmenter calls a lot of things headings: the labels a textbook repeats on
    every page («تعريف», «مثال», «نشاط»), a column of numbers pulled out of a table,
    a fragment of a sentence that happened to be bold. Cutting the chapter at every
    one of those gives a booklet whose topics are called «نشاط» — on the statistics
    book, 46 "headings" in a 24-page unit, most of them labels. A topic heading has
    to carry a name: at least two words, no table columns in it, and not one of the
    words the book repeats on every page.
    """
    raw = text or ""
    if "\t" in raw:
        return False  # a row of a table, not a title
    t = _clean(raw).strip(" .:،-")
    if len(t) < 6 or t in _LABEL_HEADINGS:
        return False
    if re.fullmatch(r"[\d\s.,،\-–()]+", t):
        return False
    if "=" in t:
        return False  # an equation, whatever the segmenter thought
    arabic = len(re.findall(r"[\u0600-\u06FF]", t))
    if arabic < len(t) * 0.5:
        return False  # «ب س+ C = ص» is a formula with Arabic letters in it, not a title
    if t.startswith("(") or t[:1].isdigit():
        return False  # a fragment lifted out of a worked example
    if _EXERCISE_START.match(t):
        return False  # «أوجد معادلة خط الانحدار» is a question, not a topic name
    if len(t.split()) > 9:
        return False  # a sentence the segmenter made bold
    return len(t.split()) >= 2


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


_TABLE_LABEL = re.compile(r"^(جدول|شكل)\s*\(?\s*\d")
_BOTTOM_OF_PAGE = 620.0
_TOP_OF_PAGE = 170.0


def _table_grid(table: dict) -> tuple[list[str], list[list[str]]]:
    """The table as the reader sees it: a header row and the rows under it.

    The segmenter gives `cells` (the content), a `header` when it recognised one,
    and `rows`/`cols` as counts — not as data. Reading `rows` as a list of rows is
    how a book with 117 tables produced none of them.
    """
    raw = table.get("cells")
    if not raw and isinstance(table.get("rows"), list):
        raw = table.get("rows")  # older shape: rows held the data itself
    cells = [[str(c).strip() for c in row] for row in (raw or []) if row]
    header = [str(h).strip() for h in (table.get("header") or [])]
    if header:
        body = cells
        if body and body[0] == header:
            body = body[1:]  # the header repeats as the first row
    elif cells:
        header, body = cells[0], cells[1:]
    else:
        return [], []
    width = len(header)
    if width < 2:
        return [], []
    body = [row for row in body if len(row) == width]
    return header, body


def _bbox(seg: dict) -> tuple[float, float, float, float]:
    bb = seg.get("bbox") or [0.0, 0.0, 0.0, 0.0]
    try:
        return (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
    except (IndexError, TypeError, ValueError):
        return (0.0, 0.0, 0.0, 0.0)


def merge_split_tables(segments: list[dict]) -> list[dict]:
    """Stitch a table that runs off one page and on at the top of the next.

    The extractor's table ids are page-scoped (p0016t1, then p0017t1), so a table
    that crosses a page break arrives as two tables with no shared id and no
    inherited header. Printed as they arrive, one table becomes two — the second
    without a header row, which is a grid of numbers with nothing naming them.

    A continuation is only claimed when the geometry says so: the first table
    ends in the bottom band of its page, the next begins in the top band of the
    following page, both pages are neighbours, the column counts agree, and no
    heading sits between them. Anything less and the two tables stay separate
    tables, because joining two unrelated tables is worse than printing one short.
    """
    out = [dict(s) for s in (segments or []) if isinstance(s, dict)]
    by_page: dict[int, list[int]] = {}
    for i, seg in enumerate(out):
        if seg.get("kind") == "table":
            by_page.setdefault(seg.get("page"), []).append(i)

    merged: list[int] = []
    for page in sorted(p for p in by_page if isinstance(p, int)):
        nxt = page + 1
        if nxt not in by_page:
            continue
        first_i, next_i = by_page[page][-1], by_page[nxt][0]
        if first_i in merged or next_i in merged:
            continue
        a, b = out[first_i], out[next_i]
        ta, tb = a.get("table") or {}, b.get("table") or {}
        ha, ra = _table_grid(ta)
        hb, rb = _table_grid(tb)
        if not ha or not hb or len(ha) != len(hb):
            continue
        if _bbox(a)[3] < _BOTTOM_OF_PAGE or _bbox(b)[1] > _TOP_OF_PAGE:
            continue
        if any(s.get("kind") == "heading" for s in out[first_i + 1:next_i]):
            continue
        table = dict(ta)
        table["header"] = ha
        table["cells"] = [ha] + ra + rb
        table["merged_from"] = [ta.get("table_id"), tb.get("table_id")]
        table["rows"] = len(ra) + len(rb)
        a["table"] = table
        merged.append(next_i)

    return [s for i, s in enumerate(out) if i not in merged]


def book_vocabulary(segments: list[dict]) -> set[str]:
    """Every word the book writes in its running text.

    Used to tell a cell that reads right from one the segmenter handed over
    backwards: on page 16 of the statistics book «ضعيف» arrives as «فيعض».
    """
    vocab: set[str] = set()
    for seg in segments or []:
        if seg.get("kind") in ("paragraph", "heading", "list_item", "table_row"):
            for w in (seg.get("text") or "").split():
                vocab.add(w.strip(".:،؛()[]"))
    return vocab


def repair_reversed(cell: str, vocab: set[str]) -> tuple[str, bool]:
    """Turn «فيعض» back into «ضعيف» — but only when the book itself proves it.

    A cell is repaired only when it is absent from the book's own vocabulary and
    its mirror image is present. Anything else is left exactly as it arrived:
    guessing at a word in a table of numbers is how a booklet teaches the wrong
    figure.
    """
    c = (cell or "").strip()
    if not c or c in vocab or not any("\u0621" <= ch <= "\u064A" for ch in c):
        return cell, False
    rev = c[::-1]
    if rev in vocab:
        return rev, True
    words = c.split()
    if len(words) > 1:
        flipped = " ".join(w[::-1] for w in reversed(words))
        if flipped in vocab or all(w[::-1] in vocab for w in words):
            return flipped, True
    return cell, False


def tables_from_segments(segments: list[dict], *, pages: set[int] | None = None,
                         vocab: set[str] | None = None,
                         drops: list | None = None) -> list[dict]:
    """The book's own tables, structure and all. No model writes a table here."""
    vocab = book_vocabulary(segments or []) if vocab is None else vocab
    out: list[dict] = []
    for seg in merge_split_tables(segments or []):
        page = seg.get("page")
        if pages and page not in pages:
            continue
        if seg.get("kind") not in (None, "table"):
            continue  # table_row segments carry the same table; the table segment owns it
        table = seg.get("table")
        if not isinstance(table, dict):
            continue
        header, rows = _table_grid(table)
        if not header or not rows:
            continue
        # Every header cell has to name its column. The segmenter sometimes hands
        # the first body row over as the header, and a table whose columns are
        # named «٧٠ ٤٠ ٥٠» is a grid of numbers under no headings at all.
        if not all(re.search(r"[A-Za-z\u0621-\u064A]{2,}", h) for h in header):
            if drops is not None:
                drops.append({"dropped": "table", "page": page,
                              "why": "header does not name its columns", "header": header[:6]})
            continue

        # A pipe in a cell means the cell is a flattened row, not a cell: a line of
        # running text glued into the grid. Worse than no table.
        # A header whose words read backwards in the book's own text is ambiguous:
        # «قاسلا» is «الساق» mirrored, and the running text carries the same
        # corruption, so no repair can be proven. Ambiguous is not printable.
        ambiguous = [c for row in [header] + rows for c in row
                     if c in vocab and len(c) > 2 and c[::-1] in vocab]
        if ambiguous:
            if drops is not None:
                drops.append({"dropped": "table", "page": page,
                              "why": "header words read backwards in the book too",
                              "header": ambiguous[:4]})
            continue

        # Column order: in an RTL table whose first column is a name, the row must
        # start with the name. When most rows start with a number and end with a
        # word, the segmenter handed the row over in the wrong direction, and the
        # class ends up printed in the count column.
        def is_word(c: str) -> bool:
            return bool(re.search(r"[A-Za-z\u0621-\u064A]{2,}", c or ""))

        def is_number(c: str) -> bool:
            return bool(re.search(r"[\d\u0660-\u0669]", c or "")) and not is_word(c)

        if is_word(header[0]) and rows:
            reversed_rows = sum(1 for r in rows if r and is_number(r[0]) and is_word(r[-1]))
            if reversed_rows * 2 > len(rows):
                if drops is not None:
                    drops.append({"dropped": "table", "page": page,
                                  "why": "columns are in the wrong order",
                                  "row": rows[0][:6]})
                continue

        flat = [c for row in [header] + rows for c in row if "|" in c]
        if flat:
            if drops is not None:
                drops.append({"dropped": "table", "page": page,
                              "why": "a cell holds a flattened row", "cell": flat[0][:80]})
            continue
        caption = str(table.get("caption") or "").strip()
        if not caption:
            first = (seg.get("text") or "")[:120]
            caption = first if _TABLE_LABEL.search(first) else ""
        fixed = 0
        header, rows = [list(r) for r in (header,)], [[c for c in row] for row in rows]
        header = header[0]
        for i, h in enumerate(header):
            header[i], did = repair_reversed(h, vocab)
            fixed += int(did)
        for row in rows:
            for i, c in enumerate(row):
                row[i], did = repair_reversed(c, vocab)
                fixed += int(did)
        # A table whose words do not verify against the book's own vocabulary is
        # not printed. The segmenter hands over some cells backwards and some with
        # the columns reversed; a grid of numbers under the wrong heading teaches
        # the wrong figure, and nothing on the page looks wrong.
        arabic_cells = [c for row in [header] + rows for c in row
                        if any("\u0621" <= ch <= "\u064A" for ch in c) and len(c) > 2]
        unknown = [c for c in arabic_cells if c not in vocab]
        # Zero tolerance, not a threshold: a repair either works or it does not, and
        # a table where some words are still mirrored is not a table a student can
        # read. One mirrored word per row is enough to make the grades wrong.
        # Only judgeable against a book: with a handful of words there is nothing
        # to check against, and a table is not dropped for that.
        if len(vocab) >= 20 and unknown:
            if drops is not None:
                drops.append({
                    "dropped": "table", "page": page,
                    "why": "words do not verify against the book",
                    "unknown": unknown[:5],
                })
            continue
        block = B.block("table", caption=caption, header=header, rows=rows, axis=True)
        if fixed:
            block["cells_repaired"] = fixed
        out.append(block)
    return out


_OUTWARD = re.compile(
    r"(تأمل|لاحظ|انظر|راجع)\s+(المخطط|الشكل|الجدول|الرسم)"
    r"|(المخطط|الشكل|الجدول|الرسم)\s+ال(آتي|تالي|آتية|تالية)"
    r"|كما\s+في\s+(الشكل|الجدول|المخطط|الأمثلة|المثال)"
    r"|(تأمل|لاحظ|انظر|راجع)\s+(الأمثلة|المثال|الأمثلة الآتية)"
    r"|مخطط\s+تنظيم"
)


def prose_ok(text: str, vocab: set[str], *, max_unknown: int = 2) -> tuple[bool, str]:
    """Whether a line lifted from the book may be printed as prose.

    Lifted text used to pass untouched, on the assumption that the book is clean.
    This book's text layer is not: a table row that lost its cells arrives as
    «فيعض | ديج | ديج | أ.ج. ديج | زائم | أ.ج», and printed as a paragraph it is
    worse than it was in a table, because prose is what a student reads.

    Two cheap signals, and either one is enough to drop the line:

      a pipe means a table row that was flattened, and no Arabic sentence holds one
      more than a couple of words the book never writes means the line is broken
    """
    body = text or ""
    if "|" in body:
        return False, "a table row flattened into a paragraph"
    if _OUTWARD.search(body):
        return False, "points at a figure or table the booklet does not print"
    if len(vocab) < 20:
        return True, ""  # nothing to judge against; a short fixture is not corrupt
    words = [w.strip(".:،؛()[]«»\"") for w in body.split()]
    unknown = [w for w in words if len(w) > 2 and w not in vocab]
    if len(unknown) > max_unknown and len(unknown) * 4 > len(words):
        return False, "words the book never writes: " + ", ".join(unknown[:3])
    return True, ""


def topic_blocks(
    *,
    title: str,
    text: str,
    segments: list[dict] | None = None,
    pages: set[int] | None = None,
    drops: list | None = None,
    min_paragraphs: int = 1,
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

    book_tables = tables_from_segments(segments or [], pages=pages, drops=drops)
    book_tables.sort(key=lambda b: (bool(b.get("caption")), len(b.get("rows") or [])), reverse=True)
    for table in book_tables[:2]:
        blocks.append(table)

    vocab = book_vocabulary(segments or [])

    def keep(items: list[dict], fields: tuple[str, ...], kind: str) -> list[dict]:
        """Lifted lines pass the same gate as generated ones.

        A def whose text is «فيعض | ديج | ديج» is a flattened table row wearing a
        definition's clothes, and it teaches a word the book never wrote.
        """
        kept: list[dict] = []
        for item in items:
            body = " ".join(str(item.get(f) or "") for f in fields)
            ok, why = prose_ok(body, vocab)
            if ok and kind == "defs" and "اختيار من متعدد" in body and body.rstrip().endswith(":"):
                ok, why = False, "a multiple-choice question with no options"
            if ok:
                kept.append(item)
            elif drops is not None:
                drops.append({"dropped": kind, "page": None, "topic": title,
                              "why": why, "text": body[:90]})
        return kept

    defs = keep(defs_from_text(text), ("term", "text"), "defs")
    if defs:
        blocks.append(B.block("defs", items=defs))

    items = keep(list_from_text(text), ("text",), "list")
    if items:
        blocks.append(B.block("list", items=items))

    if not defs and not items:
        sentences = [s.strip() for s in _SENTENCE_END.split(_clean(text)) if len(s.split()) >= 6]
        vocab = book_vocabulary(segments or [])
        kept = []
        for sentence in sentences:
            ok, why = prose_ok(sentence, vocab)
            if ok:
                kept.append(sentence)
            elif drops is not None:
                drops.append({"dropped": "paragraph", "page": None, "topic": title,
                              "why": why, "text": sentence[:90]})
        reused = reuse_book_prose and len(kept) >= 2
        if reused:
            # only when asked: the book's own sentences, not a paraphrase
            blocks.append(B.block("para", paragraphs=[" ".join(kept[:4])]))

    # A topic that already has defs or a list still owes its explanation: the
    # depth floor applies to the topic, not only to the topics the book left bare.
    # bare topics always need their explanation; topics the book already clothes
    # need one only when the budget asks for depth beyond a single paragraph
    needs_prose = (not defs and not items) or min_paragraphs > 1
    if model is not None and needs_prose and not any(b["type"] == "para" for b in blocks):
        if True:
            calls += 1
            got = model(title=title, text=text, brief=brief or {}, want=min_paragraphs)
            seen: set[str] = set()
            paragraphs: list[str] = []
            for raw in (got.get("paragraphs") or []):
                body = str(raw).strip()
                fingerprint = " ".join(body.split()[:8])
                if not body or fingerprint in seen:
                    continue  # the same paragraph in different words is padding
                seen.add(fingerprint)
                paragraphs.append(body)
            if paragraphs:
                blocks.append(B.block("para", paragraphs=paragraphs))
            if len(paragraphs) < min_paragraphs and drops is not None:
                drops.append({"dropped": "depth", "page": None, "topic": title,
                              "why": f"the topic's pages support {len(paragraphs)} "
                                     f"of {min_paragraphs} paragraphs"})

    if not blocks:
        fallback = _clean(text)[:400]
        ok, why = prose_ok(fallback, book_vocabulary(segments or []))
        if fallback and ok:
            blocks.append(B.block("para", paragraphs=[fallback]))
        elif drops is not None:
            drops.append({"dropped": "paragraph", "page": None, "topic": title,
                          "why": why or "empty after cleaning", "text": fallback[:90]})
    return blocks, calls


def plan_for_budget(page_budget: int, source_topics: int,
                    source_facts: int | None = None,
                    worked_examples: int | None = None) -> dict:
    """What a chapter of `page_budget` pages has to carry, and what it cannot.

    Density comes from the plan, not from how much text the book happens to hold:
    a thin chapter in a 50-page booklet still owes the student its pages. The
    budget therefore asks for a shape — a topic every couple of pages, a worked
    example for each core topic, twelve questions a page up to sixty — and the
    source either fills it or does not.

    When it does not, the chapter comes out short and says which part was missing
    and why, in words a person can repeat: «the source has 3 topics for 24 pages»
    tells the reader the book is thin, and an empty chapter tells them nothing.
    """
    pages = max(1, int(page_budget or 1))
    topics = max(1, int(source_topics or 1))
    topics_wanted = max(2, round(pages / 2))          # a topic per couple of pages
    wanted = max(4, min(60, round(pages * 12)))       # twelve questions a page, cap sixty
    examples_wanted = max(1, round(topics_wanted / 2))  # a worked example per two topics

    # The budget asks; the book answers. A source that carries eight answerable
    # facts cannot fill twenty-four questions, and padding it with invented ones
    # is the worst trade available.
    supported = wanted if source_facts is None else min(wanted, max(4, int(source_facts) * 2))
    examples = examples_wanted if worked_examples is None else min(examples_wanted, int(worked_examples))

    short: list[str] = []
    if topics < topics_wanted:
        short.append(f"the source has {topics} topics for {pages} pages, not {topics_wanted}")
    if supported < wanted:
        short.append(
            f"questions could not be grounded: the chapter carries {int(source_facts or 0)} "
            f"answerable facts, so {supported} of {wanted}"
        )
    if examples < examples_wanted:
        short.append(
            f"the chapter holds {int(worked_examples or 0)} worked "
            f"{'example' if int(worked_examples or 0) == 1 else 'examples'}, not {examples_wanted}"
        )

    return {
        "pages": pages,
        "topics": topics,
        "topics_wanted": topics_wanted,
        "questions": supported,
        "questions_wanted": wanted,
        "worked_examples": examples,
        "worked_examples_wanted": examples_wanted,
        "short_of_budget": bool(short),
        "reason": "; ".join(short),
        # depth per topic, so a chapter with few topics is deep rather than empty
        "min_paragraphs_per_topic": max(1, round(pages / max(1, topics))),
    }


_LESSON_LABEL = re.compile(
    r"^(?:الدرس|الدرس\s*رقم|الفصل|الباب|الوحدة|الوحده|الموضوع)\s*\(?\s*"
    r"([0-9\u0660-\u0669]+(?:\s*[-–]\s*[0-9\u0660-\u0669]+)?)\s*\)?\s*[:.\-]?\s*(.*)$"
)
_FRAGMENT_START = re.compile(r"^(و|ف|ثم|كما|لكن|أي|اى|هو|هى|هي|وهو|وهي|وهى|فإن|فان)\b")
_SECTION_NUMBER = re.compile(r"([0-9\u0660-\u0669]+\s*[-–]\s*[0-9\u0660-\u0669]+)")


_LATIN_TO_ARABIC = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def topic_name(text: str) -> tuple[str, str]:
    """A topic name, and the section number the heading carried.

    «الدرس (١-٢): الانحدار» is a lesson label: the number is worth keeping and the
    word «الدرس» is not, so the name becomes «١-٢ الانحدار». «وهو ارتباط طردي» is a
    fragment of a sentence whose subject was on the previous line — half a clause
    is worse than a number, so a fragment keeps the number and drops the words.
    A name is two to five words; anything longer is a sentence the segmenter made
    bold.
    """
    t = _clean(text or "").strip(" .:،-")
    number = ""
    m = _LESSON_LABEL.match(t)
    if m:
        number = re.sub(r"\s+", "", m.group(1))
        rest = (m.group(2) or "").strip(" .:،-")
        if rest and not _FRAGMENT_START.match(rest) and 1 <= len(rest.split()) <= 4:
            # the name is the name; the book's number rides in the topic's data so
            # the heading line carries one numbering system, not two
            return rest.translate(_LATIN_TO_ARABIC), number.translate(_LATIN_TO_ARABIC)
        return number.translate(_LATIN_TO_ARABIC), number.translate(_LATIN_TO_ARABIC)
    found = _SECTION_NUMBER.search(t)
    if found:
        number = re.sub(r"\s+", "", found.group(1))
    if _FRAGMENT_START.match(t) or len(t.split()) > 5:
        return "", number.translate(_LATIN_TO_ARABIC)
    return t.translate(_LATIN_TO_ARABIC), number.translate(_LATIN_TO_ARABIC)


_CHAPTER_HEADING = re.compile(r"^(الوحدة|الفصل|الباب)\b")
_TOC_NUMBER = re.compile(r"^\s*([0-9\u0660-\u0669]{1,3})(?![0-9\u0660-\u0669])")


def chapters_from_toc(segments: list[dict], *, page_count: int | None = None) -> list[dict]:
    """The book's chapters, from its own contents page.

    Without this, a 148-page book was planned as one chapter: the cover said
    «ص ١ – ١٤٨», six topics had to find their own boundaries, and a cache keyed on
    "chapter 1" would have stored the whole book as one entry. The contents page is
    already extracted — it is printed on the first page of every booklet we build —
    so the spans come from there instead of from guesswork.

    The printed page numbers are the book's own labels, which rarely match PDF page
    numbers: the offset is measured by finding where the same heading appears in the
    body, not assumed.
    """
    segs = [x for x in (segments or []) if isinstance(x, dict)]
    segs.sort(key=lambda x: (x.get("page") or 0, x.get("reading_order") or 0, x.get("order_index") or 0))

    # contents entries: a chapter heading, then a page number within the next few
    # segments (the dot leaders and the number are separate segments in this book)
    entries: list[dict] = []
    for i, seg in enumerate(segs):
        text = (seg.get("text") or "").strip()
        if seg.get("kind") != "heading" or not _CHAPTER_HEADING.match(text):
            continue
        # a contents entry names its chapter: «الوحدة الأولى: الارتباط والانحدار».
        # The bare «الوحدة» headings in the body are page furniture and would
        # otherwise each start a chapter of one page.
        if ":" not in text or len(text.split()) < 3:
            continue
        # the page number is the segment with the dot leaders («4 ˅˅˅˅…»); the
        # «1 - 1» beside it is the lesson id, not a page
        printed = None
        fallback = None
        for nxt in segs[i + 1: i + 5]:
            text_next = (nxt.get("text") or "").strip()
            m = _TOC_NUMBER.match(text_next)
            if not m or "-" in text_next[:8]:
                continue
            number = int(m.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
            if re.search(r"[.\u2026\u00b7\u02c5]{3,}", text_next):
                printed = number
                break
            fallback = fallback if fallback is not None else number
        printed = printed if printed is not None else fallback
        if printed is None:
            continue
        entries.append({"title": _clean(text)[:90], "printed_page": printed, "toc_page": seg.get("page")})

    if len(entries) < 2:
        return []

    # the offset between printed page labels and PDF pages, measured from where the
    # first chapter heading appears again in the body
    first = entries[0]
    wanted = _clean(first["title"])[:15]
    body_pages = [
        seg.get("page") for seg in segs
        if seg.get("kind") == "heading"
        and _clean(seg.get("text") or "")[:15] == wanted
        and (seg.get("page") or 0) > (first["toc_page"] or 0)
    ]
    if body_pages:
        offset = min(body_pages) - first["printed_page"]
    else:
        # the body does not repeat the full chapter title, so the offset comes from
        # where the contents pages end: the first chapter starts on the page after
        # the last contents page, and its printed number says which page that is
        last_toc = max(int(e.get("toc_page") or 0) for e in entries)
        offset = max(0, (last_toc + 1) - min(int(e["printed_page"]) for e in entries))

    chapters: list[dict] = []
    for n, entry in enumerate(entries, 1):
        start = entry["printed_page"] + offset
        chapters.append({"n": n, "title_ar": entry["title"], "page_start": start})
    for i, chapter in enumerate(chapters):
        end = chapters[i + 1]["page_start"] - 1 if i + 1 < len(chapters) else (page_count or chapters[i]["page_start"])
        chapter["page_end"] = max(chapter["page_start"], end)
    return chapters


def outline(segments: list[dict], *, page_start: int, page_end: int) -> list[dict]:
    """The book's own outline: one node per heading, in document order.

    Cutting at "the next thing that looks like a heading" produced both failures
    at once — a page of program menus kept under a heading that named something
    else, and real definitions cut away. This builds the tree first and places
    every block by its position in the document, so a block belongs to exactly one
    section or to none.

    A node carries: the name the book gave it, the number it gave it, the pages it
    covers, and the text placed in it. A heading with a number and no name keeps
    the number and hands its text up to the section above it — it never prints as
    a heading of its own.
    """
    nodes: list[dict] = []
    current: dict | None = None
    front: list[str] = []
    unplaceable: list[bool] = [False]
    for seg in sorted(
        (x for x in (segments or []) if isinstance(x, dict)),
        key=lambda x: (x.get("page") or 0, x.get("reading_order") or 0, x.get("order_index") or 0),
    ):
        page = seg.get("page")
        if page is None or page < page_start or page > page_end:
            continue
        if seg.get("kind") == "heading":
            name, number = topic_name(seg.get("text") or "")
            if (seg.get("text") or "").strip().endswith("-"):
                # «النوع-», «الترميز-»: a column header inside a screenshot, not a
                # section of the book. The SPSS pages sit under these, and their
                # text belongs to a section whose heading the segmenter lost.
                name, number = "", ""
            if name and _clean(name).strip(" .:،-") in _LABEL_HEADINGS:
                name = ""  # «تعريف», «نشاط», «النوع»: a label, not a section name
            if not name and not number:
                # a label or a fragment starts no section, and the text under it
                # cannot be placed: it is dropped rather than attributed upward
                current = None
                unplaceable[0] = True
                continue
            unplaceable[0] = False
            current = {"title": name, "number": number, "pages": set(), "text": [], "parent": None}
            nodes.append(current)
            continue
        if seg.get("kind") not in ("paragraph", "list_item", "figure", "table"):
            continue
        body = seg.get("text") or ""
        if current is None:
            if not unplaceable[0]:
                front.append(body)
            continue
        current["pages"].add(page)
        current["text"].append(body)

    # a section with no name hands its text to the section above it, in order
    placed: list[dict] = []
    for node in nodes:
        if node["title"]:
            placed.append(node)
            continue
        if placed:
            placed[-1]["text"].extend(node["text"])
            placed[-1]["pages"] |= node["pages"]
        # a numbered section with nothing above it has no home: its text is dropped
    if front and placed:
        # front matter belongs to the first named section, not to the chapter title
        placed[0]["text"] = front + placed[0]["text"]
    return placed


def topics_from_segments(
    segments: list[dict],
    *,
    page_start: int,
    page_end: int,
    model=None,
    brief: dict | None = None,
    reuse_book_prose: bool = False,
    max_topics: int = 8,
    min_paragraphs: int = 1,
    chapter_title: str = "",
    drops: list | None = None,
) -> tuple[list[dict], int]:
    """A chapter's topics, from the book's own outline.

    Every block is placed by its position in the document, and a section that ends
    up with no text is not printed: a heading with nothing under it is a square and
    a line of air, and a section whose text was cut away is worse than absent.
    """
    nodes = outline(segments, page_start=page_start, page_end=page_end)
    topics: list[dict] = []
    calls = 0
    for node in nodes[:max_topics]:
        title = node["title"] or (chapter_title or "")
        blocks, cost = topic_blocks(
            title=title,
            text="\n".join(node["text"]),
            segments=segments,
            pages=node["pages"],
            model=model,
            brief=brief,
            reuse_book_prose=reuse_book_prose,
            min_paragraphs=min_paragraphs,
            drops=drops,
        )
        calls += cost
        if not blocks:
            if drops is not None:
                drops.append({"dropped": "topic", "page": None, "topic": title,
                              "why": "every line of this topic failed the extraction gate"})
            continue
        topic = B.topic(len(topics) + 1, title, blocks)
        if node.get("number"):
            topic["book_number"] = node["number"]
        if node.get("pages"):
            # the outline knows which pages this topic covers, and the section
            # built from it needs the first of them: a section with no page is
            # refused at admission however well it renders
            topic["page"] = min(node["pages"])
            topic["page_end"] = max(node["pages"])
        topics.append(topic)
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
    min_paragraphs: int = 1,
    drops: list | None = None,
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
            min_paragraphs=min_paragraphs,
            chapter_title=title,
            drops=drops,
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
            drops=drops,
            model=model,
            brief=brief,
            reuse_book_prose=reuse_book_prose,
        )
        calls += cost
        topic = B.topic(n, topic_title, blocks)
        # the page the topic starts on, so the section built from it has one to
        # print and the gate has one to check
        topic["page"] = min(chunk)
        topic["page_end"] = max(chunk)
        topics.append(topic)
    return topics, calls


def _first_heading(text: str) -> str:
    for line in (text or "").splitlines():
        line = _clean(line)
        # two words is a heading in Arabic («تاريخ المحاسبة»); requiring three
        # pushed a real heading into the fallback title
        if 2 <= len(line.split()) <= 12 and not line.endswith((".", "،", ":")):
            return line[:90]
    return ""
