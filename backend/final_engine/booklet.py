"""A study booklet (مذكرة) built out of the book's own sentences.

The rule that governs every generator in this product governs this one: nothing
is written that the book cannot back. There is no language model here and no
paraphrase. A key point, a definition and a question are all the book's own
sentence, carried with the page it came from; a chapter that cannot supply a
clean sentence for a slot gets fewer slots, and the model says how many it
could ground.

What the booklet does beyond picking sentences is *shape*: the same evidence
laid out as key points, boxed definitions, one comparison table and a question
set, so a student can revise from it instead of re-reading the chapter.

Extraction artefacts are filtered, never repaired by guesswork. The PDF's text
layer drops ligatures in some fonts (``األصول`` for ``الأصول``), scatters a
tanween away from its letter (``أي ًض ا``) and re-orders Latin runs inside an
Arabic line. A sentence that still shows any of those is dropped: with 23k
paragraphs in the book there is always a clean sentence that says the same
thing, and a dropped sentence costs nothing while a garbled one costs trust.
"""
from __future__ import annotations

import re
from collections import Counter

from . import arabic, assemble, compose

# --------------------------------------------------------------------------
# Text hygiene

_AR_LETTER = re.compile(r"[\u0621-\u064A]")
_LATIN = re.compile(r"[A-Za-z]")
_HARAKA = "\u064B\u064C\u064D\u064E\u064F\u0650\u0651\u0652\u0670"
_LOOSE_HARAKA = re.compile(rf"(\s[{_HARAKA}])|([{_HARAKA}]\s)")
_LIGATURES = (
    ("األ", "الأ"),
    ("اإل", "الإ"),
    ("اآل", "الآ"),
    ("األ", "الأ"),
    ("امل", "الم"),
    ("احل", "الح"),
)
_CAPTION_JUNK = (
    "بواسطة", "ويكيميديا", "الشكل", "الجدول", "الائتمان", "تعديل «", "المصدر:",
    "CC BY", "Unsplash", "فليكر", "الصورة", "صورة ل", "فكر مليًا", "ناقش",
)
_EXAMPLE_OPENERS = (
    "على سبيل المثال", "في الواقع", "لنفترض", "تخيل", "اعتبر", "كما ترى",
    "كما قد تتذكر", "دعنا", "دعونا", "لاحظ أن", "ربما",
)
_SIGNAL_WORDS = (
    "يجب", "يتم", "القاعدة", "المعادلة", "يساوي", "يسجل", "تسجل", "يمثل",
    "يعني", "الفرق بين", "يستخدم", "تستخدم", "الهدف", "أساس", "مبدأ",
    "المصطلح", "الحساب", "الدائن", "المدين", "الرصيد", "القوائم المالية",
)
_SENT_SPLIT = re.compile(r"(?<=[.!؟])\s+")
_NUMBERED_OBJECTIVE = re.compile(r"^\s*\d+(\.\d+)?\s*[:.]")
_STOP_TERMS = {
    "كما", "كان", "كانت", "إحدى", "أحد", "الأول", "الأولى", "الثاني", "الثالث",
    "لكن", "إذا", "عندما", "هناك", "هذا", "هذه", "ذلك", "تلك", "في", "من", "على",
    "إلى", "أن", "إن", "قد", "لقد", "بين", "بعد", "قبل", "حيث", "مما", "وهو", "وهي",
    "الحال", "المثال", "موضح", "التالي", "أيضا", "أيضًا", "بل", "أو", "ثم", "حتى",
    "مثل", "نحو", "خلال", "وفقا", "وفقًا", "هي", "هو", "هما", "كل", "بعض", "أي",
    "غير", "مع", "عن", "ولا", "وقد", "وكان", "فإن", "فإنه", "وهذا", "وذلك", "وفي",
    "ومن", "وعلى", "إذ", "إذن", "أما", "إما", "لو", "لولا", "كي", "لكي", "حين",
    "بشكل", "طبقا", "طبقًا", "بحسب", "وفق", "عبر", "ضمن", "دون", "سوى", "نفس",
}
_CONTINUATIONS = {
    "المثال", "الحال", "موضح", "التالي", "أيضا", "أيضًا", "لكن", "لكنه", "بل",
    "ثم", "حتى", "مثل", "نحو", "خلال", "وفي", "ومن", "وعلى", "وقد", "وكان",
    "فإن", "فإنه", "وهذا", "وذلك", "وهي", "وهو", "إذ", "إذن", "أما", "إما",
    "بشكل", "طبقا", "طبقًا", "بحسب", "وفق", "عبر", "ضمن", "دون", "سوى", "نفس",
    "بالإضافة", "كذلك", "وبالمثل", "أخيرا", "أخيرًا", "أولا", "أولًا",
    "والثاني", "والأول", "والثالث", "الأخير", "الأخيرة", "أيضاً", "أيضـًا",
}
_DEF_HEAD = re.compile(
    r"^(?P<term>[\u0621-\u064A][\u0621-\u064A\s]{1,45}?)\s+(?:هي|هو|هما)\s+(?P<body>.+)$"
)
_DEF_COLON = re.compile(r"^(?P<term>[^:]{2,45}):\s*(?P<body>.+)$")
_DEF_CUE = re.compile(r"^(?:يُ?قصد ب|يمكن تعريف|تعرف|يعرف)\s*(?P<term>[^:]{2,45}?)\s*[:،]?\s*(?P<body>.+)$")


