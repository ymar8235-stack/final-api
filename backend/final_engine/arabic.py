"""Arabic text handling for Final's engines.

Everything here exists because Arabic retrieval is not English retrieval:
  - PDFs hand back presentation forms, bidi marks and broken lam-alef ligatures.
  - Hamza/alef/ya/ta-marbuta spellings vary between the book and the student.
  - Students type Egyptian colloquial, the book is written in MSA.
"""
import re
import unicodedata

# --- characters -------------------------------------------------------------

_BIDI = dict.fromkeys(
    map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u061c\u2066\u2067\u2068\u2069\ufeff"), None
)
_DIAC = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_AR_LETTERS = re.compile(r"[^\u0621-\u064aA-Za-z0-9\s]")

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

STOPWORDS = set(
    """
    من في على الى إلى عن مع هذا هذه ذلك تلك التي الذي الذين اللاتي هو هي هم هن انا أنا انت أنت
    نحن كان كانت يكون تكون قد لقد ثم او أو و ف ب ل ك ما لا لم لن هل يا اي أي كل بعض غير بين
    عند عندما حيث كما حتى إذا اذا لكن بل ان أن إن لان لأن به بها له لها فيه فيها عليه عليها منه منها
    هناك هنا الان الآن أيضا ايضا جدا فقط ذات ذو اى اي شئ شيء ممكن لازم
    """.split()
)

# Egyptian colloquial -> MSA. Applied to the query only; the book stays as printed.
COLLOQUIAL = {
    "ايه": "", "إيه": "", "اييه": "", "شنو": "", "ايه؟": "",
    "ليه": "لماذا", "ليه؟": "لماذا", "لميه": "لماذا", "ليش": "لماذا",
    "ازاي": "كيف", "إزاي": "كيف", "كيفاش": "كيف",
    "امتى": "متى", "إمتى": "متى", "فين": "أين", "وين": "أين",
    "عايز": "أريد", "عاوز": "أريد", "محتاج": "أريد", "ممكن": "",
    "ده": "هذا", "دي": "هذه", "دا": "هذا", "دول": "هذه", "دلوقتي": "الآن",
    "يعني": "معنى", "يعنى": "معنى", "طب": "", "طيب": "",
    "مش": "لا", "كمان": "أيضا", "برضو": "أيضا", "بردو": "أيضا",
    "حاجة": "شيء", "حاجه": "شيء", "بتاع": "خاص", "بتاعة": "خاصة",
    "اشرحلي": "اشرح", "اشرحلى": "اشرح", "قولي": "اذكر", "وريني": "وضح",
    "بيسجل": "يسجل", "بنسجل": "نسجل", "بتحسب": "تحسب", "بحسب": "احسب",
    "بتتعمل": "تعمل", "بتتعامل": "تعامل", "بيتعمل": "يعمل", "اتعمل": "عمل",
    "داخل": "في", "عشان": "لأن", "علشان": "لأن", "بس": "لكن",
    "اللي": "", "اللى": "", "الي": "", "الل": "",
    # --- verbs: Egyptian present forms -> the book's noun or MSA verb
    "امتي": "", "امته": "", "ايمتي": "", "بتاع": "خاص", "بتاعه": "خاص",
    "بفتح": "فتح", "بفتحه": "فتح", "بستخدم": "استخدام", "بستعمل": "استعمال",
    "بسجل": "تسجيل", "بنسجل": "تسجيل", "بقييد": "قيد", "بقيد": "قيد",
    "برحل": "ترحيل", "بنرحل": "ترحيل", "برصد": "ترصيد", "بترصد": "ترصيد",
    "بعمل": "اعداد", "بنعمل": "اعداد", "بيعمل": "اعداد",
    "بحسب": "احتساب", "بنحسب": "احتساب", "بيتحسب": "احتساب", "بتتحسب": "احتساب",
    "بجرد": "جرد", "بجردها": "جرد", "بظبط": "تسويه", "بضبط": "تسويه",
    "بقفل": "اقفال", "بنقفل": "اقفال", "بيقفل": "اقفال", "بتقفل": "اقفال",
    "بيتقفل": "اقفال", "بتتقفل": "اقفال", "يتقفل": "اقفال", "تتقفل": "اقفال",
    "نقفل": "اقفال", "يقفل": "اقفال", "تقفل": "اقفال", "منقفل": "اقفال",
    "بيتقفلوا": "اقفال", "اقفل": "اقفال", "أقفل": "اقفال",
    "بصفي": "تصفيه", "بشتري": "شراء", "بنشتري": "شراء", "ببيع": "بيع",
    "بودع": "ايداع", "بسحب": "سحب", "بحول": "تحويل", "بدفع": "دفع",
    "بستلم": "استلام", "بستخرج": "استخراج", "بيبقى": "يكون", "بتبقى": "يكون", "بيقى": "يكون",
    "بتفرق": "فرق", "بيفرق": "فرق", "بتعني": "معنى", "بيعني": "معنى",
    "بيمثل": "تمثيل", "بتعتبر": "اعتبار", "بيعتمد": "اعتماد",
    # --- nouns/idioms that the book spells differently
    "لزمه": "اهميه", "لزمتها": "اهميه", "فايده": "اهميه", "الغرض": "اهميه",
    "دفتر": "يوميه", "الدفاتر": "يوميه", "حساباته": "حسابات",
    "قيمه": "قيمة", "نسبه": "نسبة", "مصاريف": "اعباء", "مصروفات": "اعباء",
    "ايرادات": "نواتج", "الايراد": "نواتج", "اصول": "تثبيتات",
    "فلوس": "نقديه", "كاش": "نقديه", "مبلغ": "مبلغ",
}

