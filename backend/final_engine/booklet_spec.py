"""What a student may ask for, and the shape the writers must fill.

Two schemas, both plain dicts with validators, because they cross a model
boundary: the brief is the student's side of it, the booklet model is the
writers' side. Keeping them here - not inside a prompt string - is what lets the
verifier and the renderer agree on one shape and lets a test exercise both
without a model.

The booklet model is a superset of the extractive model the renderer was first
built for: `points`, `definitions`, `table` and `questions` keep their meaning,
and `intro`, `sections[].explanation`, `sections[].example` are new. A model
that fills only the old fields still renders, which is how the two paths stayed
comparable while the writer replaced the harvester.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# The brief: what the student asks for

# The default is the product: most students will never open the brief, and what
# they get then has to be the booklet he already approved, not a thinner one.
# These defaults encode his own booklets - explanation first, a worked example
# per idea, comparison tables where the book makes a distinction, questions at
# the end of every chapter with their answers and pages, Arabic throughout, the
# book's own terminology - and the brief is the refinement on top.
BRIEF_DEFAULTS = {
    "goal": "مذكرة مراجعة تشرح الفصل وتختبره",
    # 0 means "size it from the book": about six pages per chapter, clamped to
    # the range he accepts. A student who asks for a number gets that number.
    "pages": 0,
    "depth": "medium",  # brief | medium | deep
    "register": "فصحى مبسطة",  # or "عامية مصرية" for the explanation
    "definitions": True,
    "examples": True,
    "tables": True,
    "questions": True,
    "questions_per_chapter": 15,
    "question_types": ["short", "mcq"],
    "answer_key": True,
    "emphasis": [],  # topics the student wants expanded
    "skip": [],  # topics to leave out
    "exam_focus": False,
    "book_terminology": True,  # keep the book's terms, explain them in Arabic
    "notes": "",
}

DEPTH_WORDS = {
    "brief": "موجز: الفكرة والخلاصة، بلا تفاصيل",
    "medium": "متوسط: شرح كافٍ مع مثال واحد لكل فكرة",
    "deep": "مفصّل: شرح كل فكرة بأمثلتها وربطها بما قبلها",
}

MIN_PAGES, MAX_PAGES = 8, 80


class BriefError(ValueError):
    """The brief is impossible or out of range, and the reason is the caller's."""


def normalize(brief: dict | None) -> dict:
    """Fill defaults and clamp the values a student can set."""
    out = dict(BRIEF_DEFAULTS)
    for key, value in (brief or {}).items():
        if key in out:
            out[key] = value
    try:
        out["pages"] = int(out["pages"])
    except (TypeError, ValueError) as exc:
        raise BriefError("pages must be a number") from exc
    if out["pages"] > 0:
        out["pages"] = max(MIN_PAGES, min(MAX_PAGES, out["pages"]))
    else:
        out["pages"] = 0  # auto: six pages a chapter, resolved once the book is read
    if out["depth"] not in DEPTH_WORDS:
        out["depth"] = "medium"
    try:
        out["questions_per_chapter"] = max(0, min(30, int(out["questions_per_chapter"])))
    except (TypeError, ValueError):
        out["questions_per_chapter"] = BRIEF_DEFAULTS["questions_per_chapter"]
    for key in ("emphasis", "skip", "question_types"):
        value = out.get(key) or []
        if isinstance(value, str):
            value = [v.strip() for v in re.split(r"[،,]", value) if v.strip()]
        out[key] = [str(v).strip() for v in value if str(v).strip()]
    for key in ("definitions", "examples", "tables", "questions", "answer_key", "exam_focus",
                "book_terminology"):
        out[key] = bool(out.get(key))
    return out


# ---------------------------------------------------------------------------
# Which brief a prompt may see

