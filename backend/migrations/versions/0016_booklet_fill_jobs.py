"""the fill of a book is a row, not a request

A fill walks a book's chapters and writes each one through the gates: minutes per
chapter, hours per book. It was shipped synchronous inside its HTTP request, which
works only because uvicorn puts a `def` handler in a threadpool and the build
survives the client connection dropping - an accident of the framework, not a
design, and a whole book never fits inside a proxy window.

So the ops action becomes a row: the route inserts it and returns, a thread claims
it, an operator polls it. `written` and `refused` stay on the row because what a
fill did has to outlive the process that did it, and because a refused chapter was
paid for and the cost belongs on the record.

`heartbeat_at` is the stall signal: a `running` row with an old heartbeat is a
dead process, not a slow chapter.

No grant to `authenticated` and no policy: this is an operator table. A student
never reads it, and a student who could write it could serve a chapter nobody
admitted.
"""

from __future__ import annotations

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE booklet_fill_jobs (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            blob_id uuid NOT NULL REFERENCES document_blobs(id) ON DELETE CASCADE,
            tier varchar(20) NOT NULL DEFAULT 'standard',
            status varchar(20) NOT NULL DEFAULT 'queued',
            max_chapters integer,
            written jsonb NOT NULL DEFAULT '[]'::jsonb,
            refused jsonb NOT NULL DEFAULT '[]'::jsonb,
            stopped text,
            error text,
            heartbeat_at timestamptz,
            started_at timestamptz,
            finished_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_booklet_fill_jobs_status
                CHECK (status IN ('queued','running','done','failed')),
            CONSTRAINT ck_booklet_fill_jobs_max
                CHECK (max_chapters IS NULL OR max_chapters >= 1)
        )
        """
    )
    op.execute("CREATE INDEX ix_booklet_fill_jobs_document ON booklet_fill_jobs (document_id)")
    op.execute(
        "CREATE UNIQUE INDEX uq_booklet_fill_jobs_live ON booklet_fill_jobs (document_id) "
        "WHERE status IN ('queued','running')"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS booklet_fill_jobs")
