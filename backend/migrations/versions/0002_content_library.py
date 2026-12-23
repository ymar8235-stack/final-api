"""content library, pipeline queue and the citation contract

Storage is content addressed (document_blobs.sha256 unique), so a textbook
uploaded by a thousand students in the same faculty is stored, extracted and
embedded once.

segments.page_number and chunks.page_number are NOT NULL. That is the whole
point: nothing can enter the knowledge base without a resolvable page, so
"every answer cites its page" is enforced by the schema, not by prompt
discipline.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    # Shared trigger body: keep *_normalized in step with the display column.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION final_normalize_text() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.text_normalized := coalesce(final_ar_normalize(NEW.text), '');
            RETURN NEW;
        END;
        $$
        """
    )

    op.create_table(
        "document_blobs",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(120), nullable=False),
        sa.Column("storage_backend", sa.String(20), server_default="local", nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("language", sa.String(5), server_default="ar", nullable=False),
        sa.Column("extraction_state", sa.String(20), server_default="pending", nullable=False),
        sa.Column("extraction_error", sa.Text(), nullable=True),
        sa.Column("extracted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sha256", name="uq_document_blobs_sha256"),
        sa.CheckConstraint(
            "extraction_state IN ('pending','extracting','extracted','failed','skipped')",
            name="ck_document_blobs_state",
        ),
    )
    op.create_index("ix_document_blobs_state", "document_blobs", ["extraction_state"])

    op.create_table(
        "documents",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("student_profile_id", UUID, nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("subject_id", UUID, nullable=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("author", sa.String(200), nullable=True),
        sa.Column("edition", sa.String(50), nullable=True),
        sa.Column("kind", sa.String(30), server_default="textbook", nullable=False),
        sa.Column("language", sa.String(5), server_default="ar", nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(20), server_default="uploaded", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["student_profile_id"], ["student_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("student_profile_id", "blob_id", name="uq_documents_owner_blob"),
        sa.CheckConstraint(
            "kind IN ('textbook','lecture_notes','slides','past_exam','handout','other')",
            name="ck_documents_kind",
        ),
        sa.CheckConstraint(
            "status IN ('uploaded','processing','ready','failed')", name="ck_documents_status"
        ),
    )
    op.create_index("ix_documents_profile", "documents", ["student_profile_id"])
    op.create_index("ix_documents_subject", "documents", ["subject_id"])

    op.create_table(
        "content_nodes",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("parent_id", UUID, nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(400), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("confidence", sa.SmallInteger(), nullable=True),
        sa.Column("source", sa.String(20), server_default="heuristic", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_id"], ["content_nodes.id"], ondelete="CASCADE"),
        sa.CheckConstraint("kind IN ('chapter','topic','section')", name="ck_content_nodes_kind"),
    )
    op.create_index("ix_content_nodes_blob", "content_nodes", ["blob_id", "order_index"])
    op.create_index("ix_content_nodes_parent", "content_nodes", ["parent_id"])

    op.create_table(
        "document_pages",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("char_count", sa.Integer(), nullable=True),
        sa.Column("is_scanned", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("ocr_engine", sa.String(40), nullable=True),
        sa.Column("ocr_confidence", sa.SmallInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("blob_id", "page_number", name="uq_document_pages_number"),
        sa.CheckConstraint("page_number >= 1", name="ck_document_pages_number_positive"),
    )

    op.create_table(
        "segments",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("page_id", UUID, nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("node_id", UUID, nullable=True),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("text_normalized", sa.Text(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=True),
        sa.Column("char_end", sa.Integer(), nullable=True),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(20), server_default="paragraph", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["page_id"], ["document_pages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["content_nodes.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("blob_id", "page_number", "order_index", name="uq_segments_position"),
        sa.CheckConstraint("page_number >= 1", name="ck_segments_page_positive"),
        sa.CheckConstraint(
            "kind IN ('paragraph','heading','list','table','figure_caption','formula')",
            name="ck_segments_kind",
        ),
    )
    op.create_index("ix_segments_blob_page", "segments", ["blob_id", "page_number"])
    op.execute(
        """
        CREATE TRIGGER trg_segments_normalize
        BEFORE INSERT OR UPDATE OF text ON segments
        FOR EACH ROW EXECUTE FUNCTION final_normalize_text()
        """
    )

    op.create_table(
        "chunks",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("segment_id", UUID, nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("text_normalized", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["segment_id"], ["segments.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("blob_id", "page_number", "order_index", name="uq_chunks_position"),
        sa.CheckConstraint("page_number >= 1", name="ck_chunks_page_positive"),
    )
    op.create_index("ix_chunks_blob", "chunks", ["blob_id"])
    op.create_index("ix_chunks_segment", "chunks", ["segment_id"])
    op.execute(
        """
        CREATE TRIGGER trg_chunks_normalize
        BEFORE INSERT OR UPDATE OF text ON chunks
        FOR EACH ROW EXECUTE FUNCTION final_normalize_text()
        """
    )

    op.create_table(
        "content_jobs",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("stage", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), server_default="queued", nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.SmallInteger(), server_default="3", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("blob_id", "stage", name="uq_content_jobs_blob_stage"),
        sa.CheckConstraint(
            "stage IN ('download','extract_text','ocr','detect_structure','segment','embed','index')",
            name="ck_content_jobs_stage",
        ),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed','skipped')", name="ck_content_jobs_status"
        ),
    )
    op.create_index("ix_content_jobs_pending", "content_jobs", ["status", "stage"])

    # ------------------------------------------------- study artifacts (schema only)
    op.create_table(
        "study_artifacts",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("student_profile_id", UUID, nullable=False),
        sa.Column("subject_id", UUID, nullable=True),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("title", sa.String(300), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("status", sa.String(20), server_default="draft", nullable=False),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["student_profile_id"], ["student_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "kind IN ('explanation','summary','flashcards','quiz','mind_map','revision_plan')",
            name="ck_study_artifacts_kind",
        ),
        sa.CheckConstraint("status IN ('draft','ready','failed')", name="ck_study_artifacts_status"),
    )
    op.create_index("ix_study_artifacts_profile", "study_artifacts", ["student_profile_id", "kind"])

    op.create_table(
        "artifact_citations",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("artifact_id", UUID, nullable=False),
        sa.Column("segment_id", UUID, nullable=False),
        sa.Column("blob_id", UUID, nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("claim_index", sa.SmallInteger(), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["artifact_id"], ["study_artifacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["segment_id"], ["segments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["blob_id"], ["document_blobs.id"], ondelete="CASCADE"),
        sa.CheckConstraint("page_number >= 1", name="ck_artifact_citations_page_positive"),
    )
    op.create_index("ix_artifact_citations_artifact", "artifact_citations", ["artifact_id"])


def downgrade() -> None:
    for table in (
        "artifact_citations",
        "study_artifacts",
        "content_jobs",
        "chunks",
        "segments",
        "document_pages",
        "content_nodes",
        "documents",
        "document_blobs",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION IF EXISTS final_normalize_text() CASCADE")
