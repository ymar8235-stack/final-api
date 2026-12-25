"""booklet_chapters: one chapter per book, written once and served to everyone

The product is a booklet made once per book and stored. `booklet_jobs` cannot be
that store: it is keyed by document and carries a student, because a booklet
built on request belongs to whoever asked. A stored chapter belongs to the book.

So this table's identity is `(blob_id, chapter_n, quality_tier, prompt_version)`
and there is nothing else in it about a person. That is what makes a second
student of the same book cost zero model calls, and it is why the student's own
words cannot appear in a prose prompt: `prose_brief_text` keeps them out of the
writer, and this key keeps them out of the row.

`prompt_version` is part of the key on purpose. It is a digest of the prompt
bodies, so editing a prompt changes the key and a chapter written by the old
prompts becomes unreachable instead of merely out of date - the failure mode
where a student is served a booklet the current prompts would not have written.

`quality_tier` is a closed set of four, because it is part of the key: free text
would be a cache that never hits. `standard` is the one a fill writes; the other
three are written the first time somebody asks for one.

The row holds the chapter, not a PDF. A PDF carries a name on the cover and a
footer on every page, so a stored PDF would be one student's booklet served to
another; rendering happens at assembly, from this row, in seconds.

Revision ID: 0013
Revises: 0012
"""

from __future__ import annotations

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE booklet_chapters (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            blob_id uuid NOT NULL REFERENCES document_blobs(id) ON DELETE CASCADE,
            chapter_n integer NOT NULL CHECK (chapter_n >= 1),
            quality_tier text NOT NULL
                CHECK (quality_tier IN ('standard','brief','deep','exam')),
            prompt_version text NOT NULL CHECK (length(prompt_version) > 0),
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','done','failed')),
            stage text NOT NULL DEFAULT 'queued',
            -- the chapter itself: the writer's object, with no reader in it
            chapter jsonb,
            -- the verdict it was admitted on, reasons included, so a stored
            -- chapter can be re-read years later and still say why it was kept
            admission jsonb,
            -- the renderer's bounds verdict for this chapter
            render jsonb,
            error text,
            code text CHECK (code IS NULL OR code IN ('no_text','blocked','quota','model','render')),
            -- what it cost, per chapter: the number the queue is planned on
            llm_calls integer NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
            neurons integer NOT NULL DEFAULT 0 CHECK (neurons >= 0),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_booklet_chapters_key
                UNIQUE (blob_id, chapter_n, quality_tier, prompt_version)
        )
        """
    )
    # The fill reads "what does this book still need" and the assembly reads
    # "give me these chapters", both by blob.
    op.execute("CREATE INDEX ix_booklet_chapters_blob ON booklet_chapters (blob_id)")
    op.execute(
        "CREATE INDEX ix_booklet_chapters_ready ON booklet_chapters "
        "(blob_id, quality_tier) WHERE status = 'done'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_booklet_chapters_ready")
    op.execute("DROP INDEX IF EXISTS ix_booklet_chapters_blob")
    op.execute("DROP TABLE IF EXISTS booklet_chapters")
