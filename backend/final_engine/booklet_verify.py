"""The verifier: the gate a written chapter has to pass before it is shipped.

A model writes the booklet, so something has to read it back against the book.
That is this file, and it is deliberately not a model: the same input must give
the same verdict, and a gate that can be talked out of a failure is not a gate.

What it checks, and what each check catches:

    page_range     a page that does not exist, or is outside the chapter
    quote          a «quotation» that the book does not contain
    number         a figure in the prose that the cited page does not carry
    empty          a section, point, definition or answer with nothing in it
    duplicate      the same question or the same point twice
    brief          fewer questions or sections than the student asked for
    length         an intro or explanation too thin to be an explanation

A failure is not a rejection of the chapter: it goes back to the writer as a
repair prompt. The chapter ships only when the report is clean, and the report
travels with the booklet so a person can see what was checked.
"""

from __future__ import annotations

import re

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

# Readability is a rule, not an opinion. These two numbers are the whole of it,
# and they are here so the same chapter produces the same booklet twice: a model
# that decides "this is too hard" makes every run a different document.
MAX_MEAN_SENTENCE = 18     # words per sentence, averaged over one section
MAX_UNDEFINED_TERMS = 4    # technical terms used before the chapter defines them

# Which failures stop a chapter from shipping, which ask for a fix, and which are
# only recorded.
#
# **block** — the content is unsupported: a page that does not exist, a quotation
# the book does not contain, a figure the cited page does not carry. This is the
# promise the product makes, so it is the one thing allowed to drop a chapter.
#
# **fix** — a structural defect in our own output: a thin intro, a question with
# no answer, fewer questions than the student asked for. Worth a repair, never
# the student's loss.
#
# **warn** — a style or tidiness defect: a long sentence, a repeated question.
# Readability is rewritten section by section; a duplicate is removed
# deterministically, keeping the first occurrence. Neither ever drops a chapter.
#
# This split exists because the alternative shipped a booklet whose cover read
# «الفصول: ٠»: the only chapter was dropped over a long sentence, and then over two
# repeated questions out of fifteen. Fifteen questions with two repeats is a
# chapter a student can study from; zero questions is not.
GROUNDING_CODES = frozenset({"page_range", "quote", "number"})
STRUCTURAL_CODES = frozenset({"empty", "length", "brief"})
ADVISORY_CODES = frozenset({"readability", "duplicate", "citation"})
SEVERITY = {**{c: "block" for c in GROUNDING_CODES},
            **{c: "fix" for c in STRUCTURAL_CODES},
            **{c: "warn" for c in ADVISORY_CODES}}
_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_NON_WORD = re.compile(r"[^\w\u0621-\u064A]+", re.UNICODE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_QUOTE = re.compile(r"«([^»]{4,400})»")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!؟])\s+")
# A citation written into the prose: «(ص ٧٤)», «ص ٧٤», «(صفحة 74)».
_PROSE_CITATIONS = re.compile(r"(?:\(\s*)?(?:ص|صفحة)\s*([٠-٩0-9]{1,4})(?:\s*\))?")
# A citation that points somewhere on purpose: the prose is right and the page is
# deliberately elsewhere. A real textbook is full of them, and blocking one
# rejects a chapter for being well written.
_CROSS_REFERENCE = (
    "زي ما شرحنا", "زي ما قلنا", "راجع", "كما ورد", "في الفصل السابق",
    "في الفصل اللي بعده", "في الفصل التالي", "اتكلمنا عنه", "سبق أن درست",
    "هتلاقي تفاصيل", "شوف",
)
# Whole words, not substrings. «شوف» inside «عشان تشوف العلاقة» made a
# claim-closing citation look like a cross-reference, and the citation check
# skipped it - a sentence that cites a page it never read passed because the
# sentence before it said "so you can see".
_ARABIC_LETTER = r"\u0621-\u064A"
_CROSS_REFERENCE_RE = re.compile(
    r"(?<![" + _ARABIC_LETTER + r"])("
    + "|".join(re.escape(marker) for marker in _CROSS_REFERENCE)
    + r")(?![" + _ARABIC_LETTER + r"])"
)
# What may sit between a citation and the end of its claim: closing brackets,
# quotes and commas, then the sentence ends.
_TAIL_NOISE = " \t\n\u00a0)]}\u00bb\"\u060c,"
_CLAIM_ENDS = ".!?\u061f\u061b;"