def clean_cell(text: str) -> str:
    """Undo the two artefacts that are reversible without guessing."""
    out = (text or "").strip()
    for bad, good in _LIGATURES:
        out = out.replace(bad, good)
    out = re.sub(r"\s+", " ", out)
    return out.strip(" ،")


_ASIDE = re.compile(r"\([^()]{0,90}\)")


def strip_asides(text: str) -> str:
    """Drop a parenthetical aside, which is where this book's bidi scars live.

    The text layer re-orders Latin and parenthetical runs inside an Arabic line,
    so «من أجل إجراء(والدائنون) وبيع الملكية» is the same sentence with its aside
    moved. Removing the aside leaves the book's own words in the book's order.
    """
    out = _ASIDE.sub(" ", text or "")
    out = re.sub(r"\s+", " ", out).strip()
    out = re.sub(r"\s+([،.:])", r"\1", out)
    return out


_PREDICATE = (
    "هي", "هو", "هما", "يتم", "تتم", "يجب", "تجب", "يستخدم", "تستخدم", "يعتبر",
    "تعتبر", "يعد", "تعد", "يمثل", "تمثل", "تشمل", "يشمل", "يتضمن", "تتضمن",
    "يقوم", "تقوم", "يسجل", "تسجل", "يظهر", "تظهر", "يعني", "تعني", "يمكن",
    "تتطلب", "يتطلب", "يؤدي", "تؤدي", "يحدد", "تحدد", "يقيس", "تقيس", "يبلغ",
    "تبلغ", "يساوي", "تساوي", "يعتمد", "تعتمد", "يرتبط", "ترتبط", "يخص", "تخص",
)


def has_predicate(text: str) -> bool:
    words = set(re.findall(r"[\u0621-\u064A]+", text or ""))
    return any(w in words for w in _PREDICATE)


def is_clean(text: str) -> bool:
    """True when a sentence reads as the book's Arabic, with no extraction scar."""
    t = text or ""
    if not t or len(t) < 30:
        return False
    if _LATIN.search(t):
        return False
    if _LOOSE_HARAKA.search(t):
        return False
    if re.search(rf"[^\u0621-\u064A][{_HARAKA}]|[{_HARAKA}][^\u0621-\u064A]", t):
        return False
    if t[0] in _HARAKA:
        return False
    if re.search(r"\.(?=\S)", t):
        return False
    if re.search(r"(?:^|\s)([\u0621-\u064A]{2,})\s+\1(?:\s|$)", t):   # a word said twice
        return False
    if re.search(r"[«»]{2}|\(\s*\)| - |–|\.\.", t):
        return False
    if any(j in t for j in _CAPTION_JUNK):
        return False
    if _NUMBERED_OBJECTIVE.match(t):
        return False
    if "«" in t or '"' in t:
        return False
    if t.count("(") != t.count(")"):
        return False
    if re.search(r"\d", t):                      # Latin digits inside Arabic: a bidi scar
        return False
    arabic_chars = len(_AR_LETTER.findall(t))
    if arabic_chars / max(1, len(t.replace(" ", ""))) < 0.75:
        return False
    return True


