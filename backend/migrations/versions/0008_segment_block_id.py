"""block_id: the extractor's own paragraph grouping

The engine assembles paragraph-sized evidence units, and until now it could only
guess paragraphs from geometry. 0.1.4 supplies `block_id`: segments the extractor
itself grouped share an id. Null means the extractor gave no block structure
(the PaddleOCR path), and null must stay null - a null turned into an empty
string would make every segment share one block, which is worse than no grouping
at all.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE segments ADD COLUMN block_id text")
    # Grouping is always per document, so the index carries the blob first.
    op.execute(
        "CREATE INDEX ix_segments_blob_block ON segments (blob_id, block_id) WHERE block_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_segments_blob_block")
    op.execute("ALTER TABLE segments DROP COLUMN IF EXISTS block_id")
