"""the store is readable by the student role, because that is what it is for

`0013` created `booklet_chapters` and stopped there: no GRANT, no policy. So the
table the whole product exists to serve could not be read by the role the app
uses for students, and the first request for a stored chapter came back as
«permission denied for table booklet_chapters» - a 500 where a booklet should be.

Read-only on purpose. A stored chapter is written by the worker through the
privileged role and by nobody else: it is one chapter per book, shared by every
reader, so there is no per-row ownership to enforce and a student who could write
it could serve a chapter nobody admitted.
"""

from __future__ import annotations

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON booklet_chapters TO authenticated")
    op.execute("ALTER TABLE booklet_chapters ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY booklet_chapters_read ON booklet_chapters "
        "FOR SELECT TO authenticated USING (true)"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS booklet_chapters_read ON booklet_chapters")
    op.execute("REVOKE SELECT ON booklet_chapters FROM authenticated")
