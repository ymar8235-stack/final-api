"""Extractive answering with citations, and the refusal gates.

Stateless by design: every function takes the index and the term weights it
needs. Nothing is cached at module level, so two documents can be answered
concurrently in one process.

Rule: every academic sentence carries a page and a verbatim quote. The framing
around the quote is conversational glue and says nothing about the subject.
"""
import math
import re

from . import arabic

MAX_QUOTE = 300
_SENT_SPLIT = re.compile(r"(?<=[.؟!])\s+|\n+")
CAUSAL = ("لأن", "لان", "بسبب", "وذلك", "حتى", "كي", "يرجع", "نظرا", "من أجل", "بهدف")
PROCEDURE = ("يتم", "نسجل", "يسجل", "تسجل", "تقوم", "يقوم", "يجب", "وفق", "نقيد", "نضيف", "=", "تطرح")
EXERCISE = ("المطلوب", "الحل", "مثال:")
MIN_COVERAGE = 0.5


def idf(idx, term):
    df = idx.df.get(term, 0)
    return math.log(1 + (idx.N - df + 0.5) / (df + 0.5))


def idf_map_for(idx, qterms):
    return {t: idf(idx, t) for t in qterms}


def tidy(text):
    t = re.sub(r"\)([^()]{1,60})\(", r"(\1)", text)   # )x( -> (x), RTL artifact
    t = re.sub(r"\s*:\s*", ": ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def sentences(text):
    return [s.strip() for s in _SENT_SPLIT.split(text) if s.strip()]


def trim(quote, limit=MAX_QUOTE):
    q = tidy(re.sub(r"^[\-\u2013•\s]+", "", quote))
    if len(q) <= limit:
        return q, False
    out = []
    for w in q.split():
        if len(" ".join(out + [w])) > limit:
            break
        out.append(w)
    return " ".join(out).rstrip("،,") + " …", True


def sentence_score(sent, qterms, intent, idf):
    terms = set(arabic.index_terms(sent))
    score = sum(idf.get(t, 1.0) for t in qterms if arabic.present(t, terms))
    if arabic.is_definition(sent) and intent in ("define", "compare", "question"):
        score *= 1.3
    if intent in ("howto", "causal") and any(c in sent for c in PROCEDURE):
        score *= 1.45
    if intent == "causal" and any(c in sent for c in CAUSAL):
        score *= 1.4
    toks = sent.split()
    if toks and sum(1 for t in toks if any(ch.isdigit() for ch in t)) / len(toks) > 0.25:
        score *= 0.45                       # table row, not a sentence
    if any(c in sent for c in EXERCISE):
        score *= 0.5                        # an exercise prompt is not the answer
    if "رقم الحساب" in sent or "دائن مدين" in sent:
        score *= 0.25                       # a ledger table, not a sentence
    return score


def pick_sentence(text, qterms, intent, idf):
    best, best_score = None, -1.0
    for pos, s in enumerate(sentences(text)):
        sc = sentence_score(s, qterms, intent, idf) * (1.05 if pos == 0 else 1.0)
        if sc > best_score:
            best, best_score = s, sc
    return best or text


def looks_reversed(text, idx):
    """Visual-order Arabic: most words appear in the document only when mirrored."""
    toks = [t for t in arabic.normalize(text).split() if len(t) >= 3 and t not in arabic.STOPWORDS]
    if len(toks) < 3:
        return False
    def mirrored(t):
        fwd = idx.df.get(arabic.stem(t), 0)
        rev = idx.df.get(arabic.stem(t[::-1]), 0)
        return rev >= 3 and rev >= 2 * max(1, fwd)

    return sum(1 for t in toks if mirrored(t)) / len(toks) >= 0.25


def coverage(idx, qterms, seg_i, idf):
    if not qterms:
        return 0.0, list(qterms)
    total = sum(idf.get(t, 1.0) for t in qterms) or 1.0
    doc = idx.doc_terms[seg_i]
    hit, miss = [], []
    for t in qterms:
        (hit if arabic.present(t, doc) else miss).append(t)
    return sum(idf.get(t, 1.0) for t in hit) / total, miss


def _refusal(reason, best, cands, meta, unknown=()):
    return {
        "status": "refused",
        "reason": reason,
        "unknown": list(unknown),
        "coverage": round(best["coverage"], 2) if best else 0.0,
        "missing": best["missing"] if best else [],
        "near": [
            {"page": c["seg"]["page"], "page_label": c["seg"].get("page_label"),
             "heading": c["seg"]["heading"], "snippet": trim(c["seg"]["text"], 120)[0]}
            for c in sorted(cands, key=lambda c: -c["coverage"])[:2]
        ],
        "meta": meta,
    }


def answer(idx, query, qterms, unresolved=(), soft=(), k=10, page_window=None,
           intent="question", min_coverage=MIN_COVERAGE, prefer_table=False):
    soft = set(soft)
    qterms = [t for t in qterms if t not in soft]
    idf = idf_map_for(idx, qterms)
    res, meta = idx.search(query, k=k, qterms=qterms, prefer_table=prefer_table)

    if not qterms:
        return _refusal("no_terms", None, [], meta, unresolved)

    pos_of = {id(s): i for i, s in enumerate(idx.segments)}
    cands = []
    for r in res:
        i = pos_of[id(r["seg"])]
        cov, missing = coverage(idx, qterms, i, idf)
        if page_window is not None and abs(r["seg"]["page"] - page_window) <= 3:
            cov = min(1.0, cov * 1.15)      # the conversation is already here
        cands.append({**r, "coverage": cov, "missing": missing, "idx": i})
    if not cands:
        return _refusal("no_candidates", None, [], meta, unresolved)

    # units whose text came out in visual order cannot be quoted to a student
    clean = [c for c in cands if not looks_reversed(c["seg"]["text"], idx)]
    if clean:
        cands = clean
    else:
        return _refusal("no_candidates", max(cands, key=lambda c: c["coverage"]), cands, meta, unresolved)

    best = max(cands, key=lambda c: (c["coverage"], c["fused"]))

    # gate 1: a word the book never uses means the concept is not in the material
    if unresolved:
        return _refusal("term_not_in_book", best, cands, meta, unresolved)

    # gate 2: the question's rarest word has to sit on the page we answer from
    rarest = max(qterms, key=lambda t: idf[t])
    if not arabic.present(rarest, idx.doc_terms[best["idx"]]):
        return _refusal("core_term_missing", best, cands, meta, [rarest])

    # gate 3: idf-weighted share of the question carried by that page
    if best["coverage"] < min_coverage:
        return _refusal("low_coverage", best, cands, meta)

    # group by page: a page can carry the answer across several segments
    by_page = {}
    for c in cands:
        by_page.setdefault(c["seg"]["page"], []).append(c)
    page_rank = []
    for pg, items in by_page.items():
        items.sort(key=lambda c: -c["coverage"])
        page_rank.append({
            "page": pg,
            "coverage": items[0]["coverage"],
            "second": items[1]["coverage"] if len(items) > 1 else 0.0,
            "fused": max(c["fused"] for c in items),
            "items": items,
        })
    for pr in page_rank:
        pr["def_bonus"] = 0.0
        if intent in ("define", "question", "compare"):
            for c in pr["items"]:
                for sent in sentences(c["seg"]["text"]):
                    if arabic.is_definition(sent) and any(
                        arabic.present(t, set(arabic.index_terms(sent))) for t in qterms
                    ):
                        pr["def_bonus"] = 0.12
                        break
                if pr["def_bonus"]:
                    break
    page_rank.sort(key=lambda p: (-(p["coverage"] + p["def_bonus"]), -p["second"], -p["fused"]))

    pages = []
    for pr in page_rank:
        if pages and pr["coverage"] + pr["def_bonus"] < max(min_coverage, pages[0]["coverage"] * 0.95):
            break
        best_sent, best_sc, best_seg = None, -1.0, None
        for c in pr["items"]:
            for sent in sentences(c["seg"]["text"]):
                if len(sent.split()) < 6:
                    continue
                sc = sentence_score(sent, qterms, intent, idf)
                if sc > best_sc:
                    best_sent, best_sc, best_seg = sent, sc, c["seg"]
        if best_seg is None:                      # every sentence was a fragment
            best_seg = pr["items"][0]["seg"]
            best_sent = best_seg["text"]
        pages.append({
            "page": pr["page"],
            "page_label": best_seg.get("page_label"),
            "heading": best_seg["heading"],
            "quote": trim(best_sent)[0],
            "coverage": round(pr["coverage"], 2),
        })
        if len(pages) == 2:
            break

    return {
        "status": "answered",
        "primary": pages[0],
        "supporting": pages[1] if len(pages) > 1 else None,
        "coverage": round(best["coverage"], 2),
        "meta": meta,
    }
