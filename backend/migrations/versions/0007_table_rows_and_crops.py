"""Table rows, and the crop rectangle a client needs for uncertain numbers

Two things arrive from the ingest contract in 0.1.2, and both are storage
changes rather than retrieval changes.

1. A new segment kind, `table_row`: one segment per body row, with the column
   headers baked into the row text and the structured header list beside it.
   A ledger row stops looking like a noisy fragment, which is the fix for the
   account-401-lands-on-the-wrong-page defect the engines lane measured.

2. `crop_bbox` on every segment: the rectangle a client cuts a crop from, in PDF
   points with origin top-left, page coordinates, never pixels. This exists for a
   product decision: for numeric content we do not show a number we are not sure
   of, we show the student the crop of the page so they read it themselves. The
   coordinate space is stored as given and must not be converted anywhere.

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# Exactly the kinds the contract can emit as of 0.1.2.
SEGMENT_KINDS = (
    "title",
    "heading",
    "paragraph",
    "list_item",
    "definition",
    "equation",
    "table",
    "table_row",
    "figure",
    "figure_caption",
    "footnote",
    "header",
    "footer",
    "page_number",
    "unreadable",
)


def upgrade() -> None:
    op.execute("ALTER TABLE segments DROP CONSTRAINT IF EXISTS ck_segments_kind")
    kinds = ", ".join(f"'{k}'" for k in SEGMENT_KINDS)
    op.execute(f"ALTER TABLE segments ADD CONSTRAINT ck_segments_kind CHECK (kind IN ({kinds}))")

    # Same shape and same coordinate space as bbox. Kept separate because a
    # citation may need a tighter crop than the line it came from.
    op.execute("ALTER TABLE segments ADD COLUMN crop_bbox double precision[]")
    op.execute(
        "ALTER TABLE segments ADD CONSTRAINT ck_segments_crop_bbox_shape "
        "CHECK (crop_bbox IS NULL OR array_length(crop_bbox, 1) = 4)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE segments DROP CONSTRAINT IF EXISTS ck_segments_crop_bbox_shape")
    op.execute("ALTER TABLE segments DROP COLUMN IF EXISTS crop_bbox")
    op.execute("ALTER TABLE segments DROP CONSTRAINT IF EXISTS ck_segments_kind")
    op.execute(
        "ALTER TABLE segments ADD CONSTRAINT ck_segments_kind CHECK (kind IN ("
        "'title','heading','paragraph','list_item','definition','equation','table',"
        "'figure','figure_caption','footnote','header','footer','page_number','unreadable'"
        "))"
    )
