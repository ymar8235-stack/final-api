"""Quiz generation from the book's own definitional sentences.

The correct option is a term the book defines on a page we can name; the three
distractors are terms the same chapter uses elsewhere. No outside facts.
"""
import os
import random
import re
import sys


from . import arabic, compose, summary  # noqa: E402


def _term_from_sentence(sent):
    s = re.sub(r"^[\-\u2013•\s]+", "", sent)
    if ":" in s[:80]:
        head = s.split(":")[0].strip()
        if 1 <= len(head.split()) <= 5:
            return head, s.split(":", 1)[1].strip()
    m = re.search(r"^(.{3,60}?)\s(?:هو|هي)\s", s)
    if m:
        return m.group(1).strip(), s[m.end():].strip()
    return None, None


def make_quiz(idx, chapter_hint, seed=7, exclude_terms=()):
    heading, segs = summary.chapter_segments(idx, chapter_hint)
    if not segs:
        return {"status": "refused", "reason": "chapter_not_found"}
    defs, pool = [], []
    for s in segs:
        for sent in compose.sentences(s["text"]):
            term, body = _term_from_sentence(sent)
            if term and body and 8 <= len(body.split()) <= 60:
                defs.append({"term": term, "body": body, "page": s["page"], "sent": sent})
            for w in arabic.clean(sent).split():
                w = w.strip("،.:()«»")
                if 4 <= len(w) <= 22 and w not in pool:
                    pool.append(w)
    defs = [d for d in defs if d["term"] not in exclude_terms]
    if not defs:
        return {"status": "refused", "reason": "no_definition_found"}
    rng = random.Random(seed)
    item = rng.choice(defs)
    want = len(item["term"].split())
    distractors = []
    for same_len_only in (True, False):
        for w in pool:
            if w == item["term"] or w in item["term"] or len(w) < 4:
                continue
            if same_len_only and len(w.split()) != want:
                continue
            if w in distractors:
                continue
            distractors.append(w)
            if len(distractors) == 3:
                break
        if len(distractors) == 3:
            break
    options = [item["term"]] + distractors
    rng.shuffle(options)
    body = compose.trim(item["body"], 220)[0]
    return {
        "status": "ok",
        "chapter": heading,
        "question": "إيه المصطلح اللي بيوصفه الكتاب كده: «" + body + "»؟",
        "options": options,
        "answer": item["term"],
        "answer_index": options.index(item["term"]),
        "page": item["page"],
        "source_sentence": item["sent"],
    }
