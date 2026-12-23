"""Arabic text handling: normalisation, bidi repairs, digits, confidence.

Everything here is deterministic and dependency-free (stdlib only) so the
extraction layers can share one definition of "clean Arabic text".
"""
from __future__ import annotations

import re
import unicodedata

ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
DIGIT_RE = re.compile(r"[0-9\u0660-\u0669\u06F0-\u06F9]")
BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\u061c]")
TATWEEL = "\u0640"
HARAKAT_RE = re.compile(r"[\u064b-\u0652\u0670\u0653-\u0655\u06d6-\u06ed]")
MATH_CHARS = set("=+-×÷±√∑∫≈≠≤≥<>^()[]{}%°|/\\·πΔθλαβγμΩω")

ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
WESTERN_DIGITS = "0123456789"
_AR2W = str.maketrans(ARABIC_DIGITS, WESTERN_DIGITS)
_W2AR = str.maketrans(WESTERN_DIGITS, ARABIC_DIGITS)

# letters that are safe to unify only when the caller wants fuzzy matching
_ALEF_FORMS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})


def is_arabic_char(ch: str) -> bool:
    return bool(ARABIC_CHAR_RE.match(ch))


def arabic_ratio(text: str) -> float:
    letters = [c for c in text if not c.isspace() and not DIGIT_RE.match(c)]
    if not letters:
        return 0.0
    return sum(1 for c in letters if is_arabic_char(c)) / len(letters)


def is_rtl(text: str) -> bool:
    """First strong character decides the paragraph direction (UBA P2/P3)."""
    for ch in text:
        if is_arabic_char(ch):
            return True
        if LATIN_CHAR_RE.match(ch):
            return False
    return True  # digits/punctuation only: in this product, assume Arabic


def math_ratio(text: str) -> float:
    body = [c for c in text if not c.isspace()]
    if not body:
        return 0.0
    math = sum(1 for c in body if c in MATH_CHARS or c.isdigit() or LATIN_CHAR_RE.match(c))
    return math / len(body)


def has_diacritics(text: str) -> bool:
    return bool(HARAKAT_RE.search(text))


def to_western_digits(text: str) -> str:
    return text.translate(_AR2W)


def to_arabic_digits(text: str) -> str:
    return text.translate(_W2AR)


def fix_lam_alef(text: str) -> str:
    """Repair the lam-alef ligature order bug of Arabic PDF text layers.

    Many Word/InDesign exports emit the ligature لا as the two characters ا ل
    in the wrong order, so "الاحتمال" comes out as "االحتمال" and
    "الاتجاه" as "االتجاه". "اال" is not a legal Arabic sequence, so the
    repair is safe to apply repeatedly.
    """
    # "اال" is the common decomposition; "األ"/"اإل"/"اآل" are the same bug with a
    # hamza carrier. Only invalid sequences are touched, so correct "الأ" is safe.
    prev = None
    while prev != text:
        prev = text
        text = text.replace("اال", "الا")
        text = text.replace("األ", "الأ").replace("اإل", "الإ").replace("اآل", "الآ")
    return text


def fix_presentation_forms(text: str) -> str:
    """Map Arabic presentation forms (FB50-FEFF) to base letters."""
    return unicodedata.normalize("NFKC", text)


def clean_controls(text: str) -> str:
    return BIDI_CONTROL_RE.sub("", text)


def normalize(
    text: str,
    *,
    strip_diacritics: bool = False,
    unify_letters: bool = False,
    fix_ligatures: bool = True,
) -> str:
    """Canonical cleaning applied to every extracted line, before segmentation."""
    text = fix_presentation_forms(text)
    text = clean_controls(text)
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    if fix_ligatures:
        text = fix_lam_alef(text)
    if strip_diacritics:
        text = HARAKAT_RE.sub("", text)
    text = text.replace(TATWEEL, "")
    if unify_letters:
        text = text.translate(_ALEF_FORMS).replace("ى", "ي")
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def digit_runs(text: str) -> list[tuple[int, int, str]]:
    out = []
    for m in re.finditer(r"[0-9\u0660-\u0669\u06F0-\u06F9][0-9\u0660-\u0669\u06F0-\u06F9.,:/%\-]*", text):
        out.append((m.start(), m.end(), m.group(0)))
    return out


def reverse_digits_in_rtl_context(text: str) -> str:
    """Undo digit reversal caused by bidi mis-handling in some Arabic text layers.

    Only used when a second source (OCR of the same span) confirms the reversal,
    so this function is deliberately not applied blindly by the extractor.
    """
    def _rev(m):
        core = m.group(0)
        return core[::-1]
    return re.sub(r"(?<=[\u0600-\u06FF]\s?)[0-9]{2,4}(?=\s?[\u0600-\u06FF])", _rev, text)


