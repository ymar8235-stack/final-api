"""blob_bytes: the uploaded file itself, in the one store that survives a restart

A free host wipes the container disk on every deploy and every wake from idle.
Segments and citations live in Postgres, so answers survived a restart while the
PDF behind them did not - the library filled with books whose pages rendered
blank. The bytes now live next to the rows that describe them.

Keyed by sha256, the same content address the filesystem backend used, so the
two backends share one key format and a switch needs no data migration.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE blob_bytes (
            sha256 text PRIMARY KEY,
            data bytea NOT NULL,
            byte_size integer NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE blob_bytes")
