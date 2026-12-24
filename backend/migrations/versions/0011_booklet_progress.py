"""booklet_jobs: a failure code, the planned chapter count and the page budget

Three things the library row could not say before this migration.

`code` is a structured reason a chapter failed. The row already carries free-text
`error` and `error_detail`, and a code parsed back out of prose is a code that
changes shape when somebody rewords a message. The set is closed because the app
decides what to offer from it: `no_text` means the book has no readable text
there, `blocked` means the provider refused, `quota` means today's budget is
spent, `model` means the model answered something unusable.

`chapters_planned` is how many chapters the booklet is going to have. Without it
nothing can tell chapter six of nine from chapter six of six, so a partial
booklet and a complete one read the same.

`page_budget` is the share of the booklet a chapter may use, stored once at the
booklet level because that is where it is decided: a booklet is 5 to 50 pages, a
chapter runs about 2.2 of them, so the per-chapter ceiling is the booklet's pages
divided by the planned chapters. Nine copies of the same number is nine chances
to disagree with itself.

Revision ID: 0011
Revises: 0010
"""

from __future__ import annotations

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE booklet_jobs
            ADD COLUMN code text
                CHECK (code IN ('no_text','blocked','quota','model')),
            ADD COLUMN chapters_planned integer
                CHECK (chapters_planned IS NULL OR chapters_planned >= 1),
            ADD COLUMN page_budget integer
                CHECK (page_budget IS NULL OR page_budget > 0)
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE booklet_jobs
            DROP COLUMN IF EXISTS page_budget,
            DROP COLUMN IF EXISTS chapters_planned,
            DROP COLUMN IF EXISTS code
        """
    )