PAGE_NO_RE = re.compile(r"^\s*(?:صفحة|ص)\s*[.:]?\s*([0-9\u0660-\u0669]{1,4})\s*$|^\s*[-–—]?\s*([0-9\u0660-\u0669]{1,4})\s*[-–—]?\s*$")


def parse_page_label(text: str) -> str | None:
    """Return the printed page number found in a header/footer line, if any."""
    t = to_western_digits(clean_controls(text)).strip()
    m = PAGE_NO_RE.match(t)
    if not m:
        return None
    return (m.group(1) or m.group(2) or "").strip() or None


def confidence_word(value: float) -> float:
    """Tesseract word conf (0-100) to 0-1, clipped."""
    return max(0.0, min(1.0, value / 100.0))


# ---------------------------------------------------------------------------
# Visual-order (reversed) Arabic text layers
# ---------------------------------------------------------------------------
# Some Arabic PDFs store glyphs in visual order, so each word comes out with its
# letters backwards ("ةدحولا" instead of "الوحدة"). Word order is usually intact,
# which makes it detectable without a dictionary: the definite article "ال" ends
# up at the END of words instead of the start, and ta-marbuta "ة" at the START.

_WORD_SPLIT = re.compile(r"(\s+)")
# everything that is not an Arabic letter: digits, Latin, units, punctuation
_NON_ARABIC_RUN = re.compile(r"[^\u0600-\u06FF\s]+")


def _words(text: str) -> list[str]:
    return [w for w in _WORD_SPLIT.split(text) if w.strip()]


def reversal_score(text: str) -> float:
    """>1 means the text looks reversed (article at word end), <1 means normal."""
    words = [w for w in _words(text) if is_arabic_char(w[0]) if w]
    if len(words) < 8:
        return 1.0
    # in reversed text the article "ال" lands at the end of the word, as "لا"
    starts_al = sum(1 for w in words if w.startswith("ال"))
    ends_al = sum(1 for w in words if w.endswith("لا"))
    starts_ta = sum(1 for w in words if w.startswith("ة"))
    ends_ta = sum(1 for w in words if w.endswith("ة"))
    num = ends_al + 2 * starts_ta
    den = starts_al + 2 * ends_ta
    return (num + 1.0) / (den + 1.0)


def looks_reversed(text: str) -> bool:
    return _word_reversed_ratio(text) >= 0.4


def _unreverse_token(token: str) -> str:
    fixed = token[::-1]
    # a reversed number becomes "Ω7.2"; flip non-Arabic runs back
    return _NON_ARABIC_RUN.sub(lambda m: m.group(0)[::-1], fixed)


def _article_share(text: str) -> float:
    words = [w for w in _WORD_SPLIT.split(text) if w.strip() and is_arabic_char(w[0])]
    if not words:
        return 0.0
    return sum(1 for w in words if w.startswith("ال")) / len(words)


def _word_reversed_ratio(text: str) -> float:
    """How strongly the text looks reversed, on a 0..1 scale.

    The signal is the definite article: in logical Arabic many words start with
    "ال"; in a reversed word it lands at the end. So compare the article share of
    the text with the article share of its own reversal - whichever side carries
    more well-formed "ال..." words is the logical one. This works on short cells
    where counting end-of-word "لا" does not.
    """
    words = [w for w in _WORD_SPLIT.split(text) if w.strip() and is_arabic_char(w[0])]
    if len(words) < 2:
        return 0.0
    here = _article_share(text)
    flipped = _article_share(" ".join(_unreverse_token(w) for w in words))
    if flipped <= here:
        return 0.0
    return min(1.0, (flipped - here) / max(here, 0.2))


def reversed_ratio(text: str) -> float:
    """Public form of the per-word reversal ratio, for callers that decide once."""
    return _word_reversed_ratio(text)


def unreverse_words(text: str, force: bool = False) -> str:
    """Repair a visual-order line.

    A visual-order Arabic text layer lays the whole line out right to left, so
    extraction gives reversed letters *and* reversed word order. When the words
    look letter-reversed we undo both; otherwise the line is returned untouched
    rather than being "fixed" into something new.
    """
    if not force and _word_reversed_ratio(text) < 0.4:
        return text
    tokens = [t for t in _WORD_SPLIT.split(text) if t and not t.isspace()]
    return " ".join(_unreverse_token(t) for t in reversed(tokens))