# The booklet is written once per (book, chapter, quality tier) and stored, and
# that only works if the prose is a function of the book and the tier. So the
# brief is split in two:
#
#   prose_brief_text      what a prompt that WRITES PROSE may see: the tier, and
#                         nothing else about the person asking
#   assembly_brief_text   everything that belongs to one student, applied when a
#                         stored chapter is assembled for them
#
# The rule this exists to keep, and it is the one that decides whether the whole
# idea works:
#
#     chapter prose must never depend on who is reading it.
#
# A student's name, goal, notes, emphasis, skip list and exam focus steer the
# assembly and the per-student callout. If any of them reaches a prompt that
# writes prose, two students of the same book need two different chapters, the
# store holds one of them, and the second student is served the first student's
# booklet - which is the defect that makes the store pointless.

# Four variants per chapter, maximum, and only the ones we actually offer. The
# tier is a closed string because it is part of the store's key: free text there
# would be a cache that never hits.
QUALITY_TIERS = ("standard", "brief", "deep", "exam")

# What each tier is, in the words the writer already understands.
TIER_DEPTH = {"standard": "medium", "brief": "brief", "deep": "deep", "exam": "medium"}

# How big a chapter of each tier is, in booklet pages, and how many questions it
# carries. These are the tier's own numbers, not the student's: a request for more
# pages is a request for `deep`, and a request for fewer is a request for `brief`.
# That keeps four chapters per book instead of one per student.
TIER_PAGES = {"standard": 6, "brief": 4, "deep": 9, "exam": 6}
TIER_QUESTIONS = {"standard": 15, "brief": 10, "deep": 20, "exam": 15}

# The prose register is fixed for every tier. It is a real product limitation and
# it is deliberate: a register the student chooses would change the prose, and a
# per-student register cannot be part of a four-value key. When register matters
# enough to offer, it becomes another tier, not another brief field.
PROSE_REGISTER = "فصحى مبسطة"


def tier_of(brief: dict) -> str:
    """Which variant this booklet is, from the two switches the request exposes.

    `depth` and `exam_focus` are declared choices, so they pick the tier; a page
    count far from a tier's own size picks it too. Notes, goal, emphasis and the
    skip list do not - they are not a variant, they are that student's own words,
    and letting them pick the tier would put them back in the key through the side
    door.
    """
    # Read the raw brief, not `normalize()`: normalisation keeps only the fields
    # the request may set and drops `chapters`, which is added once the book is
    # read - and the page count is per chapter, so it needs that number.
    b = brief or {}
    if b.get("exam_focus"):
        return "exam"
    depth = str(b.get("depth") or "medium")
    if depth not in DEPTH_WORDS:
        depth = "medium"
    if depth == "deep":
        return "deep"
    if depth == "brief":
        return "brief"
    try:
        pages = int(b.get("pages") or 0)
        chapters = max(1, int(b.get("chapters") or 1))
    except (TypeError, ValueError):
        return "standard"
    if pages:
        per_chapter = pages / chapters
        if per_chapter >= 9:
            return "deep"
        if per_chapter <= 4:
            return "brief"
    return "standard"


def _questions_word(n: int) -> str:
    """A count that inflects: «١٥ سؤالًا», not «١٥ سؤالاً»."""
    from .booklet import arabic_digits
    from .booklet_blocks import arabic_count

    return arabic_digits(arabic_count(n, ("سؤال", "سؤالان", "أسئلة", "سؤالًا")))


