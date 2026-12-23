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
AMBIGUITY_RATIO = 0.95
# Section tiebreaker: among candidates that are effectively tied on coverage,
# prefer the one whose section title shares a term with the question. It can never
# refuse and never rescues a candidate a gate would reject, but it is OFF: it is a
# no-op on the book as shipped (no section titles exist), and on reconstructed
# titles it turned one probe from right to wrong without fixing the case it was
# built for. See the changelog. Kept behind the flag so it can be measured the day
# real titles land.
SECTION_TIEBREAK = False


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


CODE_LABELS = ("رقم الحساب", "رقم حساب", "الحساب رقم", "رمز الحساب", "كود الحساب", "كود")


def _names_a_code(quote, head, asked_codes=()):
    """A code lookup is answered only by a quote that names the code.

    A row of amounts is not an answer to "what is the account number", even when
    it is a real row on a real page: the student asked for a code and the quote
    has to carry one. This is containment, not retrieval: the same rule the rest
    of the engine follows, applied to numbers.
    """
    q = quote or ""
    if any(label in q for label in CODE_LABELS):
        return True
    for code in asked_codes:
        if code and code in q:
            return True
    if head and any(ch.isdigit() for ch in head) and head in q:
        return True
    return False


def row_quote(seg):
    """A table row is quoted with its column names, never as bare cells."""
    table = seg.get("table") or {}
    header = [(h or "").strip() for h in (table.get("header") or [])]
    cells = table.get("cells") or []
    # A row whose table has a blank header cell (merged or missing label) is
    # quoted as the extractor wrote it: it names the column positionally there,
    # which is where the column is, not what the book called it.
    if header and any(not h for h in header):
        text = (seg.get("text") or "").strip()
        return text if "|" in text else ""
    if header and cells and len(header) == len(cells):
        if all((c or "").strip() in header for c in cells):
            return ""                      # this row *is* the header
        parts = [f"{h}: {(c or '').strip()}" for h, c in zip(header, cells)
                 if c and c.strip()]
        if parts:
            return " | ".join(parts)
    text = (seg.get("text") or "").strip()
    if "| |" in text and len(text.split()) < 12:      # empty cells: a layout, not a row
        return ""
    if looks_tabular(text) and len(text.split()) <= 4:
        return ""
    return text


def focus(quote, qterms):
    """Start the quote at the clause that names the asked term.

    A block can open with the tail of the previous paragraph, or with a table of
    numbers; the student needs the sentence that introduces the thing they asked
    about.
    """
    clauses = re.split(r"\s+[\-\u2013\u2022]\s*|\.\s+|\n+", quote)
    clauses = [c.strip() for c in clauses if c.strip()]
    wanted = set(qterms)
    for i, c in enumerate(clauses):
        if set(arabic.index_terms(c)) & wanted:
            return " ".join(clauses[i:])
    return quote


def looks_tabular(text):
    toks = text.split()
    if not toks:
        return True
    return sum(1 for t in toks if any(ch.isdigit() for ch in t)) / len(toks) > 0.2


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

    qt = set(qterms)

    def _section_match(seg):
        st = set(arabic.index_terms(seg.get("section_title") or ""))
        return bool(st & qt)

    def _rank_key(c):
        return (round(c["coverage"], 2),
                _section_match(c["seg"]) if SECTION_TIEBREAK else False,
                c["fused"])

    best = max(cands, key=_rank_key)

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

    # The quote has to contain the term the question is actually about, not
    # merely share words with the question. If it does not, we have not found
    # the answer and we say so.
    # the head term may come from the dialect map, as long as the book itself
    # uses it: «بيتقفل» -> «إقفال» is the subject, not my invention
    head = rarest
    head_hits = [c for c in cands
                 if arabic.present(head, set(arabic.index_terms(c["seg"].get("text", "")))
                                   | set(arabic.index_terms(c["seg"].get("heading", ""))))]
    if not head_hits:
        return _refusal("head_term_missing", best, cands, meta, [head])
    cands = head_hits            # a page without the head term is not evidence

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
            "section": any(_section_match(c["seg"]) for c in items) if SECTION_TIEBREAK else False,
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
    page_rank.sort(key=lambda p: (-round(p["coverage"] + p["def_bonus"], 2),
                                  -p["section"], -p["second"], -p["fused"]))

    # Two pages with the same evidence are not an unknown: they are two real
    # quotes. Show both, with their locators, and let the student read.
    two_sides = False
    if len(page_rank) > 1:
        first, second = page_rank[0], page_rank[1]
        lex_first = max(c["lexical"] for c in first["items"])
        lex_second = max(c["lexical"] for c in second["items"])
        two_sides = (abs(second["coverage"] - first["coverage"]) < 0.02
                     and abs(second["def_bonus"] - first["def_bonus"]) < 0.01
                     and lex_second >= lex_first * AMBIGUITY_RATIO)

    pages = []
    for pr in page_rank:
        if pages and not two_sides:
            primary_terms = set(arabic.index_terms(pages[0]["quote"]))
            adds = any(not arabic.present(t, primary_terms) for t in qterms)
            if not adds or pr["coverage"] + pr["def_bonus"] < pages[0]["coverage"] - 0.02:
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
        if best_seg.get("kind") == "table_row":
            rq = row_quote(best_seg)
            if not rq:
                continue                          # a bare header is not an answer
            quote = trim(rq)[0]
        else:
            quote = trim(focus(best_sent, qterms))[0]
        # the quote itself must carry the head term, and enough of the question to
        # be about it - not a page that merely repeats one of the words
        # Phrase-level containment: the question's terms must meet inside ONE
        # clause of the quote, not be scattered across the page. «إقفال» and
        # «الحساب» in different paragraphs is not an answer about closing an account.
        needed = 2 if len(qterms) >= 2 else 1
        ok = False
        clauses = [quote] if best_seg.get("kind") == "table_row" else re.split(
            r"\s+[\-\u2013\u2022]\s*|\.\s+|\n+|:\s*", quote)
        for clause in clauses:
            terms = set(arabic.index_terms(clause))
            if not arabic.present(head, terms):
                continue
            if sum(1 for t in qterms if arabic.present(t, terms)) >= needed:
                ok = True
                break
        if not ok:
            continue
        if pages and looks_tabular(quote):
            break
        pages.append({
            "page": pr["page"],
            "page_label": best_seg.get("page_label"),
            "heading": best_seg["heading"],
            "section_title": best_seg.get("section_title"),
            "quote": quote,
            "coverage": round(pr["coverage"], 2),
        })
        if len(pages) == 2:
            break

    if not pages:
        return _refusal("head_term_missing", best, cands, meta, [head])

    # A code lookup needs a row that names the code. When the extractor could
    # not give us one (an unparsed table, or a table whose header row was
    # missing), the honest answer is that we cannot cite the code, not a nearby
    # paragraph that happens to share a number.
    if prefer_table and not _names_a_code(pages[0]["quote"], head, meta.get("codes") or []):
        return _refusal("code_lookup_without_row", best, cands, meta, [head])

    return {
        "status": "answered",
        "primary": pages[0],
        "supporting": pages[1] if len(pages) > 1 else None,
        "mode": "two_sides" if (two_sides and len(pages) > 1) else "single",
        "coverage": round(best["coverage"], 2),
        "meta": meta,
    }