# Subject synonyms a student mixes up with the book's wording.
SYNONYMS = {
    "قيد": ["تسجيل", "يومية"],
    "قيود": ["تسجيل", "يومية"],
    "أصول": ["تثبيتات", "اصول"],
    "اصل": ["تثبيتات"],
    "اهتلاك": ["استهلاك", "اهتلاكات"],
    "استهلاك": ["اهتلاك"],
    "خصوم": ["التزامات"],
    "التزامات": ["خصوم"],
    "مصروف": ["أعباء", "charges"],
    "ايراد": ["نواتج", "إيرادات"],
    "نقدية": ["صندوق", "بنك"],
    "بضاعة": ["مخزونات", "مخزون"],
    "مخزون": ["بضاعة", "مخزونات"],
    "ربح": ["نتيجة", "صافي"],
    "ميزان": ["مراجعة"],
    "دفتر": ["يومية", "أستاذ"],
    "اهميه": ["الغرض", "الهدف", "فائدة"],
    "لزمه": ["اهميه", "الغرض"],
    "قسط": ["اقساط", "اهتلاك"],
    "اقساط": ["اهتلاك"],
    "نتيجه": ["ربح", "صافي"],
    "ربح": ["نتيجه", "صافي"],
    "ميزانيه": ["ميزان", "الميزانية"],
    "قوائم": ["قائمه", "المالية"],
    "مبدا": ["مبادئ", "قواعد"],
    "مبادئ": ["مبدا", "قواعد"],
}

# question cues that carry no subject matter of their own
CUE_STOP = {
    "لماذا", "كيف", "هذا", "هذه", "معنى", "تعريف", "اشرح", "فرق", "مثال", "اكثر", "تاني",
    "وضح", "اذكر", "ماذا", "اين", "متي", "احسب", "خطوه", "خطوات", "طريقه", "سؤال", "اسئله",
    # references to the source itself, not to the subject
    "كتاب", "الكتاب", "مذكره", "ملزمه", "محاضره", "ماده", "عندك", "موجود", "بيقول", "بيقولها",
}

_DEF_PATTERNS = [
    "هو ", "هي ", "هما ", "تعرف بأنها", "يعرف بأنه", "يقصد ب", "عبارة عن",
    "هي تلك", "هو ذلك", "تعرف على أنها", "يمكن تعريف",
]


def clean(text: str) -> str:
    """Display-faithful cleanup: safe to show to the student."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text)
    t = t.translate(_BIDI)
    t = t.replace("\u0640", "")           # tatweel
    t = _DIAC.sub("", t)
    # PDF lam-alef ligatures come back in the wrong order: األول -> الأول
    t = t.replace("األ", "الأ").replace("اإل", "الإ").replace("اآل", "الآ")
    t = re.sub(r"(?<![\u0621-\u064a])اال", "الا", t)   # االقتصادية -> الاقتصادية
    for a, b in (("واال", "والا"), ("فاال", "فالا"), ("باال", "بالا"), ("كاال", "كالا"), ("إال", "إلا")):
        t = t.replace(a, b)
    t = re.sub(r"[ \t]+", " ", t)
    return t


def normalize(text: str) -> str:
    """Matching form: unify hamza/alef/ya/ta-marbuta, strip punctuation."""
    t = clean(text).translate(_DIGITS)
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    t = t.replace("ى", "ي").replace("ئ", "ي").replace("ؤ", "و")
    t = t.replace("ة", "ه")
    t = _AR_LETTERS.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


_STOP_RAW = STOPWORDS
STOPWORDS = {w.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")
             for w in _STOP_RAW}


def tokens(text: str) -> list:
    return [w for w in normalize(text).split() if w and w not in STOPWORDS]


_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال", "و", "ف", "ب", "ك", "ل")
_SUFFIXES = ("ها", "هم", "هن", "كما", "كم", "كن", "نا", "ات", "ون", "ين", "ان", "ية", "يه", "ه", "ي", "ك")


def stem(tok: str) -> str:
    """Light stemmer: article + one prefix + one suffix, length-guarded."""
    for p in _PREFIXES:
        if tok.startswith(p) and len(tok) - len(p) >= 3:
            tok = tok[len(p):]
            break
    for s in _SUFFIXES:
        if tok.endswith(s) and len(tok) - len(s) >= 3:
            tok = tok[: -len(s)]
            break
    return tok


def fold_lam_alef(tok: str) -> str:
    """Collapse لا / ال inside a token so 'العالقة' and 'العلاقة' meet.

    Extraction swaps the two letters; folding both to a single marker keeps
    indexing and querying consistent without needing a dictionary.
    """
    return tok.replace("لا", "ل").replace("ال", "ل")


def index_terms(text: str) -> list:
    out = []
    for w in tokens(text):
        s = stem(w)
        out.append(s)
        f = fold_lam_alef(s)
        if f != s:
            out.append(f)
    return out


def query_words(text: str) -> list:
    """Question -> content words, in the book's own vocabulary where possible."""
    words = normalize(text).split()
    out = []
    for w in words:
        if w in STOPWORDS or w in CUE_STOP:
            continue
        rep = COLLOQUIAL.get(w)
        if rep is None and w[:1] in ("و", "ف") and w[1:] in COLLOQUIAL:
            rep = COLLOQUIAL[w[1:]]        # وإيه -> ايه
        if rep is not None:
            if not rep or normalize(rep) in CUE_STOP or normalize(rep) in STOPWORDS:
                continue
            out.append(rep)
        else:
            out.append(w)
    return out