def prose_brief_text(brief: dict) -> str:
    """The brief a prompt that writes prose may see. The tier, and nothing else.

    Every prose prompt carries this and not `assembly_brief_text`, because this is
    the text that decides what the stored chapter says. Two students with the same
    tier get byte-identical prose briefs, which is what makes one stored chapter
    serve both of them.
    """
    tier = tier_of(brief)
    depth = TIER_DEPTH[tier]
    lines = [
        f"الحجم: نحو {TIER_PAGES[tier]} صفحات للفصل، بعمق {DEPTH_WORDS[depth]}.",
        f"الأسلوب: {PROSE_REGISTER}، وبمصطلحات الكتاب نفسها.",
        "الترتيب في كل فصل: شرح يبدأ من الفكرة، ثم مثال محلول، ثم جدول مقارنة لو "
        "الكتاب بيفرّق بين حاجتين، وبعدين أسئلة في آخر الفصل بإجاباتها وأرقام صفحاتها.",
        f"المطلوب في كل فصل: تعريفات، أمثلة محلولة، جداول مقارنة، و"
        f"{_questions_word(TIER_QUESTIONS[tier])} (أسئلة مقالية قصيرة واختيار من متعدد).",
        "الإجابات تكون مع الأسئلة، كل إجابة بجانبها رقم صفحتها في الكتاب.",
    ]
    return "\n".join(lines)


def assembly_brief_text(brief: dict) -> str:
    """Everything that belongs to one student. Assembly only, never a prose prompt.

    This is the text the callout is written from - «ملاحظتك: …» and «ركّز على …» -
    and what the assembler reads to decide how to lay the stored chapter out for
    this student. It is here rather than in the writer because the writer's output
    is shared: the same chapter, assembled differently for each reader.
    """
    b = normalize(brief)
    lines = []
    if b["notes"]:
        lines.append(f"ملاحظتك: {b['notes']}")
    if b["emphasis"]:
        lines.append("ركّز على: " + "، ".join(b["emphasis"]) + ".")
    if b["skip"]:
        lines.append("مش محتاج: " + "، ".join(b["skip"]) + ".")
    # The goal is printed only when the student chose it: the default goal is the
    # product's sentence, and a booklet that opens with the product talking about
    # itself under «ملاحظتك» reads like a form letter.
    if b["goal"] and b["goal"] != BRIEF_DEFAULTS["goal"]:
        lines.append(f"الهدف: {b['goal']}.")
    return "\n".join(lines)


