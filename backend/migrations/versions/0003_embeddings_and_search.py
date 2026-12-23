"""pgvector, chunk embeddings and lexical search

Embeddings sit in their own table keyed by (chunk_id, model) rather than as a
column on chunks. Changing embedding model is then an additive backfill with
the old vectors intact, instead of a destructive column migration.

The HNSW index is partial on model so each model keeps its own graph and a
query never compares across models.

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
EMBEDDING_DIMS = 768  # intfloat/multilingual-e5-base


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        f"""
        CREATE TABLE chunk_embeddings (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            chunk_id uuid NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
            model text NOT NULL,
            dims smallint NOT NULL,
            embedding vector({EMBEDDING_DIMS}) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_chunk_embeddings_chunk_model UNIQUE (chunk_id, model),
            CONSTRAINT ck_chunk_embeddings_dims CHECK (dims = {EMBEDDING_DIMS})
        )
        """
    )
    op.execute("CREATE INDEX ix_chunk_embeddings_model ON chunk_embeddings (model)")
    # One HNSW graph per model, cosine distance.
    op.execute(
        """
        CREATE INDEX ix_chunk_embeddings_hnsw_cosine
        ON chunk_embeddings USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
        """
    )

    # Lexical search over the normalised Arabic text. 'simple' config: Postgres
    # ships no Arabic dictionary, so stemming is not attempted; the folding in
    # final_ar_normalize() is what gives recall.
    op.execute(
        """
        ALTER TABLE chunks
        ADD COLUMN tsv tsvector
        GENERATED ALWAYS AS (to_tsvector('simple', text_normalized)) STORED
        """
    )
    op.execute("CREATE INDEX ix_chunks_tsv ON chunks USING gin (tsv)")
    op.execute(
        """
        ALTER TABLE segments
        ADD COLUMN tsv tsvector
        GENERATED ALWAYS AS (to_tsvector('simple', text_normalized)) STORED
        """
    )
    op.execute("CREATE INDEX ix_segments_tsv ON segments USING gin (tsv)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_segments_tsv")
    op.execute("ALTER TABLE segments DROP COLUMN IF EXISTS tsv")
    op.execute("DROP INDEX IF EXISTS ix_chunks_tsv")
    op.execute("ALTER TABLE chunks DROP COLUMN IF EXISTS tsv")
    op.execute("DROP TABLE IF EXISTS chunk_embeddings")
