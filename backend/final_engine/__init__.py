"""Final — Arabic study assistant engines.

Public surface:

    from final_engine import Engine, answer, SCHEMA

    engine = Engine.open("/srv/final/data")          # once, at startup
    result = answer("إيه تعريف الرصيد؟", "accounting1", session_state, engine=engine)
    session_state = result["session_state"]          # store it; pass it to the next turn

Every academic sentence in `result["text"]` carries a page and a verbatim quote,
and a refusal is distinguishable in code (`result["status"] == "refused"`), not
by reading Arabic.
"""
import json
import os

from . import assemble, compose, quality, quiz, summary  # noqa: F401  (re-exported capabilities)
from .assistant import Assistant
from .index import Index

__version__ = "0.3.10"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.json")
with open(SCHEMA_PATH, encoding="utf-8") as _fh:
    SCHEMA = json.load(_fh)


def _load_page_meta(data_dir, doc_id):
    """The extractor's page list, when the caller has it on disk.

    Segments cannot say how a page was read, and a page that produced nothing
    produces no segments to ask. Both live in the ingest contract:
    `{doc_id}.pages.json` if the lane writes one, otherwise any
    `ingest_contract*.json` in the data dir whose document id matches.
    """
    meta = {}
    candidates = [os.path.join(data_dir, f"{doc_id}.pages.json")]
    try:
        candidates += [os.path.join(data_dir, n) for n in sorted(os.listdir(data_dir))
                       if n.startswith("ingest_contract") and n.endswith(".json")]
    except OSError:
        pass
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        did = (doc.get("document") or {}).get("id")
        if "document" in doc and did not in (None, doc_id) and not doc_id.startswith(str(did)):
            continue
        for pg in doc.get("pages") or []:
            try:
                meta[int(pg["page"])] = {"method": pg.get("method"), "gaps": pg.get("gaps") or []}
            except (KeyError, TypeError, ValueError):
                continue
        if meta:
            return meta
    return meta


class Engine:
    """One loaded document set. Holds no global state; safe to keep per process."""

    def __init__(self, docs, stats=None):
        self.docs = docs                      # doc_id -> (Index, Assistant)
        self._stats = stats or {}             # doc_id -> load-time counters

    @classmethod
    def open(cls, data_dir, doc_ids, dense=False, doc_names=None, assemble_segments=True,
             target_words=80):
        """Load documents.

        `assemble_segments` groups the caller's segments into paragraph-sized
        evidence units (see assemble.py). It uses the extractor's `block_id` where
        the document reports one, and falls back to geometry where it does not.
        Keep it on: the ingest lane emits lines, and a line is too small to carry
        a question.
        """
        docs, stats = {}, {}
        for doc_id in doc_ids:
            seg_path = os.path.join(data_dir, f"{doc_id}.segments.jsonl")
            with open(seg_path, encoding="utf-8") as fh:
                segments = [json.loads(line) for line in fh if line.strip()]
            segments_in = len(segments)
            # Normalise the extractor's field names across ingest versions.
            # 0.1.4 sends `heading`; 0.1.5 sends `chapter` and `section` instead.
            for _s in segments:
                if not _s.get("heading"):
                    _s["heading"] = _s.get("section") or _s.get("chapter") or ""
                _s.setdefault("flags", [])
                _s.setdefault("kind", "paragraph")
                _s.setdefault("page_label", None)
                if _s.get("n_words") is None:
                    _s["n_words"] = len((_s.get("text") or "").split())
            empty = sum(1 for s in segments if not (s.get("text") or "").strip())
            segments = [s for s in segments if (s.get("text") or "").strip()]
            # Reading quality is measured on everything the extractor sent,
            # figures included: a figure is a region that was not read, and the
            # page it sits on must not look clean because of it.
            page_meta = _load_page_meta(data_dir, doc_id)
            pages_q = quality.page_quality(segments, page_meta)
            def _non_evidence(s):
                return (s.get("kind") in quality.NON_EVIDENCE_KINDS
                        or bool(set(s.get("flags") or []) & quality.NON_EVIDENCE_FLAGS))
            non_evidence = [s for s in segments if _non_evidence(s)]
            segments = [s for s in segments if not _non_evidence(s)]
            mirrored_segments = 0
            mode = "off"
            if assemble_segments:
                segments, mirrored_segments = assemble.drop_reversed(segments)
                mode = "block_id" if assemble.has_blocks(segments) else "geometry"
                segments = assemble.build(segments, target_words=target_words)
            idx = Index(segments, dense=dense, dense_matrix=os.path.join(data_dir, f"{doc_id}_dense.npy"))
            idx.page_quality = pages_q
            idx.doc_quality = quality.document_quality(pages_q)
            name = (doc_names or {}).get(doc_id)
            if not name:
                name = doc_id if any("\u0600" <= ch <= "\u06ff" for ch in doc_id) else "الكتاب"
            docs[doc_id] = (idx, Assistant(idx, name))
            mirrored_units = sum(1 for u in idx.segments if compose.looks_reversed(u["text"], idx))
            stats[doc_id] = {
                "document_id": doc_id,
                "segments_in": segments_in,
                "units": len(idx.segments),
                "assembly": mode,
                "excluded_mirrored_segments": mirrored_segments,
                "excluded_mirrored_units": mirrored_units,
                "dropped_empty_segments": empty,
                "excluded_non_evidence_segments": len(non_evidence),
                "excluded_figure_segments": sum(1 for s in non_evidence
                                                if s.get("kind") in ("figure", "figure_caption")),
                "excluded_container_segments": sum(1 for s in non_evidence
                                                   if s.get("kind") in ("table", "table_container")
                                                   or "table_container" in (s.get("flags") or [])),
                "pages_unreadable": idx.doc_quality["pages_unreadable"],
                "pages_empty": idx.doc_quality["pages_empty"],
                "mean_confidence": idx.doc_quality["mean_confidence"],
                "pages_below_threshold": idx.doc_quality["pages_below_threshold"],
            }
        return cls(docs, stats)

    def doc_stats(self, doc_id):
        """Per-document counters, including everything the engine dropped silently.

        `excluded_mirrored_segments` were dropped before assembly (visual-order
        Arabic); `excluded_mirrored_units` survived assembly but are never quoted
        as evidence. Both are exclusions a student-facing quality banner should
        know about.
        """
        if doc_id not in self._stats:
            raise KeyError(f"document {doc_id!r} is not loaded")
        return dict(self._stats[doc_id])

    def answer(self, question, doc_id, session_state=None):
        if doc_id not in self.docs:
            raise KeyError(f"document {doc_id!r} is not loaded")
        _, assistant = self.docs[doc_id]
        return assistant.answer_question(question, session_state)


def answer(question, doc_id, session_state=None, *, engine):
    """The single entry point. Text in, answer object out (see schema.json)."""
    return engine.answer(question, doc_id, session_state)
