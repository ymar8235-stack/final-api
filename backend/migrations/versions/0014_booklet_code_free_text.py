"""booklet_jobs.code stops being an enumerated list

`0011` made `code` a closed set of four: no_text, blocked, quota, model. It was
meant as a structured reason, and it worked until a fifth reason existed. The
page-bounds gate then refused a chapter with code `bounds`, the UPDATE that
recorded the refusal violated the constraint, and the IntegrityError replaced the
student's sentence - «الصفحات طلعت مش مظبوطة» - with the generic one.

A constraint that rejects the next failure code makes the system worse at
reporting failure the more failure modes it learns: every new reason would need a
migration before a student could be told what happened. The set belongs in code,
where it is allowed to grow; the column stays text so recording a refusal can
never itself fail.

Revision ID: 0014
Revises: 0013
"""

from __future__ import annotations

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE booklet_jobs DROP CONSTRAINT IF EXISTS booklet_jobs_code_check"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE booklet_jobs ADD CONSTRAINT booklet_jobs_code_check "
        "CHECK (code IS NULL OR code IN ('no_text','blocked','quota','model','bounds'))"
    )