def page_paragraphs(segments) -> list[dict]:
    """Rebuild paragraphs from line segments, using geometry, not block ids.

    The PDF splits a paragraph into one segment per printed line, and the block
    ids on this book interleave lines from neighbouring columns, which is how
    «من أجل إجراء(والدائنون)» ends up inside a sentence about borrowing. A line
    continues the one above it when it sits directly under it, overlaps it
    horizontally, and the line above does not end a sentence. That test is
    geometric and does not depend on the block ids being right.

    `starts_clean` is False when the first line of a paragraph is itself the
    tail of a line on the previous block: its first sentence is then a fragment
    and is dropped rather than quoted.
    """
    by_page: dict[int, list] = {}
    for seg in segments:
        if seg.get("kind") not in ("paragraph", "list_item"):
            continue
        if not seg.get("bbox"):
            continue
        by_page.setdefault(seg["page"], []).append(seg)

    paragraphs = []
    for page, segs in by_page.items():
        segs.sort(key=lambda s: (s["reading_order"], -s["bbox"][0]))
        current, prev = None, None
        for seg in segs:
            x0, y0, x1, y1 = seg["bbox"]
            joins = False
            if current and prev:
                px0, py0, px1, py1 = prev["bbox"]
                overlap = min(x1, px1) - max(x0, px0)
                gap = y0 - py1
                if (-2 <= gap <= 10) and overlap > 0.4 * min(x1 - x0, px1 - px0):
                    joins = True
            if joins and current and not current["text"].rstrip().endswith((".", ":", "؟")):
                current["text"] = current["text"].rstrip() + " " + seg["text"].strip()
                current["last"] = seg
            else:
                if current:
                    paragraphs.append(current)
                current = {
                    "page": page,
                    "text": seg["text"].strip(),
                    "first": seg,
                    "last": seg,
                    "starts_clean": True,
                }
            prev = seg
        if current:
            paragraphs.append(current)

    # a paragraph whose first line sits under the last line of another paragraph
    # started mid-sentence
    for para in paragraphs:
        fx0, fy0, fx1, _ = para["first"]["bbox"]
        for other in paragraphs:
            if other is para or other["page"] != para["page"]:
                continue
            ox0, oy0, ox1, oy1 = other["last"]["bbox"]
            overlap = min(fx1, ox1) - max(fx0, ox0)
            if -2 <= fy0 - oy1 <= 10 and overlap > 0.4 * min(fx1 - fx0, ox1 - ox0):
                if not other["text"].rstrip().endswith((".", ":", "؟")):
                    para["starts_clean"] = False
                break
    return paragraphs


def sentences(units) -> list[dict]:
    """Clean declarative sentences with the page they came from."""
    out, seen = [], set()
    for unit in units:
        page = unit["page"]
        for i, sent in enumerate(compose.sentences(unit["text"])):
            if i == 0 and not unit.get("starts_clean", True):
                continue
            # a parenthesis or a slash in the raw line is where this text layer
            # re-orders words; the sentence is dropped rather than repaired
            if any(ch in sent for ch in "()/\\-"):
                continue
            s = compose.tidy(strip_asides(sent))
            if not is_clean(s):
                continue
            words = s.split()
            if not (8 <= len(words) <= 48):
                continue
            if "؟" in s or "?" in s:          # the book's own exercises, not content
                continue
            if not s.endswith(".") and not s.endswith(":"):
                continue
            if s.split()[0].strip("،.:") in _CONTINUATIONS:
                continue
            if not has_predicate(s):
                continue
            key = arabic.normalize(s)[:80]
            if key in seen:
                continue
            seen.add(key)
            out.append({"text": s, "page": page, "words": len(words)})
    return out


# --------------------------------------------------------------------------
# Chapter skeleton


def chapter_spans(segments) -> list[dict]:
    """The book's own numbered chapters, with the page each one starts on."""
    found: dict[int, dict] = {}
    for seg in segments:
        if seg.get("kind") != "heading":
            continue
        level = seg.get("section_level")
        if level is None:
            level = seg.get("heading_level")
        if level != 1:
            continue
        title = seg.get("section_title") or seg.get("text") or ""
        m = re.match(r"^\s*(\d+)\s*:\s*(.+)$", title)
        if not m:
            continue
        n = int(m.group(1))
        if n in found:
            continue
        found[n] = {"n": n, "title_ar": m.group(2).strip(), "page": seg["page"]}
    spans = [found[k] for k in sorted(found)]
    last_page = max((s["page"] for s in segments), default=0)
    for i, ch in enumerate(spans):
        ch["page_end"] = (spans[i + 1]["page"] - 1) if i + 1 < len(spans) else last_page
    return spans


def _units_in(units, start, end):
    return [u for u in units if start <= u["page"] <= end]


# --------------------------------------------------------------------------
# Picking


def _df(sents):
    df = Counter()
    for s in sents:
        for t in set(arabic.index_terms(s["text"])):
            df[t] += 1
    return df