def mapped_words(text: str) -> set:
    """Which of the question's words came out of the colloquial map.

    Those are my translation of the student's wording, not the book's vocabulary,
    so they must never become a required term in the refusal gate.
    """
    out = set()
    for w in normalize(text).split():
        rep = COLLOQUIAL.get(w)
        if rep is None and w[:1] in ("و", "ف") and w[1:] in COLLOQUIAL:
            rep = COLLOQUIAL[w[1:]]
        if rep:
            out.add(stem(normalize(rep)))
    return out


def term_candidates(word: str) -> list:
    """Every spelling this word could be indexed under."""
    cands = [stem(word), fold_lam_alef(stem(word))]
    for syn in SYNONYMS.get(word, []) + SYNONYMS.get(stem(word), []):
        cands.append(stem(normalize(syn)))
    seen, out = set(), []
    for c in cands:
        if c and c not in seen and c not in STOPWORDS and c not in CUE_STOP:
            seen.add(c)
            out.append(c)
    return out


def query_terms(text: str, keep_cues: bool = False) -> list:
    """Flattened candidate terms (kept for callers that do not need the gate)."""
    terms = []
    for w in query_words(text):
        for c in term_candidates(w):
            if c not in terms:
                terms.append(c)
    return terms


VERB_PREFIX = set("بتينأا")


def looks_inflected(word: str) -> bool:
    """Egyptian verb forms (بنقفل، يطلع، بتسجل) are not missing concepts."""
    w = word
    for p in ("وال", "بال", "ال", "و", "ف"):
        if w.startswith(p) and len(w) - len(p) >= 3:
            w = w[len(p):]
            break
    return bool(w) and w[0] in VERB_PREFIX and 3 <= len(w) <= 8


def looks_reversed(text: str) -> bool:
    """Visual-order Arabic from an extractor: 'ةيبساحملا ضورفلا' instead of the logical order.

    Such a unit cannot be quoted to a student and cannot be matched, so it is kept
    out of evidence. Marker: the definite article ends up at the end of words.
    """
    toks = [t for t in text.split() if t]
    if len(toks) < 3:
        return False
    tail = sum(1 for t in toks if t.endswith("لا"))
    head = sum(1 for t in toks if t.startswith("ة"))
    return (tail + head) / len(toks) >= 0.3


def present(term: str, doc_terms) -> bool:
    """Is this query term carried by the passage, allowing Arabic morphology?

    Exact match first, then prefix/substring (سجل inside تسجيل), then trigram
    overlap (spelling variants the stemmer could not line up).
    """
    if term in doc_terms:
        return True
    tg = None
    for v in doc_terms:
        if len(term) >= 4 and (term in v or v in term):
            return True
        if len(term) >= 3 and abs(len(v) - len(term)) <= 4:
            if tg is None:
                tg = char_ngrams(term, 3)
            vg = char_ngrams(v, 3)
            if vg and len(tg & vg) / len(tg | vg) >= 0.55:
                return True
    return False


def char_ngrams(text: str, n: int = 3) -> set:
    t = normalize(text).replace(" ", "")
    return {t[i: i + n] for i in range(max(0, len(t) - n + 1))}


def is_definition(sentence: str) -> bool:
    s = clean(sentence)
    return any(p in s for p in _DEF_PATTERNS)
