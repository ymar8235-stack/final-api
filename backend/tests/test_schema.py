"""Schema invariants and migration/model drift.

These are the checks that stop the foundation rotting: a model that no longer
matches the migration, and a citation that can exist without a page.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text


def test_models_and_migrations_agree(db):
    """Every model table exists in the migrated database, with the same columns."""
    from app.core.db import Base

    inspector = inspect(db.get_bind())
    db_tables = set(inspector.get_table_names()) - {"alembic_version"}
    model_tables = set(Base.metadata.tables)

    missing = model_tables - db_tables
    assert not missing, f"models with no migration: {sorted(missing)}"

    for table_name in sorted(model_tables):
        db_cols = {c["name"] for c in inspector.get_columns(table_name)}
        model_cols = set(Base.metadata.tables[table_name].columns.keys())
        assert model_cols == db_cols, (
            f"{table_name} drift: only in model {sorted(model_cols - db_cols)}, "
            f"only in db {sorted(db_cols - model_cols)}"
        )


def test_no_citation_without_a_page(db):
    """The core promise, enforced by the schema rather than by convention."""
    for table in ("segments", "chunks", "artifact_citations"):
        cols = {c["name"]: c for c in inspect(db.get_bind()).get_columns(table)}
        assert cols["page_number"]["nullable"] is False, f"{table}.page_number must be NOT NULL"


def test_blob_storage_is_deduplicated(db):
    cols = {c["name"]: c for c in inspect(db.get_bind()).get_columns("document_blobs")}
    assert cols["sha256"]["nullable"] is False
    uniques = [i for i in inspect(db.get_bind()).get_unique_constraints("document_blobs")]
    assert any(i["column_names"] == ["sha256"] for i in uniques)


def test_pgvector_is_installed_and_embeddings_are_typed(db):
    version = db.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'")).scalar()
    assert version is not None, "pgvector extension is not installed"
    row = db.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'chunk_embeddings'::regclass AND attname = 'embedding'"
        )
    ).scalar()
    assert row == "vector(768)"


def test_hnsw_index_exists(db):
    row = db.execute(
        text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'chunk_embeddings' "
            "AND indexdef ILIKE '%hnsw%'"
        )
    ).scalar()
    assert row is not None, "no HNSW index on chunk_embeddings"


def test_every_feature_table_is_present(db):
    tables = set(inspect(db.get_bind()).get_table_names())
    expected = {
        "users",
        "refresh_tokens",
        "countries",
        "universities",
        "faculties",
        "departments",
        "programmes",
        "curricula",
        "curriculum_terms",
        "courses",
        "curriculum_courses",
        "student_profiles",
        "subjects",
        "class_sessions",
        "assessments",
        "document_blobs",
        "documents",
        "content_nodes",
        "document_pages",
        "segments",
        "chunks",
        "content_jobs",
        "chunk_embeddings",
        "study_artifacts",
        "artifact_citations",
    }
    assert expected <= tables, f"missing: {sorted(expected - tables)}"


def test_segment_insert_requires_a_page_number(db):
    """A segment without a page is rejected by the database, not just the API."""
    from sqlalchemy.exc import IntegrityError

    blob = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('a', 64), 1024, 'application/pdf', 'k') RETURNING id"
        )
    ).scalar()
    page = db.execute(
        text("INSERT INTO document_pages (blob_id, page_number, raw_text) VALUES (:b, 1, 'نص') RETURNING id"),
        {"b": blob},
    ).scalar()
    db.commit()

    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO segments (blob_id, page_id, order_index, text, text_normalized) "
                "VALUES (:b, :p, 0, 'نص', 'نص')"
            ),
            {"b": blob, "p": page},
        )
        db.commit()
    db.rollback()


def test_segment_normalisation_trigger_fires(db):
    blob = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('b', 64), 1024, 'application/pdf', 'k') RETURNING id"
        )
    ).scalar()
    page = db.execute(
        text("INSERT INTO document_pages (blob_id, page_number) VALUES (:b, 7) RETURNING id"),
        {"b": blob},
    ).scalar()
    db.execute(
        text(
            "INSERT INTO segments (blob_id, page_id, page_number, order_index, text, text_normalized) "
            "VALUES (:b, :p, 7, 0, :t, '')"
        ),
        {"b": blob, "p": page, "t": "الإِسْتِفْسَار"},
    )
    db.commit()
    row = db.execute(text("SELECT page_number, text_normalized, tsv FROM segments")).one()
    assert row[0] == 7
    assert row[1] == "الاستفسار"
    # The generated tsvector is populated from the normalised column.
    assert row[2] is not None
    assert "الاستفسار" in str(row[2])


def test_arabic_search_matches_despite_diacritics(db):
    """Full text search finds the word whether or not it was typed with harakat."""
    blob = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('c', 64), 1024, 'application/pdf', 'k') RETURNING id"
        )
    ).scalar()
    page = db.execute(
        text("INSERT INTO document_pages (blob_id, page_number) VALUES (:b, 3) RETURNING id"),
        {"b": blob},
    ).scalar()
    db.execute(
        text(
            "INSERT INTO segments (blob_id, page_id, page_number, order_index, text, text_normalized) "
            "VALUES (:b, :p, 3, 0, :t, '')"
        ),
        {"b": blob, "p": page, "t": "تُعَدُّ بنية البيانات أساس الخوارزميات"},
    )
    db.commit()
    hit = db.execute(
        text(
            "SELECT page_number FROM segments, websearch_to_tsquery('simple', final_ar_normalize(:q)) q "
            "WHERE tsv @@ q"
        ),
        {"q": "بنية البيانات"},
    ).all()
    assert hit == [(3,)]
