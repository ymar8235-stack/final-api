"""Storage: local disk for a laptop, Supabase for a host that wipes its disk.

The reason this exists: a free web host gives you an ephemeral filesystem, so the
database row for an uploaded book survives a restart while the PDF does not. The
student's book disappears. This test proves the remote backend writes and reads
through the same interface the local one does, without touching the network.
"""

from __future__ import annotations

import io

import pytest

from app.modules.library import storage


class _FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture()
def supabase(monkeypatch, tmp_path):
    """Point the storage module at a fake Supabase and a temp cache."""
    object_store: dict[str, bytes] = {}

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        key = url.split("/object/", 1)[1].split("/", 1)[1]
        if request.get_method() == "POST":
            object_store[key] = request.data
            return _FakeResponse(b"")
        if key not in object_store:
            import urllib.error

            raise urllib.error.HTTPError(url, 404, "not found", {}, None)
        return _FakeResponse(object_store[key])

    monkeypatch.setattr(storage.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(storage.settings, "storage_backend", "supabase")
    monkeypatch.setattr(storage.settings, "supabase_url", "https://fake.supabase.co")
    monkeypatch.setattr(storage.settings, "supabase_service_key", "service-key")
    monkeypatch.setattr(storage.settings, "supabase_bucket", "final")
    monkeypatch.setattr(storage.settings, "storage_local_root", str(tmp_path))
    return object_store


def test_supabase_round_trip(supabase, tmp_path):
    data = b"%PDF-1.4 a real book"
    sha = storage.sha256_of(data)
    key = storage.save_bytes(data, sha, ".pdf")

    assert supabase, "nothing was uploaded"
    assert storage.exists(key)
    assert not (tmp_path / key).exists(), "the local backend must not be used"

    path = storage.materialize(key)
    assert path.read_bytes() == data
    assert str(tmp_path) in str(path), "materialize should use the local cache"


def test_materialize_caches_and_does_not_refetch(supabase):
    data = b"%PDF-1.4 cached"
    key = storage.save_bytes(data, storage.sha256_of(data), ".pdf")
    first = storage.materialize(key)
    supabase.clear()  # any further download would now fail
    second = storage.materialize(key)
    assert first == second
    assert second.read_bytes() == data


def test_missing_object_is_a_clear_failure(supabase):
    with pytest.raises(storage.StorageUnavailable):
        storage.materialize("aa/bb/deadbeef.pdf")


def test_supabase_without_configuration_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(storage.settings, "storage_backend", "supabase")
    monkeypatch.setattr(storage.settings, "supabase_url", "")
    monkeypatch.setattr(storage.settings, "supabase_service_key", "")
    with pytest.raises(storage.StorageUnavailable) as exc:
        storage.save_bytes(b"x", storage.sha256_of(b"x"))
    assert "FINAL_SUPABASE_URL" in str(exc.value)


def test_local_backend_still_works(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.settings, "storage_backend", "local")
    monkeypatch.setattr(storage.settings, "storage_local_root", str(tmp_path))
    data = b"%PDF-1.4 local"
    key = storage.save_bytes(data, storage.sha256_of(data), ".pdf")
    assert storage.exists(key)
    assert storage.materialize(key).read_bytes() == data


# --- postgres backend: the bytes live in the one store that survives a restart


@pytest.fixture()
def postgres_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(storage.settings, "storage_backend", "postgres")
    monkeypatch.setattr(storage.settings, "storage_local_root", str(tmp_path / "files"))
    return tmp_path / "files"


def test_postgres_backend_round_trips_the_bytes(postgres_backend):
    data = b"%PDF-1.7 survive a restart"
    key = storage.save_bytes(data, storage.sha256_of(data), ".pdf")

    assert storage.exists(key)
    path = storage.materialize(key)
    assert path.read_bytes() == data
    # The cache is a file the ingest package can open, not the record itself.
    assert path.exists() and postgres_backend in path.parents


def test_postgres_backend_is_idempotent_on_the_same_content(postgres_backend):
    data = b"%PDF-1.7 uploaded twice"
    sha = storage.sha256_of(data)
    first = storage.save_bytes(data, sha, ".pdf")
    second = storage.save_bytes(data, sha, ".pdf")
    assert first == second
    assert storage.materialize(second).read_bytes() == data


def test_postgres_backend_reports_a_missing_file_instead_of_returning_nothing(postgres_backend):
    key = storage.storage_key_for("0" * 64, ".pdf")
    assert storage.exists(key) is False
    with pytest.raises(storage.StorageUnavailable):
        storage.materialize(key)