def pick_points(sents, n, used_pages=None):
    """The chapter's most load-bearing sentences, one per page where possible."""
    if not sents:
        return []
    df = _df(sents)
    total = max(1, len(sents))
    scored = []
    for s in sents:
        terms = set(arabic.index_terms(s["text"]))
        if len(terms) < 5:
            continue
        score = sum(1.0 / (1 + abs(df[t] - total / 3)) for t in terms)
        if arabic.is_definition(s["text"]):
            score *= 1.35
        if any(w in s["text"] for w in _SIGNAL_WORDS):
            score *= 1.15
        if any(s["text"].startswith(w) for w in _EXAMPLE_OPENERS):
            score *= 0.45
        if 12 <= s["words"] <= 32:
            score *= 1.2
        scored.append((score, s, terms))
    scored.sort(key=lambda x: -x[0])

    picked, pages = [], Counter()
    for page in (used_pages or ()):
        pages[page] += 2
    for score, s, terms in scored:
        if pages[s["page"]] >= 2:
            continue
        if any(len(terms & p["terms"]) / max(1, len(terms)) > 0.45 for p in picked):
            continue
        picked.append({"text": s["text"], "page": s["page"], "terms": terms})
        pages[s["page"]] += 1
        if len(picked) >= n:
            break
    picked.sort(key=lambda p: p["page"])
    return [{"text": p["text"], "page": p["page"]} for p in picked]


def _split_definition(sent: str):
    s = sent.strip()
    m = _DEF_CUE.match(s)
    if m and len(m.group("body").split()) >= 6:
        return m.group("term").strip(), m.group("body").strip()
    m = _DEF_HEAD.match(s)
    if m and len(m.group("body").split()) >= 6:
        return m.group("term").strip(), m.group("body").strip()
    if arabic.is_definition(s):
        m = _DEF_COLON.match(s)
        if m and len(m.group("body").split()) >= 6:
            return m.group("term").strip(), m.group("body").strip()
    return None, None


def pick_definitions(sents, n, book_terms=None):
    """(term, the book's definition) pairs, term a noun phrase the chapter reuses."""
    out, seen = [], set()
    term_count = Counter()
    for s in sents:
        for t in set(arabic.index_terms(s["text"])):
            term_count[t] += 1
    for s in sents:
        term, body = _split_definition(s["text"])
        if not term or not body:
            continue
        if not (1 <= len(term.split()) <= 3) or len(term) < 4:
            continue
        head = term.split()[0]
        if head in _STOP_TERMS or term in _STOP_TERMS:
            continue
        if not _AR_LETTER.match(term):
            continue
        terms = arabic.index_terms(term)
        # a real term is definite and the chapter keeps using it; a one-off
        # phrase is a fragment that happens to sit before «هي»
        if not terms:
            continue
        definite = term.split()[0].startswith("ال")
        if not definite and term_count.get(terms[0], 0) < 3:
            continue
        # a term the whole book keeps using is a term; a one-off phrase is not
        if book_terms is not None and book_terms.get(terms[0], 0) < 3:
            continue
        if any(ch.isdigit() for ch in term) or re.match(r"^\d", term):
            continue
        body = strip_asides(body)
        if len(body.split()) < 6 or not has_predicate(body):
            continue
        key = arabic.normalize(term)
        if key in seen or any(key in t or t in key for t in seen):
            continue
        if len(body.split()) > 42:
            body = " ".join(body.split()[:42]).rstrip("،,") + " …"
        seen.add(key)
        out.append({"term": term, "text": body, "page": s["page"]})
        if len(out) >= n:
            break
    return out


def pick_table(segments, start, end, max_cols=5):
    """The chapter's most usable table: all-Arabic cells, a header, real rows."""
    by_table: dict[str, dict] = {}
    for seg in segments:
        if seg.get("kind") != "table_row":
            continue
        if not (start <= seg["page"] <= end):
            continue
        table = seg.get("table") or {}
        cells = [clean_cell(c) for c in (table.get("cells") or [])]
        header = [clean_cell(h) for h in (table.get("header") or [])]
        if not cells or not header or len(cells) != len(header):
            continue
        if len(header) > max_cols:
            continue
        if any(not c or not is_clean_cell(c) for c in cells + header):
            continue
        tid = table.get("table_id") or f"p{seg['page']}"
        entry = by_table.setdefault(
            tid, {"header": header, "rows": [], "page": seg["page"], "title": table.get("title")}
        )
        entry["rows"].append(cells)
    best = None
    for tid, entry in by_table.items():
        if len(entry["rows"]) < 3:
            continue
        score = len(entry["rows"]) * (1 + 0.1 * len(entry["header"]))
        if best is None or score > best[0]:
            best = (score, entry)
    if not best:
        return None
    entry = dict(best[1])
    entry["rows"] = entry["rows"][:12]
    entry["title"] = clean_cell(entry["title"]) if entry.get("title") else None
    if entry["title"] and not is_clean(entry["title"] + " ."):
        entry["title"] = None
    return entry


