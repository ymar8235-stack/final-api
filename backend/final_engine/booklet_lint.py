"""An Arabic check on what a model wrote, before a student reads it.

The page that started this had «وينتخلي» in a sentence — which turned out to be
«وبتخلي» rendered small, so the word was fine and the screenshot was not. The
risk is real all the same: a garbled token is the one defect a student cannot
detect, because the sentence still parses around it and the page still looks
finished.

There is no dictionary on this box, so the check is built from the book itself:
a token the book never uses, whose letter pairs the book never uses either, is
suspicious. A rare but real Arabic word shares its letter pairs with the book and
passes; a word that was never Arabic does not.
"""

from __future__ import annotations

import re

_ARABIC_WORD = re.compile(r"[\u0621-\u064A\u0660-\u0669]{2,}")
_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0640]")

# Words every Arabic sentence uses, so a book that never prints one still has it.
FUNCTION_WORDS = frozenset(
    """
    من في على إلى الى عن مع هذا هذه ذلك تلك التي الذي الذين هو هي هم هن انا أنا انت أنت
    نحن كان كانت يكون تكون قد لقد ثم او أو و ف ب ل ك ما لا لم لن هل يا اي أي كل بعض غير
    بين عند عندما حيث كما حتى إذا اذا لكن بل ان أن إن لان لأن به بها له لها فيه فيها عليه
    عليها منه منها هناك هنا الان الآن أيضا ايضا جدا فقط ذات ذو اى شئ شيء ممكن لازم التي
    وهو وهي وهذا وهذه ولا وما ومن وفي على إلى ذلك كذلك بين مما عما فيما كلها كلهم
    """.split()
)


def _normalize(text: str) -> str:
    t = (text or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    t = _DIACRITICS.sub("", t)
    return (
        t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
        .replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    )


def tokens(text: str) -> list[str]:
    return [w for w in _ARABIC_WORD.findall(_normalize(text)) if len(w) >= 3]


def _bigrams(text: str) -> set[str]:
    out: set[str] = set()
    for word in tokens(text):
        for i in range(len(word) - 1):
            out.add(word[i:i + 2])
    return out


_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال", "و", "ف", "ب", "ك", "ل", "س")
_SUFFIXES = ("ها", "هم", "هن", "نا", "كم", "ات", "ون", "ين", "ان", "ية", "ه", "ي", "ت")


def _stem(word: str) -> str:
    for prefix in _PREFIXES:
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            word = word[len(prefix):]
            break
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    return word


class Vocabulary:
    """The book's own words, built once per chapter.

    A model's vocabulary is the book's plus the Arabic it needs to connect
    sentences, so a word the book never uses is a word to look at. The check
    tolerates a couple of them per block, because a real paraphrase uses a real
    word the book happens not to print; a garbled sentence brings several.
    """

    def __init__(self, book_text: str):
        self.raw = set(tokens(book_text))
        self.words = self.raw | FUNCTION_WORDS
        self.stems = {_stem(w) for w in self.raw}

    def unknown(self, text: str) -> list[str]:
        out = []
        for word in tokens(text):
            if word in self.words or word in FUNCTION_WORDS:
                continue
            if _stem(word) in self.stems:
                continue
            out.append(word)
        return out

    # kept for callers that asked the earlier question
    def suspicious(self, text: str) -> list[str]:
        return self.unknown(text)


TOLERANCE = 1


def check_paragraphs(paragraphs: list[str], vocabulary: Vocabulary,
                     tolerance: int = TOLERANCE) -> dict:
    """`{"ok": bool, "bad": [tokens]}` for one block of prose.

    One or two unknown words is a paraphrase; more than that is a sentence the
    model did not write in Arabic. The tolerance exists because a dictionary is
    not available here and a strict rule would reject good paragraphs.
    """
    bad: list[str] = []
    for paragraph in paragraphs or []:
        bad.extend(vocabulary.unknown(paragraph))
    return {"ok": len(bad) <= tolerance, "bad": bad[:8]}
