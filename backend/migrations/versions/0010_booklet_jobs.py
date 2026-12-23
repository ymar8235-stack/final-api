"""booklet_jobs: one generated مذكرة per document, built out of band

A booklet is 5-9 seconds of work for a 1000-page book on one CPU, and it holds
the whole document in memory while it renders. That cannot run inside the
request the button fires, so it goes through the same shape ingest uses: a row
the API writes, a worker that claims it, and a status the client polls.

Keyed by document, not by blob, because the cover carries the student's name: two
students who uploaded the same file get two booklets, not one shared one. That
also makes the unique constraint the idempotency rule - asking twice returns the
row that exists instead of making a second copy - and gives a failed job
somewhere to be retried in place.

Numbers are assigned in the repository that deploys, in the order things land
there: this one lands next, so it is 0010 and follows 0009 (`blob_bytes`, which
holds the PDF itself). A migration that lands later takes 0011, wherever it was
written.

The PDF itself is not stored here. It goes into `blob_bytes` under its own
sha256, the same content-addressed store page images and uploads use, so it
survives a restart on a free host; this table keeps the pointer.

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE booklet_jobs (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            -- NULL is the whole book; 3 is chapter three on its own.
            chapter_n integer CHECK (chapter_n IS NULL OR chapter_n >= 1),
            student_profile_id uuid NOT NULL REFERENCES student_profiles(id) ON DELETE CASCADE,
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','done','failed')),
            stage text NOT NULL DEFAULT 'queued',
            progress_pct smallint NOT NULL DEFAULT 0
                CHECK (progress_pct >= 0 AND progress_pct <= 100),
            attempts smallint NOT NULL DEFAULT 0,
            max_attempts smallint NOT NULL DEFAULT 2,
            error text,
            result jsonb,
            params jsonb,
            pdf_sha256 text,
            pdf_storage_key text,
            pdf_byte_size bigint,
            pages integer,
            claimed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_booklet_jobs_claimable ON booklet_jobs (created_at) "
        "WHERE status = 'queued'"
    )
    # Two partial unique indexes instead of one composite: Postgres treats NULLs
    # as distinct, so UNIQUE (document_id, chapter_n) would let the same document
    # have two whole-book rows. This makes both idempotency rules exact.
    op.execute(
        "CREATE UNIQUE INDEX uq_booklet_jobs_document_chapter "
        "ON booklet_jobs (document_id, chapter_n) WHERE chapter_n IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_booklet_jobs_document_whole "
        "ON booklet_jobs (document_id) WHERE chapter_n IS NULL"
    )

    # A student reads their own job and creates one; nothing else. In
    # particular no UPDATE: a client that could write this row could claim its
    # booklet was finished.
    op.execute("ALTER TABLE booklet_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT, INSERT ON booklet_jobs TO authenticated")
    owner = (
        "EXISTS (SELECT 1 FROM student_profiles p "
        "WHERE p.id = booklet_jobs.student_profile_id AND p.user_id = app_current_user_id())"
    )
    op.execute(
        f"CREATE POLICY booklet_jobs_own_select ON booklet_jobs FOR SELECT TO authenticated USING ({owner})"
    )
    op.execute(
        f"CREATE POLICY booklet_jobs_own_insert ON booklet_jobs FOR INSERT TO authenticated WITH CHECK ({owner})"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_booklet_jobs_document_chapter")
    op.execute("DROP INDEX IF EXISTS uq_booklet_jobs_document_whole")
    op.execute("DROP POLICY IF EXISTS booklet_jobs_own_insert ON booklet_jobs")
    op.execute("DROP POLICY IF EXISTS booklet_jobs_own_select ON booklet_jobs")
    op.execute("REVOKE SELECT, INSERT ON booklet_jobs FROM authenticated")
    op.execute("DROP INDEX IF EXISTS ix_booklet_jobs_claimable")
    op.execute("DROP TABLE IF EXISTS booklet_jobs")