def brief_text(brief: dict) -> str:
    """The brief as one Arabic paragraph, for assembly and for the record.

    NOT for a prompt that writes prose: see `prose_brief_text` above. This is the
    whole brief, including the student's own words, and a prose prompt that reads
    it makes the stored chapter personal to one reader.
    """
    b = normalize(brief)
    wants = []
    if b["definitions"]:
        wants.append("تعريفات")
    if b["examples"]:
        wants.append("أمثلة محلولة")
    if b["tables"]:
        wants.append("جداول مقارنة")
    if b["questions"]:
        kinds = "، ".join({"short": "أسئلة مقالية قصيرة", "mcq": "اختيار من متعدد",
                           "true_false": "صح وخطأ"}.get(k, k) for k in b["question_types"])
        wants.append(f"{b['questions_per_chapter']} سؤالًا لكل فصل ({kinds})")
    size = (
        f"نحو {b['pages']} صفحة للمذكرة كلها"
        if b["pages"]
        else "نحو ٦ صفحات لكل فصل تطلبه، وحد أقصى ٨٠ صفحة للمذكرة"
    )
    lines = [
        f"الهدف: {b['goal']}.",
        f"الحجم: {size}، بعمق {DEPTH_WORDS[b['depth']]}.",
        f"الأسلوب: {b['register']}، وبمصطلحات الكتاب نفسها.",
        "الترتيب في كل فصل: شرح يبدأ من الفكرة، ثم مثال محلول، ثم جدول مقارنة لو "
        "الكتاب بيفرّق بين حاجتين، وبعدين أسئلة في آخر الفصل بإجاباتها وأرقام صفحاتها.",
        f"المطلوب في كل فصل: {'، '.join(wants) if wants else 'شرح فقط'}.",
    ]
    if b["answer_key"]:
        lines.append("الإجابات تكون مع الأسئلة، كل إجابة بجانبها رقم صفحتها في الكتاب.")
    if b["emphasis"]:
        lines.append("وسّع في: " + "، ".join(b["emphasis"]) + ".")
    if b["skip"]:
        lines.append("اختصر أو استبعد: " + "، ".join(b["skip"]) + ".")
    if b["exam_focus"]:
        lines.append("ركّز على ما يصلح للامتحان: التعريفات الدقيقة، الفروق، الخطوات، والأخطاء الشائعة.")
    if b["notes"]:
        lines.append(f"ملاحظة الطالب: {b['notes']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The booklet model: what the writers must produce


class ModelError(ValueError):
    """The booklet model is malformed. The verifier reports this, the writer fixes it."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ModelError(message)


def validate_model(model: dict) -> dict:
    """Structural checks only. Grounding is the verifier's job, not this one."""
    _require(isinstance(model, dict), "booklet model must be an object")
    for key in ("title_ar", "chapters", "source"):
        _require(key in model, f"missing {key}")
    chapters = model["chapters"]
    _require(isinstance(chapters, list) and chapters, "booklet has no chapters")
    seen = set()
    for ch in chapters:
        n = ch.get("n")
        _require(isinstance(n, int), "chapter number must be an integer")
        _require(n not in seen, f"chapter {n} appears twice")
        seen.add(n)
        _require(bool(ch.get("title_ar")), f"chapter {n} has no title")
        _require(isinstance(ch.get("page_start"), int), f"chapter {n} has no start page")
        _require(ch["page_start"] >= 1, f"chapter {n} starts before page 1")
        sections = ch.get("sections") or []
        _require(bool(sections) or bool(ch.get("points")), f"chapter {n} has nothing in it")
        for s in sections:
            _require(bool(s.get("title")), f"chapter {n} has a section with no title")
            _require(isinstance(s.get("page"), int) and s["page"] >= 1,
                     f"chapter {n}: section «{s.get('title')}» has no page")
        for q in ch.get("questions") or []:
            _require(bool(q.get("q")), f"chapter {n} has an empty question")
            _require(bool(q.get("a")), f"chapter {n}: question «{q.get('q')[:40]}» has no answer")
            _require(isinstance(q.get("page"), int), f"chapter {n}: question has no page")
            if q.get("kind") == "mcq":
                _require(len(q.get("options") or []) >= 2, "an MCQ needs at least two options")
                _require(q.get("answer_index") is not None, "an MCQ needs answer_index")
    return model


def empty_chapter(n: int, title_ar: str, page_start: int, page_end: int) -> dict:
    return {
        "n": n,
        "title_ar": title_ar,
        "title_en": "",
        "page_start": page_start,
        "page_end": page_end,
        "intro": "",
        "sections": [],
        "points": [],
        "definitions": [],
        "table": None,
        "questions": [],
    }


def resolve_pages(brief: dict, chapters: int) -> dict:
    """Turn "auto" into a number once the chapters being written are known.

    Six pages a chapter, with no book-sized floor: a student who asks for one
    chapter gets a six-page booklet that is finished, not a fragment of a
    bigger one.
    """
    out = dict(brief)
    if not out.get("pages"):
        out["pages"] = max(4, min(MAX_PAGES, 6 * max(1, chapters)))
    return out


def totals(model: dict) -> dict:
    chapters = model.get("chapters") or []
    return {
        "chapters": len(chapters),
        "sections": sum(len(c.get("sections") or []) for c in chapters),
        "points": sum(len(c.get("points") or []) for c in chapters),
        "definitions": sum(len(c.get("definitions") or []) for c in chapters),
        "examples": sum(
            1 for c in chapters for s in (c.get("sections") or []) if s.get("example")
        ),
        "questions": sum(len(c.get("questions") or []) for c in chapters),
        "tables": sum(
            (1 if c.get("table") else 0)
            + sum(1 for s in (c.get("sections") or []) if s.get("table"))
            for c in chapters
        ),
        "words": sum(
            len(re.findall(r"\S+", " ".join(filter(None, [c.get("intro", "")] + [
                p for s in (c.get("sections") or []) for p in (s.get("explanation") or [])
            ]))))
            for c in chapters
        ),
    }
