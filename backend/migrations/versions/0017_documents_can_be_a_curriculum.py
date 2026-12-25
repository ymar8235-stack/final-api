"""a curriculum document is a kind of document, not an `other`

The library has four tabs and three of them filter on `documents.kind`. Two of the
three had a value; the third - مناهج - had none, so a curriculum PDF had to be
stored as `other` and the tab could never show anything. One value, widened in
place, and the tab stops being a lie.

No backfill: nothing was stored as a curriculum before the value existed, so
guessing which `other` rows were curricula would invent data.
"""

from __future__ import annotations

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

OLD = "('textbook','lecture_notes','slides','past_exam','handout','other')"
NEW = "('textbook','lecture_notes','slides','past_exam','handout','curriculum','other')"


def upgrade() -> None:
    op.execute("ALTER TABLE documents DROP CONSTRAINT ck_documents_kind")
    op.execute(f"ALTER TABLE documents ADD CONSTRAINT ck_documents_kind CHECK (kind IN {NEW})")


def downgrade() -> None:
    op.execute("UPDATE documents SET kind = 'other' WHERE kind = 'curriculum'")
    op.execute("ALTER TABLE documents DROP CONSTRAINT ck_documents_kind")
    op.execute(f"ALTER TABLE documents ADD CONSTRAINT ck_documents_kind CHECK (kind IN {OLD})")
