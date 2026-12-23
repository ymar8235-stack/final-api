"""Chapter summary that keeps a page for every point.

It is extractive on purpose: a summary cannot invent because it never writes a
sentence of its own. Each bullet is a sentence from the book plus its page.
"""
import os
import re
import sys


from . import arabic, compose  # noqa: E402


def chapter_segments(idx, chapter_hint, max_pages=None):
    """Pick the segments of the chapter the student named (fuzzy on the title)."""
    hint_terms = set(arabic.index_terms(chapter_hint))
    headings = {}
    for s in idx.segments:
        if s["heading"]:
            headings.setdefault(s["heading"], []).append(s)
    best, best_overlap = None, 0
    for h in headings:
        ov = len(hint_terms & set(arabic.index_terms(h)))
        if ov > best_overlap:
            best, best_overlap = h, ov
    if not best:
        return None, []
    segs = headings[best]
    if max_pages:
        segs = segs[: max_pages]
    return best, segs


def summarize(idx, chapter_hint, n_points=7):
    heading, segs = chapter_segments(idx, chapter_hint)
    if not segs:
        return {"status": "refused", "reason": "chapter_not_found"}
    # score every sentence by how much of the chapter's own vocabulary it carries
    df_local = {}
    cand = []
    for s in segs:
        for sent in compose.sentences(s["text"]):
            terms = set(arabic.index_terms(sent))
            if len(terms) < 5:
                continue
            cand.append({"sent": sent, "terms": terms, "page": s["page"], "pos": len(cand)})
    for c in cand:
        for t in c["terms"]:
            df_local[t] = df_local.get(t, 0) + 1
    n = max(1, len(cand))
    for c in cand:
        # centroid-ish score: rare-in-chapter terms count more, definitional sentences count more
        c["score"] = sum(1.0 / (1 + abs(df_local[t] - n / 3)) for t in c["terms"])
        if arabic.is_definition(c["sent"]):
            c["score"] *= 1.3
    picked = []
    for c in sorted(cand, key=lambda x: -x["score"]):
        if any(j["page"] == c["page"] and len(j["terms"] & c["terms"]) / max(1, len(c["terms"])) > 0.5 for j in picked):
            continue
        picked.append(c)
        if len(picked) >= n_points:
            break
    picked.sort(key=lambda x: x["pos"])
    points = [
        {"page": c["page"], "text": compose.trim(c["sent"], 300)[0]} for c in picked
    ]
    pages = sorted({c["page"] for c in cand})
    return {
        "status": "ok",
        "chapter": heading,
        "pages": f"{pages[0]}-{pages[-1]}",
        "points": points,
        "source_sentences": len(cand),
    }
