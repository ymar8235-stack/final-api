"""Content-addressed file storage.

Files are stored under their sha256, so the same textbook uploaded by a thousand
students exists once on disk. The key is derived from the content, never from
the filename, which also means a renamed file still deduplicates.

Local disk tonight. The interface is what matters: swapping in Supabase Storage
or R2 means replacing `save` and `path_for`, not touching callers.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.core.config import get_settings

settings = get_settings()


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def storage_key_for(sha256: str, suffix: str = "") -> str:
    """Two-level fan-out so one directory never holds a million files."""
    return f"{sha256[:2]}/{sha256[2:4]}/{sha256}{suffix}"


def save_bytes(data: bytes, sha256: str, suffix: str = "") -> str:
    """Write once, idempotently. Returns the storage key."""
    key = storage_key_for(sha256, suffix)
    path = path_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        # Write to a temp name and rename, so a crash mid-write cannot leave a
        # half file under a hash that claims to be complete.
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return key


def path_for(storage_key: str) -> Path:
    root = Path(settings.storage_local_root)
    return root / storage_key


def exists(storage_key: str) -> bool:
    return path_for(storage_key).exists()


def suffix_for(mime_type: str, filename: str) -> str:
    """The ingest package sniffs format from bytes, so the suffix is cosmetic.

    It still matters for the operator who opens the folder, so keep it honest.
    """
    known = {
        "application/pdf": ".pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/heic": ".heic",
    }
    if mime_type in known:
        return known[mime_type]
    return Path(filename).suffix.lower()[:10]