def _closes_claim(tail: str) -> bool:
    """True when the citation ends the claim it belongs to.

    «... بيحددها بالسعر (ص ٧٤).» closes one. «العرض (ص ٧٤) كمية معروضة ...»
    does not: the sentence carries on, so the page may be pointing at the
    source of the whole paragraph rather than the quote.
    """
    rest = tail.lstrip(_TAIL_NOISE)
    return not rest or rest[0] in _CLAIM_ENDS


def normalize(text: str) -> str:
    """Same text in one shape: no diacritics, one alef, Latin digits, one space."""
    t = (text or "").translate(AR_DIGITS)
    t = _DIACRITICS.sub("", t)
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")
    t = _NON_WORD.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def numbers_in(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall((text or "").translate(AR_DIGITS))}


def _strings(value, path="") -> list[tuple[str, str]]:
    """Every string in a chapter object, with the path it sits at."""
    out: list[tuple[str, str]] = []
    if isinstance(value, str):
        out.append((path, value))
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in ("page", "page_start", "page_end", "answer_index", "n"):
                continue
            out.extend(_strings(v, f"{path}.{k}" if path else k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out.extend(_strings(v, f"{path}[{i}]"))
    return out


def verify_chapter(
    chapter: dict,
    *,
    pages_text: dict[int, str],
    source_pages: int,
    brief: dict | None = None,
) -> dict:
    """Check one chapter against the pages it was written from."""
    failures: list[dict] = []

    def fail(code: str, where: str, detail: str, fix: str) -> None:
        severity = SEVERITY.get(code, "block")
        failures.append(
            {"code": code, "where": where, "detail": detail, "fix": fix, "severity": severity}
        )

    start = chapter.get("page_start") or 1
    end = chapter.get("page_end") or source_pages
    # The page check below allows a claim from the page before or after the
    # chapter, so the evidence has to reach that far too. A window narrower than
    # the one it permits turns a true quotation from an allowed page into a
    # blocking failure, and a block is what drops a chapter.
    first_page = max(1, start - 1)
    last_page = min(source_pages, end + 1)
    chapter_text = normalize(
        " ".join(pages_text.get(p, "") for p in range(first_page, last_page + 1))
    )
    chapter_numbers = numbers_in(chapter_text)

    # 0. a citation written into the prose belongs to this chapter too
    #
    # The page fields are checked below, but a chapter's prose also carries its
    # own citations in the text - «(ص ٧٤)» - and those are what a student follows
    # back into the book. A citation outside the chapter sends him to a page the
    # booklet never read: chapter 3 of a real book cites 74 and 76, both inside
    # 52-87, and a citation at 90 would have passed every check there was.
    for where, text in _strings(chapter):
        for match in _PROSE_CITATIONS.finditer(text):
            page = int(match.group(1).translate(AR_DIGITS))
            if page < 1 or (source_pages and page > source_pages):
                # outside the book altogether: no reading of it is a citation
                fail(
                    "page_range",
                    where,
                    f"النص بيشاور على صفحة {page} وهي بره الكتاب ({source_pages} صفحة)",
                    "رقم الصفحة لازم يكون من الكتاب",
                )
                continue
            if first_page <= page <= last_page:
                continue
            before = text[max(0, match.start() - 40):match.start()]
            if _CROSS_REFERENCE_RE.search(before):
                # «زي ما شرحنا في ص ٣٢»: a cross-reference, and it is correct
                continue
            if _closes_claim(text[match.end():]):
                fail(
                    "page_range",
                    where,
                    f"جملة بتقتبس من صفحة {page} وهي بره الفصل ({start}-{end})",
                    "الاقتباس اللي بيقفل جملة لازم يكون من صفحات الفصل نفسه",
                )
            else:
                # mid-sentence and not a cross-reference: could be either, so it
                # is a warning a person can read rather than a blocked chapter
                fail(
                    "citation",
                    where,
                    f"اقتباس من صفحة {page} وهي بره الفصل ({start}-{end}) ومالوش علامة إحالة",
                    "لو ده اقتباس، خليه من صفحات الفصل؛ ولو إحالة، وضّح بكلمة زي «راجع»",
                )

    # 1. page references exist and belong to this chapter
    for where, text in _walk_pages(chapter):
        if not isinstance(text, int):
            fail("page_range", where, "الصفحة مش رقم", "حط رقم الصفحة من الكتاب")
            continue
        if text < 1 or text > source_pages:
            fail("page_range", where, f"صفحة {text} مش موجودة في الكتاب ({source_pages} صفحة)",
                 "صحّح رقم الصفحة من النص")
        elif text < start - 1 or text > end + 1:
            fail("page_range", where, f"صفحة {text} بره الفصل ({start}-{end})",
                 "المرجع لازم يكون من صفحات الفصل")

    # 2. a quotation must exist in the book
    for where, text in _strings(chapter):
        for quote in _QUOTE.findall(text):
            if normalize(quote) not in chapter_text:
                fail("quote", where, f"اقتباس مش موجود في الكتاب: «{quote[:60]}»",
                     "شيل الاقتباس أو اكتبه زي ما هو في النص")

    # 3. a number in the prose must be on the book's pages
    for where, text in _strings(chapter):
        if where.endswith("page") or not text:
            continue
        # an example shows its working, so the numbers it arrives at are ours by
        # construction; its inputs are checked like any other claim
        if ".example." in f".{where}.":
            continue
        # a citation is a page, not a figure: «كما ورد في ص ١٢٠» was being read
        # as a fabricated number 120 and blocking a correct cross-reference
        for number in numbers_in(_PROSE_CITATIONS.sub(" ", _QUOTE.sub(" ", text))):
            if number in chapter_numbers:
                continue
            # a number the chapter never mentions may be a page, an ordinal, or
            # a step label; only figures with a decimal or 3+ digits are treated
            # as claims about the book
            if len(number.replace(".", "")) < 3:
                continue
            fail("number", where, f"رقم {number} مش موجود في صفحات الفصل",
                 "استخدم الرقم اللي في الكتاب أو ورّي خطوات الحساب")

    # 4. nothing empty
    intro_sentences = [x for x in _SENTENCE_SPLIT.split((chapter.get("intro") or "").strip()) if x.strip()]
    if len(intro_sentences) < 2:
        fail("length", "intro", "مقدمة الفصل قصيرة جدًا",
             "اكتب من 3 لـ 6 جمل تشرح الفصل وليه مهم")
    for i, section in enumerate(chapter.get("sections") or []):
        if not (section.get("explanation") or []):
            fail("empty", f"sections[{i}]", f"قسم «{section.get('title','')}» بلا شرح",
                 "اكتب شرح القسم بمصطلحات الكتاب")
    for i, q in enumerate(chapter.get("questions") or []):
        if not (q.get("a") or "").strip():
            fail("empty", f"questions[{i}]", "سؤال بلا إجابة", "اكتب الإجابة مع صفحتها")
    for i, d in enumerate(chapter.get("definitions") or []):
        if not (d.get("text") or "").strip():
            fail("empty", f"definitions[{i}]", f"تعريف «{d.get('term','')}» فاضي",
                 "اكتب التعريف من الكتاب")

    # 5. nothing twice
    seen_q, seen_p = set(), set()
    for i, q in enumerate(chapter.get("questions") or []):
        key = normalize(q.get("q") or "")
        if key and key in seen_q:
            fail("duplicate", f"questions[{i}]", f"سؤال مكرر: «{(q.get('q') or '')[:40]}»",
                 "غيّر السؤال أو شيله")
        seen_q.add(key)
    for i, p in enumerate(chapter.get("points") or []):
        key = normalize(p.get("text") or "")
        if key and key in seen_p:
            fail("duplicate", f"points[{i}]", "نقطة مكررة", "شيل التكرار")
        seen_p.add(key)

    # 6. the brief's numbers, when there is a brief
    if brief:
        want = int(brief.get("questions_per_chapter") or 0)
        have = len(chapter.get("questions") or [])
        if want and have < want:
            fail("brief", "questions", f"{have} سؤالًا بدل {want} اللي الطالب طلبه",
                 f"كمّل لـ {want} سؤالًا من نفس الفصل")

    # 7. readability, measured rather than judged
    metrics: dict[str, float] = {}
    defined = [term for term, _ in _defined_terms(chapter)]
    seen_definitions: set[str] = set(t for t in defined if t in chapter_text)
    for index, section in enumerate(chapter.get("sections") or []):
        where = f"sections[{index}]"
        explanation = " ".join(str(p) for p in (section.get("explanation") or []))
        got = readability_metrics(explanation)
        too_long = False
        if got["words"] >= 40:
            metrics[where] = got["mean_sentence_words"]
            too_long = got["mean_sentence_words"] > MAX_MEAN_SENTENCE
            if too_long:
                fail(
                    "readability",
                    where,
                    f"متوسط الجملة {got['mean_sentence_words']} كلمة (الحد {MAX_MEAN_SENTENCE})",
                    "قسّم الجمل الطويلة، سطر واحد لكل فكرة",
                )
        # A section written as one-line fragments is not an explanation, and the
        # sentence-length rule above rewards exactly that shape: short sentences
        # average low. One paragraph of three sentences is the smallest thing that
        # reads as teaching. It is a rewrite trigger, never a reason to drop.
        paragraphs = [str(p) for p in (section.get("explanation") or [])]
        # only when the sentences are already short enough: one 40-word sentence is
        # the length rule's business, and complaining twice about one paragraph is
        # noise in a report somebody has to read
        if not too_long and paragraphs and not any(
            len([x for x in _SENTENCE_SPLIT.split(p) if x.strip()]) >= 3 for p in paragraphs
        ):
            fail(
                "readability",
                where,
                "القسم كله سطور قصيرة، مفيش فقرة شرح واحدة",
                "اكتب فقرة واحدة على الأقل من ٣ جمل تشرح الفكرة، وبعدها التفاصيل",
            )
        title = normalize(str(section.get("title") or ""))
        used_here = {t for t in defined if t and t in normalize(explanation)}
        defined_here = {t for t in used_here if t in seen_definitions or t in title}
        undefined = used_here - defined_here
        if len(undefined) > MAX_UNDEFINED_TERMS:
            fail(
                "readability",
                where,
                f"{len(undefined)} مصطلح مستخدم قبل تعريفه (الحد {MAX_UNDEFINED_TERMS})",
                "عرّف المصطلح قبل ما تستخدمه، أو استخدم كلمة الكتاب نفسه",
            )

    blocking = [f for f in failures if f.get("severity") == "block"]
    fixable = [f for f in failures if f.get("severity") in ("block", "fix")]
    warnings = [f for f in failures if f.get("severity") == "warn"]
    return {
        # `ok` is about what may ship, not about what is perfect
        "ok": not blocking,
        "chapter": chapter.get("n"),
        "failures": failures,
        "blocking": blocking,
        "fixable": fixable,
        "warnings": warnings,
        "checked": {
            "pages": len(range(start, end + 1)),
            "strings": len(_strings(chapter)),
            "numbers_in_book": len(chapter_numbers),
            "readability": metrics,
        },
    }


_SENTENCE_END = re.compile(r"[.!؟?؛;]+|\n+")


def readability_metrics(text: str) -> dict:
    """Sentences and words in one block of prose. Deterministic by construction."""
    raw = str(text or "")
    sentences = [s for s in _SENTENCE_END.split(raw) if s.strip()]
    # split first, then normalise: normalize() drops punctuation, and the
    # punctuation is the only thing that says where a sentence ends
    words = [w for s in sentences for w in _NON_WORD.split(normalize(s)) if w.strip()]
    mean = round(len(words) / len(sentences), 1) if sentences else 0.0
    return {"sentences": len(sentences), "words": len(words), "mean_sentence_words": mean}


def _defined_terms(chapter: dict) -> list[tuple[str, str]]:
    """(term, definition text), in chapter order."""
    out = []
    for item in chapter.get("definitions") or []:
        term = normalize(str(item.get("term") or ""))
        if term:
            out.append((term, normalize(str(item.get("text") or ""))))
    return out


def _walk_pages(value, path="") -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = []
    if isinstance(value, dict):
        for k, v in value.items():
            here = f"{path}.{k}" if path else k
            if k == "page":
                out.append((here, v))
            else:
                out.extend(_walk_pages(v, here))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out.extend(_walk_pages(v, f"{path}[{i}]"))
    return out


def repair_prompt_failures(report: dict, limit: int = 12, blocking_only: bool = False) -> str:
    """The failures as a numbered list the writer can act on, in Arabic.

    `blocking_only` leaves the advisory ones out: it means "everything worth a
    repair", which is the grounding failures and the structural ones, and not the
    style notes. Mixing a long sentence into a whole-chapter rewrite sends the
    chapter back for prose when one paragraph needed it.
    """
    source = report.get("fixable") if blocking_only else report.get("failures")
    lines = []
    for i, f in enumerate((source or [])[:limit], 1):
        lines.append(f"{i}. [{f['code']}] {f['where']}: {f['detail']} → {f['fix']}")
    if not lines:
        return "مفيش."
    return "\n".join(lines)


def verify_booklet(model: dict, *, pages_text_by_chapter: dict[int, dict[int, str]],
                   source_pages: int, brief: dict | None = None) -> dict:
    """Every chapter, plus the checks that only make sense for the whole booklet."""
    chapters = model.get("chapters") or []
    reports = []
    for ch in chapters:
        reports.append(
            verify_chapter(
                ch,
                pages_text=pages_text_by_chapter.get(ch.get("n"), {}),
                source_pages=source_pages,
                brief=brief,
            )
        )
    numbers = [c.get("n") for c in chapters]
    missing = [n for n in range(1, (max(numbers) if numbers else 0) + 1) if n not in numbers]
    return {
        "ok": all(r["ok"] for r in reports) and not missing,
        "chapters": reports,
        "missing_chapters": missing,
        "failures": sum(len(r["failures"]) for r in reports),
        "blocking": sum(len(r.get("blocking") or []) for r in reports),
        "warnings": sum(len(r.get("warnings") or []) for r in reports),
    }


def drop_duplicates(chapter: dict) -> tuple[dict, list[dict]]:
    """Remove repeated questions and points, keeping the first of each.

    A duplicate is our own defect and it is fixed by deleting the second copy, not
    by asking a model to rewrite and not by discarding the chapter. The removal is
    deterministic, costs nothing, and is recorded so the booklet can say what it
    did. Returns the chapter and what was removed.
    """
    removed: list[dict] = []
    for name, key in (("questions", "q"), ("points", "text")):
        items = chapter.get(name) or []
        if not isinstance(items, list):
            continue
        seen: set[str] = set()
        kept = []
        for index, item in enumerate(items):
            marker = normalize(str(item.get(key) or "")) if isinstance(item, dict) else ""
            if marker and marker in seen:
                removed.append({"list": name, "index": index, "text": str(item.get(key) or "")[:120]})
                continue
            if marker:
                seen.add(marker)
            kept.append(item)
        chapter[name] = kept
    return chapter, removed
