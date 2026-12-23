"""Test harness.

Runs against a REAL Postgres database and applies the REAL migrations, because
the things most likely to break here are Postgres-specific: partial indexes,
generated columns, check constraints, triggers and pgvector. A SQLite stand-in
would pass while the production schema failed.
"""

from __future__ import annotations

import os

TEST_DATABASE_URL = os.environ.get(
    "FINAL_TEST_DATABASE_URL",
    "postgresql+psycopg://postgres@/final_test?host=/tmp/pgdata_final",
)
os.environ["FINAL_DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("FINAL_ENV", "test")

# Uploads write real bytes; keep them out of the development folder.
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

os.environ.setdefault("FINAL_STORAGE_LOCAL_ROOT", tempfile.mkdtemp(prefix="final-files-test-"))
# Arabic OCR data, so the Tesseract fallback path is genuinely exercised.
os.environ.setdefault("FINAL_TESSDATA_DIR", str(Path(__file__).resolve().parent.parent / "tessdata"))
os.environ.setdefault("FINAL_INGEST_ENGINE", "auto")

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.db import _session_factory, get_engine  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from scripts.seed_catalog import seed  # noqa: E402

ALL_TABLES = (
    "artifact_citations, study_artifacts, chunk_embeddings, chunks, segments, "
    "document_pages, content_nodes, documents, document_blobs, content_jobs, "
    "assessments, class_sessions, subjects, student_profiles, curriculum_courses, "
    "courses, curriculum_terms, curricula, programmes, departments, faculties, "
    "universities, countries, refresh_tokens, users"
)


def _alembic_config() -> Config:
    cfg = Config("alembic.ini")
    cfg.set_main_option("script_location", "migrations")
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    return cfg


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    """Bring the test database to head with the real migrations."""
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    command.upgrade(_alembic_config(), "head")
    yield


@pytest.fixture()
def db():
    session = _session_factory()()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db):
    """A clean database per test, with the catalogue seeded."""
    db.execute(text(f"TRUNCATE {ALL_TABLES} RESTART IDENTITY CASCADE"))
    db.commit()
    seed(db)
    with TestClient(fastapi_app) as c:
        yield c


def signup(client, email="ahmed@example.com", password="correct-horse-battery"):
    return client.post(
        "/v1/auth/signup",
        json={"email": email, "password": password, "display_name": "أحمد عمار", "locale": "ar"},
    )


@pytest.fixture()
def auth_headers(client):
    res = signup(client)
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
