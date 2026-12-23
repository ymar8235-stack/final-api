"""Loading the engine, and materialising a document for it.

The engine reads `<data_dir>/<doc_id>.segments.jsonl`, one segment per line, with
`page` (1-based inside the file), `page_label`, `heading` and `text`.

doc_id is the blob id, not the document id, on purpose: the JSONL is derived
from shared, deduplicated content, so one file serves every student who uploaded
the same book. The per-student title is passed in as doc_names.

The file is written from the student's own session, so RLS decides whether the
segments exist to be written at all. No privileged read is needed here.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings

settings = get_settings()

_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}

_SEGMENTS_SQL = text(
    """
    SELECT s.id, s.page_number, s.page_label, s.text, s.kind, s.order_index, s.block_id,
           COALESCE(node.title, parent.title, '') AS heading
    FROM segments s
    LEFT JOIN content_nodes node ON node.id = s.node_id
    LEFT JOIN content_nodes parent ON parent.id = node.parent_id
    WHERE s.blob_id = :blob_id
    ORDER BY s.page_number, s.order_index
    """
)


def segments_path(blob_id: uuid.UUID) -> Path:
    return Path(settings.engine_data_dir) / f"{blob_id}.segments.jsonl"


def invalidate(blob_id: uuid.UUID) -> None:
    """Called after a re-ingest so a stale index cannot outlive its segments."""
    with _lock:
        _cache.pop(str(blob_id), None)
    path = segments_path(blob_id)
    if path.exists():
        path.unlink()


def ensure_segments_file(db: Session, blob_id: uuid.UUID) -> Path:
    """Write the engine's input from stored segments, once per blob."""
    path = segments_path(blob_id)
    if path.exists():
        return path

    rows = db.execute(_SEGMENTS_SQL, {"blob_id": blob_id}).all()
    if not rows:
        raise LookupError(f"no segments stored for blob {blob_id}")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.part")
    with tmp.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(
                json.dumps(
                    {
                        "id": str(r.id),
                        "page": int(r.page_number),
                        # Passed through untouched. The engine formats the
                        # citation itself and will not guess a printed number.
                        "page_label": r.page_label,
                        "heading": r.heading or "",
                        "text": r.text,
                        "kind": r.kind,
                        # The engine groups lines into paragraph-sized units and
                        # keeps table rows atomic, and both depend on these two.
                        "reading_order": int(r.order_index),
                        "n_words": len((r.text or "").split()),
                        # Null stays null. The engine groups by paragraph on this
                        # and a null that became "" would put everything in one
                        # paragraph.
                        "block_id": r.block_id,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    tmp.replace(path)
    return path


def get_engine(blob_id: uuid.UUID, doc_title: str):
    """A loaded engine for one blob, cached by file mtime.

    Single-process cache. When the API runs more than one worker this becomes a
    shared cache or a sidecar; the call sites do not change.
    """
    from final_engine import Engine

    path = segments_path(blob_id)
    if not path.exists():
        raise LookupError(f"engine input missing for blob {blob_id}")
    stamp = path.stat().st_mtime
    key = str(blob_id)

    with _lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        engine = Engine.open(
            settings.engine_data_dir,
            [key],
            dense=settings.engine_dense,
            doc_names={key: doc_title},
        )
        if len(_cache) >= settings.engine_cache_size:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (stamp, engine)
        return engine
