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

from . import assemble, compose, quiz, summary  # noqa: F401  (re-exported capabilities)
from .assistant import Assistant
from .index import Index

__version__ = "0.2.2"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.json")
with open(SCHEMA_PATH, encoding="utf-8") as _fh:
    SCHEMA = json.load(_fh)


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
            empty = sum(1 for s in segments if not (s.get("text") or "").strip())
            segments = [s for s in segments if (s.get("text") or "").strip()]
            mirrored_segments = 0
            mode = "off"
            if assemble_segments:
                segments, mirrored_segments = assemble.drop_reversed(segments)
                mode = "block_id" if assemble.has_blocks(segments) else "geometry"
                segments = assemble.build(segments, target_words=target_words)
            idx = Index(segments, dense=dense, dense_matrix=os.path.join(data_dir, f"{doc_id}_dense.npy"))
            name = (doc_names or {}).get(doc_id, doc_id)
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
