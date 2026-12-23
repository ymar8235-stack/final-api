"""Conversation state for the assistant

The engine keeps a `session_state` that makes follow-ups work: it holds the last
quote and page the student was reading, so «وبعدين؟» knows what "then" refers to.

That value is opaque. We store it verbatim in jsonb and hand it back verbatim.
We never parse it, never rebuild it from the answer text, and never carry it
across students. Reconstructing it would quietly break the binding, and a broken
binding shows up as a confident answer to the wrong question.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "study_conversations",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("student_profile_id", UUID, nullable=False),
        sa.Column("document_id", UUID, nullable=True),
        sa.Column("state", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("turns", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["student_profile_id"], ["student_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_study_conversations_profile", "study_conversations", ["student_profile_id", "updated_at"]
    )

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON study_conversations TO authenticated")
    op.execute("ALTER TABLE study_conversations ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY study_conversations_own ON study_conversations FOR ALL TO authenticated "
        "USING (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = study_conversations.student_profile_id AND p.user_id = app_current_user_id())) "
        "WITH CHECK (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = study_conversations.student_profile_id AND p.user_id = app_current_user_id()))"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS study_conversations_own ON study_conversations")
    op.drop_table("study_conversations")
