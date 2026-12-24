"""segments: a durable anchor for a citation

`segment.id` is not durable. An ingest deletes and re-inserts a blob's segments,
so the id a citation was built on stops existing the next time the book is read,
and `(blob_id, page_number, order_index)` only survives a repeat of the same
segmentation. What survives a re-ingest is the text itself, in its normalised
form.

So the anchor is a hash of the three things that identify a passage: which book,
which page, which words. A citation can then be re-pointed at the new row after a
re-ingest, and "did this change since it passed verification?" becomes a
comparison of two hashes instead of a re-read.

It is written by a trigger rather than by the application, for the same reason
`text_normalized` is: no code path can forget it and it cannot lag the text it
describes. It cannot be a generated column because `convert_to` is only stable,
not immutable, and Postgres refuses a stable function in a generation expression.

The trigger name starts with `zz` on purpose. Postgres fires BEFORE triggers in
name order, `trg_segments_normalize` sorts first, and the hash has to be taken
after the normalised text exists - otherwise every row hashes the empty string.

Revision ID: 0012
Revises: 0011
"""

from __future__ import annotations

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE segments ADD COLUMN content_hash text")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION final_segment_content_hash() RETURNS trigger AS $$
        BEGIN
            NEW.content_hash := encode(
                sha256(convert_to(
                    NEW.blob_id::text || ':' || NEW.page_number::text || ':' ||
                    coalesce(NEW.text_normalized, ''), 'UTF8')),
                'hex');
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER zz_segments_content_hash
        BEFORE INSERT OR UPDATE OF text_normalized, page_number, blob_id ON segments
        FOR EACH ROW EXECUTE FUNCTION final_segment_content_hash()
        """
    )
    # A backfill is not a data migration here: re-touching the column is enough to
    # fire the trigger and fill every existing row.
    op.execute("UPDATE segments SET text_normalized = text_normalized")
    op.execute("CREATE INDEX ix_segments_content_hash ON segments (blob_id, content_hash)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_segments_content_hash")
    op.execute("DROP TRIGGER IF EXISTS zz_segments_content_hash ON segments")
    op.execute("DROP FUNCTION IF EXISTS final_segment_content_hash()")
    op.execute("ALTER TABLE segments DROP COLUMN IF EXISTS content_hash")
