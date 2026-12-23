"""Hybrid index: BM25 over Arabic stems + fuzzy term expansion + dense vectors.

Dense retrieval proposes, lexical evidence disposes: a passage that only the
embedding likes is never allowed to become an answer on its own.
"""
import json
import math
import re
import os
import pickle
import sys
from collections import Counter, defaultdict

import numpy as np


from . import arabic  # noqa: E402

DENSE_MODEL = "intfloat/multilingual-e5-small"
K1, B = 1.35, 0.72


class Index:
    def __init__(self, segments, dense=True, dense_matrix=None):
        self.segments = segments
        self.dense_enabled = dense
        self._build_lexical()
        if dense:
            self._build_dense(dense_matrix)

    # --- lexical ---------------------------------------------------------
    def _build_lexical(self):
        self.postings = defaultdict(list)   # term -> [(doc, tf)]
        self.doc_terms = []
        self.doc_len = []
        for i, s in enumerate(self.segments):
            terms = arabic.index_terms(s["text"]) + arabic.index_terms(s["heading"]) * 2
            tf = Counter(terms)
            self.doc_terms.append(set(tf))
            self.doc_len.append(max(1, len(terms)))
            for t, c in tf.items():
                self.postings[t].append((i, c))
        self.N = len(self.segments)
        self.avgdl = sum(self.doc_len) / max(1, self.N)
        self.df = {t: len(p) for t, p in self.postings.items()}
        # trigram postings over the vocabulary, for spelling variants
        self.vocab = list(self.postings)
        self.tri = defaultdict(set)
        for t in self.vocab:
            for g in arabic.char_ngrams(t, 3):
                self.tri[g].add(t)

    def bm25(self, qterms, weights=None):
        scores = np.zeros(self.N)
        weights = weights or {}
        for t in qterms:
            post = self.postings.get(t)
            if not post:
                continue
            w = weights.get(t, 1.0)
            idf = math.log(1 + (self.N - self.df[t] + 0.5) / (self.df[t] + 0.5))
            for d, tf in post:
                denom = tf + K1 * (1 - B + B * self.doc_len[d] / self.avgdl)
                scores[d] += w * idf * tf * (K1 + 1) / denom
        return scores

    def expand(self, qterms, min_jac=0.5, top=3):
        """Spelling-variant repair: map an unknown term to close vocabulary terms."""
        extra, weights = [], {}
        for t in qterms:
            if t in self.postings:
                continue
            gs = arabic.char_ngrams(t, 3)
            cand = Counter()
            for g in gs:
                for v in self.tri.get(g, ()):
                    cand[v] += 1
            scored = []
            for v, _ in cand.most_common(40):
                vg = arabic.char_ngrams(v, 3)
                # Dice over trigrams: tolerant of one dropped letter (ASR, typos)
                dice = 2 * len(gs & vg) / max(1, len(gs) + len(vg))
                if dice >= min_jac:
                    scored.append((dice, v))
            scored.sort(reverse=True)
            for jac, v in scored[:top]:
                extra.append(v)
                weights[v] = round(0.55 * jac, 3)
        return extra, weights

    # --- dense -----------------------------------------------------------
    def _build_dense(self, dense_matrix=None):
        import os

        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(DENSE_MODEL)
        if dense_matrix and os.path.exists(dense_matrix):
            self.matrix = np.load(dense_matrix)
            return
        texts = [f"passage: {s['heading']}\n{s['text']}" for s in self.segments]
        self.matrix = self.model.encode(
            texts, batch_size=32, normalize_embeddings=True, show_progress_bar=False
        ).astype(np.float32)

    def dense(self, query):
        q = self.model.encode([f"query: {query}"], normalize_embeddings=True)[0]
        return self.matrix @ q.astype(np.float32)

    # --- fusion ----------------------------------------------------------
    def query_terms(self, query):
        """Resolve the question into index terms; report words the book never uses.

        A term reached through fuzzy expansion is 'soft': it helps ranking but is
        never required evidence, so it cannot sink the coverage score.
        """
        terms, soft, unresolved, notes = [], [], [], []
        translated = arabic.mapped_words(query)
        for w in arabic.query_words(query):
            if len(w) < 2:
                continue
            stem = arabic.stem(w)
            if stem in self.postings:
                hits = [stem]
            elif arabic.fold_lam_alef(stem) in self.postings:
                hits = [arabic.fold_lam_alef(stem)]
            else:
                hits = [c for c in arabic.term_candidates(w)[1:] if c in self.postings][:1]
            if hits:
                for h in hits:
                    if h in translated:
                        if h not in soft:
                            soft.append(h)
                    elif h not in terms:
                        terms.append(h)
                continue
            exp, wts = self.expand([stem], min_jac=0.65, top=2) if len(stem) >= 4 else ([], {})
            if exp:
                notes.append({"word": w, "matched": exp})
                for e in exp:
                    if e not in terms and e not in soft:
                        soft.append(e)
            elif arabic.looks_inflected(w):
                soft.append(stem)          # a dialect verb, not a missing concept
            else:
                unresolved.append(w)
        return {"terms": terms, "soft": soft, "unresolved": unresolved, "notes": notes}

    def search(self, query, k=8, use_dense=True, qterms=None, prefer_table=False):
        qterms = qterms if qterms is not None else arabic.query_terms(query)
        lex = self.bm25(qterms)
        extra, w = self.expand(qterms)
        if extra:
            lex = lex + self.bm25(extra, w)
        scores = {"lexical": lex}
        if use_dense and self.dense_enabled:
            scores["dense"] = self.dense(query)
        fused = np.zeros(self.N)
        ranks = {}
        for name, sc in scores.items():
            order = np.argsort(-sc)
            ranks[name] = {}
            for r, d in enumerate(order[:60]):
                fused[d] += 1.0 / (60 + r)
                ranks[name][int(d)] = r
        if prefer_table:
            # Code lookup only, and only rows that are actually evidence: a row
            # that carries the code the student asked about and a label we can
            # quote. Numeric soup from an unparsed table gets nothing.
            codes = [c for c in re.findall(r"\d{2,4}", query) if not 1900 <= int(c) <= 2100]
            for i, seg in enumerate(self.segments):
                if seg.get("kind") not in ("table_row", "table"):
                    continue
                text = seg.get("text", "")
                if not re.search(r"[\u0621-\u064a]", text):
                    continue
                if codes and not any(c in text for c in codes):
                    continue
                fused[i] += 0.02
        top = np.argsort(-fused)[:k]
        out = []
        for d in top:
            out.append(
                {
                    "seg": self.segments[int(d)],
                    "fused": float(fused[int(d)]),
                    "lexical": float(lex[int(d)]),
                    "dense": float(scores.get("dense", np.zeros(self.N))[int(d)]),
                    "rank": {n: ranks[n].get(int(d)) for n in ranks},
                }
            )
        return out, {"qterms": qterms, "expanded": extra}

    # --- persistence -----------------------------------------------------
    def save(self, path):
        state = {
            "segments": self.segments,
            "postings": dict(self.postings),
            "doc_len": self.doc_len,
            "dense_enabled": self.dense_enabled,
        }
        with open(path + ".pkl", "wb") as fh:
            pickle.dump(state, fh)
        if self.dense_enabled:
            np.save(path + "_dense.npy", self.matrix)

    @classmethod
    def load(cls, path, dense=True):
        with open(path + ".pkl", "rb") as fh:
            state = pickle.load(fh)
        obj = cls.__new__(cls)
        obj.segments = state["segments"]
        obj.dense_enabled = dense
        obj._build_lexical()
        if dense:
            from sentence_transformers import SentenceTransformer

            obj.model = SentenceTransformer(DENSE_MODEL)
            obj.matrix = np.load(path + "_dense.npy")
        return obj


def build_from_jsonl(path, out_prefix, dense=True):
    segs = [json.loads(l) for l in open(path, encoding="utf-8")]
    idx = Index(segs, dense=dense)
    idx.save(out_prefix)
    return idx


if __name__ == "__main__":
    src = sys.argv[1]
    prefix = sys.argv[2]
    dense = "--no-dense" not in sys.argv
    idx = build_from_jsonl(src, prefix, dense)
    print(f"indexed {len(idx.segments)} segments, vocab={len(idx.postings)}, dense={idx.dense_enabled}")
