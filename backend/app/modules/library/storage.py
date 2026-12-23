"""Content-addressed file storage.

Files are stored under their sha256, so the same textbook uploaded by a thousand
students exists once on disk. The key is derived from the content, never from
the filename, which also means a renamed file still deduplicates.

Three backends. `local` writes to the filesystem, which is right on a laptop and
wrong on a free host: the container disk is wiped on every deploy and every wake
from idle, so an uploaded book disappears while its database row survives.
`postgres` keeps the bytes in the `blob_bytes` table, which is the only store
that survives a restart on a free host, and `supabase` keeps them in object
storage. Both remote backends download to a local cache when something needs to
read them. Callers use `save_bytes` to write and `materialize` to get a local
path they can read; nothing else changes.
"""

from __future__ import annotations

import hashlib
import urllib.error
import urllib.parse
import urllib.request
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
    if settings.storage_backend == "postgres":
        _pg_put(key, data)
        return key
    if settings.storage_backend == "supabase":
        _supabase_put(key, data)
        return key
    path = path_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        # Write to a temp name and rename, so a crash mid-write cannot leave a
        # half file under a hash that claims to be complete.
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return key


class StorageUnavailable(RuntimeError):
    """The bytes are not where they should be, and that is not the caller's fault."""


def _supabase_endpoint(key: str) -> str:
    base = settings.supabase_url.rstrip("/")
    if not base or not settings.supabase_service_key:
        raise StorageUnavailable(
            "storage_backend is supabase but FINAL_SUPABASE_URL or FINAL_SUPABASE_SERVICE_KEY is empty"
        )
    bucket = urllib.parse.quote(settings.supabase_bucket, safe="")
    return f"{base}/storage/v1/object/{bucket}/{urllib.parse.quote(key, safe='/')}"


def _supabase_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {settings.supabase_service_key}",
        "apikey": settings.supabase_service_key,
    }


def _supabase_put(key: str, data: bytes) -> None:
    """Upload. Idempotent: the key is the content hash, so an overwrite is a no-op
    in effect, and `x-upsert` makes the second upload of the same book succeed
    instead of failing with a conflict."""
    request = urllib.request.Request(
        _supabase_endpoint(key),
        data=data,
        method="POST",
        headers={
            **_supabase_headers(),
            "x-upsert": "true",
            "content-type": "application/octet-stream",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            if response.status not in (200, 201):
                raise StorageUnavailable(f"storage upload returned {response.status}")
    except urllib.error.HTTPError as exc:
        raise StorageUnavailable(f"storage upload failed: {exc.code} {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise StorageUnavailable(f"storage upload failed: {exc.reason}") from exc


def _supabase_get(key: str) -> bytes:
    request = urllib.request.Request(_supabase_endpoint(key), method="GET", headers=_supabase_headers())
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise StorageUnavailable(f"stored file is missing: {exc.code} {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise StorageUnavailable(f"storage download failed: {exc.reason}") from exc


def materialize(storage_key: str) -> Path:
    """A local path for these bytes, downloading once if they live remotely.

    The worker needs a real file because the ingest package takes paths. The
    cache is keyed by the content hash, so a re-download can never return
    different bytes than the ones that were hashed.
    """
    if settings.storage_backend == "local":
        path = path_for(storage_key)
        if not path.exists():
            raise StorageUnavailable(f"stored file is missing: {storage_key}")
        return path

    cache = path_for("cache/" + storage_key)
    if cache.exists():
        return cache
    data = _pg_get(storage_key) if settings.storage_backend == "postgres" else _supabase_get(storage_key)
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(cache.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(cache)
    return cache


def path_for(storage_key: str) -> Path:
    root = Path(settings.storage_local_root)
    return root / storage_key


def exists(storage_key: str) -> bool:
    if settings.storage_backend == "postgres":
        return _pg_exists(storage_key)
    if settings.storage_backend == "supabase":
        try:
            _supabase_get(storage_key)
            return True
        except StorageUnavailable:
            return False
    return path_for(storage_key).exists()


def _sha_from_key(storage_key: str) -> str:
    """`ab/cd/<sha256>.pdf` -> `<sha256>`. The suffix is cosmetic and may be empty."""
    return storage_key.rsplit("/", 1)[-1].split(".", 1)[0]


def _pg_put(key: str, data: bytes) -> None:
    """Insert once. The key is the content hash, so a duplicate upload is a no-op."""
    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        session.execute(
            sql_text(
                "INSERT INTO blob_bytes (sha256, data, byte_size) VALUES (:sha, :data, :size) "
                "ON CONFLICT (sha256) DO NOTHING"
            ),
            {"sha": _sha_from_key(key), "data": data, "size": len(data)},
        )
        session.commit()
    finally:
        session.close()


def _pg_get(key: str) -> bytes:
    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        row = session.execute(
            sql_text("SELECT data FROM blob_bytes WHERE sha256 = :sha"),
            {"sha": _sha_from_key(key)},
        ).first()
    finally:
        session.close()
    if row is None:
        raise StorageUnavailable(f"stored file is missing: {key}")
    return bytes(row[0])


def _pg_exists(key: str) -> bool:
    from sqlalchemy import text as sql_text

    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        row = session.execute(
            sql_text("SELECT 1 FROM blob_bytes WHERE sha256 = :sha"), {"sha": _sha_from_key(key)}
        ).first()
    finally:
        session.close()
    return row is not None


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