def is_clean_cell(text: str) -> bool:
    t = clean_cell(text)
    if not t or len(t) < 2:
        return False
    if _LATIN.search(t) or _LOOSE_HARAKA.search(t):
        return False
    return True


def build_questions(definitions, points, limit):
    """Completion questions whose answers are the book's own sentences.

    They come from the key points rather than from the definitions box, because
    a question whose answer is printed directly above it teaches nothing.
    """
    out, seen = [], set()
    for p in points:
        words = p["text"].split()
        if len(words) < 12:
            continue
        cut = max(6, min(12, len(words) // 2))
        head = " ".join(words[:cut]).rstrip("،,:")
        key = arabic.normalize(head)[:60]
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "q": f"أكمل: «{head} …»",
            "a": p["text"],
            "page": p["page"],
        })
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------
# The model


def build(
    segments,
    *,
    title_ar,
    title_en,
    source_pages,
    student,
    chapters_en=None,
    points_per_chapter=30,
    definitions_per_chapter=8,
    questions_per_chapter=20,
) -> dict:
    """Turn the ingest contract into the booklet's content model.

    Everything the model carries is traceable to a page: this is the object the
    renderer draws and the object the API will store on a study artifact.
    """
    chapters_en = chapters_en or {}
    all_sentences = sentences(page_paragraphs(segments))
    book_terms = Counter()
    for s in all_sentences:
        for t in set(arabic.index_terms(s["text"])):
            book_terms[t] += 1
    spans = chapter_spans(segments)

    chapters = []
    for span in spans:
        start, end = span["page"], span["page_end"]
        chapter_sents = [s for s in all_sentences if start <= s["page"] <= end]
        points = pick_points(chapter_sents, points_per_chapter)
        definitions = pick_definitions(chapter_sents, definitions_per_chapter, book_terms)
        table = pick_table(segments, start, end)
        questions = build_questions(definitions, points, questions_per_chapter)
        chapters.append({
            "n": span["n"],
            "title_ar": span["title_ar"],
            "title_en": chapters_en.get(span["n"], ""),
            "page_start": start,
            "page_end": end,
            "points": points,
            "definitions": definitions,
            "table": table,
            "questions": questions,
            "grounded": {
                "sentences": len(chapter_sents),
                "points": len(points),
                "definitions": len(definitions),
                "questions": len(questions),
            },
        })

    return {
        "title_ar": title_ar,
        "title_en": title_en,
        "student": student,
        "source": {"pages": source_pages},
        "chapters": chapters,
        "totals": {
            "chapters": len(chapters),
            "points": sum(len(c["points"]) for c in chapters),
            "definitions": sum(len(c["definitions"]) for c in chapters),
            "questions": sum(len(c["questions"]) for c in chapters),
            "tables": sum(1 for c in chapters if c["table"]),
        },
    }


_SEPARATED_NUMBER = re.compile(
    r"([0-9\u0660-\u0669]+)\s*[-–]\s*([0-9\u0660-\u0669]+)"
)


def keep_number_order(text: str) -> str:
    """«١-٢» extracts as «٢-١» unless the hyphen is anchored.

    Arabic-Indic digits are bidi class AN and the hyphen between them is a
    neutral: in a right-to-left line that neutral takes the paragraph direction
    and the two numbers swap places in the text layer, so a student searching a
    booklet for «ص ٥٢ – ٨٧» finds nothing and a copied page reference points at
    the wrong pages. Isolate characters (U+2066) are dropped by the shaper and a
    dir="ltr" span does not survive either - both measured on the text layer. A
    left-to-right mark on each side of the hyphen does survive: the extracted
    text then reads the first number, then the dash, then the second.

    The block renderer measured this first; it lives here now so the prose
    renderer cannot ship without it, which is exactly what happened - the block
    path anchored its ranges and the prose path printed every one of them
    backwards.
    """
    return _SEPARATED_NUMBER.sub(
        lambda m: f"{m.group(1)}\u200e-\u200e{m.group(2)}", text or ""
    )


def arabic_range(start, end, dash: str = "–") -> str:
    """A page range that keeps its order on the page and in the text layer."""
    return f"{arabic_digits(start)}\u200e{dash}\u200e{arabic_digits(end)}"


def arabic_digits(text: str) -> str:
    """Latin digits to Arabic-Indic, everywhere they can appear.

    Ranges are anchored on the way through, so no caller can print one backwards
    by formatting its own two numbers.
    """
    table = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
    return keep_number_order(str(text)).translate(table)
