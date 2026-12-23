"""Schema for the ingest contract: page labels, quality, and job progress

The contract from the files lane separates two things this schema must not
conflate:

  page          the physical PDF page index, 1-based. Always present.
  page_label    the number printed on the page, or null.

They differ in reality. On an Egyptian school book PDF page 30 prints page ٤٢,
and the printed-number reader is currently disabled because it returned stable
but wrong digits, so page_label is null there.

So: `segments.page_number` stays NOT NULL, because a citation without a page is
not a citation. `page_label` is nullable, because it is an extra convenience,
not the identity of the page. Citations fall back to page_number, which is
always right.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

# Exactly the kinds the contract can emit.
SEGMENT_KINDS = (
    "title",
    "heading",
    "paragraph",
    "list_item",
    "definition",
    "equation",
    "table",
    "figure",
    "figure_caption",
    "footnote",
    "header",
    "footer",
    "page_number",
    "unreadable",
)


def upgrade() -> None:
    # ------------------------------------------------------------ pages
    op.execute("ALTER TABLE document_pages ADD COLUMN page_label text")
    op.execute("ALTER TABLE document_pages ADD COLUMN method text")
    op.execute("ALTER TABLE document_pages ADD COLUMN width_pt numeric(8,2)")
    op.execute("ALTER TABLE document_pages ADD COLUMN height_pt numeric(8,2)")
    op.execute("ALTER TABLE document_pages ADD COLUMN mean_confidence numeric(4,3)")
    op.execute("ALTER TABLE document_pages ADD COLUMN gaps jsonb NOT NULL DEFAULT '[]'::jsonb")
    op.execute(
        "ALTER TABLE document_pages ADD CONSTRAINT ck_document_pages_method "
        "CHECK (method IS NULL OR method IN ('text','ocr','native'))"
    )

    # --------------------------------------------------------- segments
    # page_label is nullable; page_number is not, and must stay that way.
    op.execute("ALTER TABLE segments ADD COLUMN page_label text")
    op.execute("ALTER TABLE segments ADD COLUMN confidence numeric(4,3)")
    op.execute("ALTER TABLE segments ADD COLUMN bbox double precision[]")
    op.execute("ALTER TABLE segments ADD COLUMN reading_order integer")
    op.execute("ALTER TABLE segments ADD COLUMN heading_level smallint")
    op.execute("ALTER TABLE segments ADD COLUMN flags text[] NOT NULL DEFAULT '{}'::text[]")
    op.execute("ALTER TABLE segments ADD COLUMN table_data jsonb")
    op.execute("ALTER TABLE segments ADD COLUMN source_meta jsonb")
    op.execute("ALTER TABLE segments ADD COLUMN external_id text")
    op.execute(
        "ALTER TABLE segments ADD CONSTRAINT ck_segments_bbox_shape "
        "CHECK (bbox IS NULL OR array_length(bbox, 1) = 4)"
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_segments_external ON segments (blob_id, external_id) "
        "WHERE external_id IS NOT NULL"
    )
    # Widen the kind vocabulary to the contract's exact set.
    op.execute("ALTER TABLE segments DROP CONSTRAINT IF EXISTS ck_segments_kind")
    kinds = ", ".join(f"'{k}'" for k in SEGMENT_KINDS)
    op.execute(f"ALTER TABLE segments ADD CONSTRAINT ck_segments_kind CHECK (kind IN ({kinds}))")

    # ------------------------------------------------------------ blobs
    # Quality lives on the blob, not the document: extraction happens once per
    # blob and every student who uploaded the same file shares the result.
    op.execute("ALTER TABLE document_blobs ADD COLUMN quality jsonb")
    op.execute("ALTER TABLE document_blobs ADD COLUMN quality_level text")
    op.execute("ALTER TABLE document_blobs ADD COLUMN numbers_dropped integer")
    op.execute("ALTER TABLE document_blobs ADD COLUMN uncertain_numbers integer")
    op.execute("ALTER TABLE document_blobs ADD COLUMN mean_confidence numeric(4,3)")
    op.execute("ALTER TABLE document_blobs ADD COLUMN pages_without_page_label integer")
    op.execute("ALTER TABLE document_blobs ADD COLUMN contract_version text")
    op.execute("ALTER TABLE document_blobs ADD COLUMN source_format text")
    op.execute("ALTER TABLE document_blobs ADD COLUMN pagination text")
    op.execute("ALTER TABLE document_blobs ADD COLUMN extraction jsonb")
    op.execute(
        "ALTER TABLE document_blobs ADD CONSTRAINT ck_document_blobs_quality_level "
        "CHECK (quality_level IS NULL OR quality_level IN ('ok','degraded','failed'))"
    )

    # ------------------------------------------------------------- jobs
    op.execute("ALTER TABLE content_jobs DROP CONSTRAINT IF EXISTS ck_content_jobs_stage")
    op.execute(
        "ALTER TABLE content_jobs ADD CONSTRAINT ck_content_jobs_stage CHECK ("
        "stage IN ('download','extract_text','ocr','detect_structure','segment','embed','index','ingest')"
        ")"
    )
    op.execute("ALTER TABLE content_jobs ADD COLUMN progress_pct smallint NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE content_jobs ADD COLUMN result jsonb")
    op.execute("ALTER TABLE content_jobs ADD COLUMN claimed_at timestamptz")
    # The worker claims with FOR UPDATE SKIP LOCKED; this index is what makes
    # that cheap when a queue builds up.
    op.execute(
        "CREATE INDEX ix_content_jobs_claimable ON content_jobs (stage, created_at) WHERE status = 'queued'"
    )

    # A student needs to poll their own job, and nothing else. Migration 0004
    # left content_jobs at default deny; this narrows that to exactly the job
    # behind a document the caller owns. Job state is system state, so it stays
    # read-only and scoped rather than opened up.
    op.execute("GRANT SELECT ON content_jobs TO authenticated")
    op.execute(
        "CREATE POLICY content_jobs_via_owned_document ON content_jobs FOR SELECT TO authenticated "
        "USING (EXISTS (SELECT 1 FROM documents d JOIN student_profiles p ON p.id = d.student_profile_id "
        "  WHERE d.blob_id = content_jobs.blob_id AND p.user_id = app_current_user_id()))"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS content_jobs_via_owned_document ON content_jobs")
    op.execute("REVOKE SELECT ON content_jobs FROM authenticated")
    op.execute("DROP INDEX IF EXISTS ix_content_jobs_claimable")
    for col in ("claimed_at", "result", "progress_pct"):
        op.execute(f"ALTER TABLE content_jobs DROP COLUMN IF EXISTS {col}")
    op.execute("ALTER TABLE content_jobs DROP CONSTRAINT IF EXISTS ck_content_jobs_stage")
    op.execute(
        "ALTER TABLE content_jobs ADD CONSTRAINT ck_content_jobs_stage CHECK ("
        "stage IN ('download','extract_text','ocr','detect_structure','segment','embed','index')"
        ")"
    )

    op.execute("ALTER TABLE document_blobs DROP CONSTRAINT IF EXISTS ck_document_blobs_quality_level")
    for col in (
        "quality",
        "quality_level",
        "numbers_dropped",
        "uncertain_numbers",
        "mean_confidence",
        "pages_without_page_label",
        "contract_version",
        "source_format",
        "pagination",
        "extraction",
    ):
        op.execute(f"ALTER TABLE document_blobs DROP COLUMN IF EXISTS {col}")

    op.execute("ALTER TABLE segments DROP CONSTRAINT IF EXISTS ck_segments_kind")
    op.execute(
        "ALTER TABLE segments ADD CONSTRAINT ck_segments_kind CHECK ("
        "kind IN ('paragraph','heading','list','table','figure_caption','formula'))"
    )
    op.execute("DROP INDEX IF EXISTS ux_segments_external")
    op.execute("ALTER TABLE segments DROP CONSTRAINT IF EXISTS ck_segments_bbox_shape")
    for col in (
        "page_label",
        "confidence",
        "bbox",
        "reading_order",
        "heading_level",
        "flags",
        "table_data",
        "source_meta",
        "external_id",
    ):
        op.execute(f"ALTER TABLE segments DROP COLUMN IF EXISTS {col}")

    op.execute("ALTER TABLE document_pages DROP CONSTRAINT IF EXISTS ck_document_pages_method")
    for col in ("page_label", "method", "width_pt", "height_pt", "mean_confidence", "gaps"):
        op.execute(f"ALTER TABLE document_pages DROP COLUMN IF EXISTS {col}")
