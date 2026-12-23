"""identity, catalog and academic profile

Creates the foundation: who a person is (identity), the shared academic
reference data every student points into (catalog), and one student's place in
it plus their subjects (academic).

Also installs final_ar_normalize(), the single implementation of Arabic
matching normalisation. Triggers keep the *_normalized columns in step, so no
application code can write a row whose normalised form disagrees with the
search index.

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    # ---------------------------------------------------------------- Arabic
    # Normalisation for MATCHING only; display text is never touched.
    # One implementation, in SQL, so the index and the query can never drift.
    # IMMUTABLE so it can back an expression index.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION final_ar_normalize(input text)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        AS $$
            SELECT CASE WHEN input IS NULL THEN NULL ELSE
                btrim(
                    regexp_replace(
                        regexp_replace(
                            regexp_replace(
                                regexp_replace(
                                    regexp_replace(
                                        lower(translate(
                                            -- strip harakat, tanween, superscript alef, tatweel
                                            regexp_replace(input, '[\u064b-\u065f\u0670\u0640]', '', 'g'),
                                            -- Arabic-Indic digits -> Latin
                                            '\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669'
                                            '\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9',
                                            '01234567890123456789'
                                        )),
                                        '[\u0622\u0623\u0625\u0671]', '\u0627', 'g'),  -- alef forms -> ا
                                    '\u0629', '\u0647', 'g'),                            -- ة -> ه
                                '[\u0649\u0626]', '\u064a', 'g'),                        -- ى ئ -> ي
                            '\u0624', '\u0648', 'g'),                                    -- ؤ -> و
                        '[^[:alnum:]\u0600-\u06ff]+', ' ', 'g')
                )
            END;
        $$
        """
    )

    # ------------------------------------------------------------- identity
    op.create_table(
        "users",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("phone", sa.String(20), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("locale", sa.String(5), server_default="ar", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("locale IN ('ar','en')", name="ck_users_locale"),
    )
    # Case-insensitive uniqueness without the citext extension.
    op.execute("CREATE UNIQUE INDEX ux_users_email_lower ON users (lower(email))")
    op.execute("CREATE UNIQUE INDEX ux_users_phone ON users (phone) WHERE phone IS NOT NULL")

    op.create_table(
        "refresh_tokens",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_hash"),
    )
    op.create_index("ix_refresh_tokens_user", "refresh_tokens", ["user_id"])

    # -------------------------------------------------------------- catalog
    op.create_table(
        "countries",
        sa.Column("id", sa.SmallInteger(), autoincrement=True, nullable=False),
        sa.Column("iso2", sa.String(2), nullable=False),
        sa.Column("iso3", sa.String(3), nullable=True),
        sa.Column("name_ar", sa.String(120), nullable=False),
        sa.Column("name_en", sa.String(120), nullable=False),
        sa.Column("default_locale", sa.String(5), server_default="ar", nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("iso2", name="uq_countries_iso2"),
    )

    op.create_table(
        "universities",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("country_id", sa.SmallInteger(), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("name_ar", sa.String(200), nullable=False),
        sa.Column("name_en", sa.String(200), nullable=True),
        sa.Column("kind", sa.String(20), server_default="public", nullable=False),
        sa.Column("city", sa.String(120), nullable=True),
        sa.Column("website", sa.String(200), nullable=True),
        sa.Column("is_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["country_id"], ["countries.id"]),
        sa.UniqueConstraint("country_id", "slug", name="uq_universities_country_slug"),
        sa.CheckConstraint("kind IN ('public','private','institute')", name="ck_universities_kind"),
    )

    op.create_table(
        "faculties",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("university_id", UUID, nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("name_ar", sa.String(200), nullable=False),
        sa.Column("name_en", sa.String(200), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["university_id"], ["universities.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("university_id", "slug", name="uq_faculties_university_slug"),
    )

    op.create_table(
        "departments",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("faculty_id", UUID, nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("name_ar", sa.String(200), nullable=False),
        sa.Column("name_en", sa.String(200), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["faculty_id"], ["faculties.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("faculty_id", "slug", name="uq_departments_faculty_slug"),
    )

    op.create_table(
        "programmes",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("department_id", UUID, nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("name_ar", sa.String(200), nullable=False),
        sa.Column("name_en", sa.String(200), nullable=True),
        sa.Column("degree", sa.String(20), server_default="bachelor", nullable=False),
        # year = 4 levels x 2 terms; semester_credit = 8+ levels x 1 term.
        sa.Column("level_kind", sa.String(20), server_default="year", nullable=False),
        sa.Column("duration_levels", sa.SmallInteger(), server_default="4", nullable=False),
        sa.Column("terms_per_level", sa.SmallInteger(), server_default="2", nullable=False),
        sa.Column("total_credit_hours", sa.SmallInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["department_id"], ["departments.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("department_id", "slug", name="uq_programmes_department_slug"),
        sa.CheckConstraint("level_kind IN ('year','semester_credit')", name="ck_programmes_level_kind"),
        sa.CheckConstraint("duration_levels BETWEEN 1 AND 12", name="ck_programmes_duration"),
        sa.CheckConstraint("terms_per_level BETWEEN 1 AND 4", name="ck_programmes_terms"),
    )

    op.create_table(
        "curricula",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("programme_id", UUID, nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("is_current", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["programme_id"], ["programmes.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("programme_id", "version", name="uq_curricula_programme_version"),
    )
    # Exactly one current curriculum per programme.
    op.execute("CREATE UNIQUE INDEX ux_curricula_one_current ON curricula (programme_id) WHERE is_current")

    op.create_table(
        "curriculum_terms",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("curriculum_id", UUID, nullable=False),
        sa.Column("level", sa.SmallInteger(), nullable=False),
        sa.Column("term_index", sa.SmallInteger(), nullable=False),
        sa.Column("name_ar", sa.String(120), nullable=True),
        sa.Column("name_en", sa.String(120), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["curriculum_id"], ["curricula.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("curriculum_id", "level", "term_index", name="uq_curriculum_terms_slot"),
    )

    op.create_table(
        "courses",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("university_id", UUID, nullable=True),
        sa.Column("department_id", UUID, nullable=True),
        sa.Column("code", sa.String(30), nullable=False),
        sa.Column("name_ar", sa.String(200), nullable=False),
        sa.Column("name_en", sa.String(200), nullable=True),
        sa.Column("credit_hours", sa.Numeric(4, 1), nullable=True),
        sa.Column("description_ar", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["university_id"], ["universities.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["department_id"], ["departments.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("university_id", "code", name="uq_courses_university_code"),
    )

    op.create_table(
        "curriculum_courses",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("curriculum_id", UUID, nullable=False),
        sa.Column("curriculum_term_id", UUID, nullable=False),
        sa.Column("course_id", UUID, nullable=False),
        sa.Column("requirement", sa.String(30), server_default="core", nullable=False),
        sa.Column("credit_hours", sa.Numeric(4, 1), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["curriculum_id"], ["curricula.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["curriculum_term_id"], ["curriculum_terms.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("curriculum_term_id", "course_id", name="uq_curriculum_courses_slot"),
        sa.CheckConstraint(
            "requirement IN ('core','elective','university_requirement')",
            name="ck_curriculum_courses_requirement",
        ),
    )

    # ------------------------------------------------------------- academic
    op.create_table(
        "student_profiles",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("country_id", sa.SmallInteger(), nullable=True),
        sa.Column("university_id", UUID, nullable=True),
        sa.Column("faculty_id", UUID, nullable=True),
        sa.Column("department_id", UUID, nullable=True),
        sa.Column("programme_id", UUID, nullable=True),
        sa.Column("curriculum_id", UUID, nullable=True),
        sa.Column("university_name_raw", sa.String(200), nullable=True),
        sa.Column("faculty_name_raw", sa.String(200), nullable=True),
        sa.Column("department_name_raw", sa.String(200), nullable=True),
        sa.Column("needs_catalog_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("current_level", sa.SmallInteger(), nullable=False),
        sa.Column("current_term_index", sa.SmallInteger(), nullable=False),
        sa.Column("academic_year", sa.String(9), nullable=True),
        sa.Column("credit_hours_required", sa.SmallInteger(), nullable=True),
        sa.Column("credit_hours_completed", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("gpa", sa.Numeric(3, 2), nullable=True),
        sa.Column("gpa_scale", sa.Numeric(3, 1), server_default="4.0", nullable=False),
        sa.Column("goal_kind", sa.String(30), nullable=True),
        sa.Column("goal", sa.Text(), nullable=True),
        sa.Column("target_gpa", sa.Numeric(3, 2), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["country_id"], ["countries.id"]),
        sa.ForeignKeyConstraint(["university_id"], ["universities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["faculty_id"], ["faculties.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["department_id"], ["departments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["programme_id"], ["programmes.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["curriculum_id"], ["curricula.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("user_id", name="uq_student_profiles_user"),
        sa.CheckConstraint(
            "university_id IS NOT NULL OR university_name_raw IS NOT NULL",
            name="ck_student_profiles_university_known",
        ),
        sa.CheckConstraint("current_level >= 1", name="ck_student_profiles_level"),
        sa.CheckConstraint("current_term_index >= 1", name="ck_student_profiles_term"),
    )
    op.create_index("ix_student_profiles_catalog_review", "student_profiles", ["needs_catalog_review"])

    op.create_table(
        "subjects",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("student_profile_id", UUID, nullable=False),
        sa.Column("course_id", UUID, nullable=True),
        sa.Column("code", sa.String(30), nullable=True),
        sa.Column("title_ar", sa.String(200), nullable=False),
        sa.Column("title_en", sa.String(200), nullable=True),
        sa.Column("title_ar_normalized", sa.Text(), server_default="", nullable=False),
        sa.Column("credit_hours", sa.Numeric(4, 1), server_default="3.0", nullable=False),
        sa.Column("level", sa.SmallInteger(), nullable=True),
        sa.Column("term_index", sa.SmallInteger(), nullable=True),
        sa.Column("academic_year", sa.String(9), nullable=True),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column("grade", sa.String(10), nullable=True),
        sa.Column("grade_points", sa.Numeric(3, 2), nullable=True),
        sa.Column("instructor", sa.String(200), nullable=True),
        sa.Column("color_hex", sa.String(7), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["student_profile_id"], ["student_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="SET NULL"),
        sa.UniqueConstraint(
            "student_profile_id",
            "academic_year",
            "term_index",
            "title_ar",
            name="uq_subjects_once_per_term",
        ),
        sa.CheckConstraint("credit_hours > 0", name="ck_subjects_credit_hours"),
        sa.CheckConstraint("status IN ('active','completed','withdrawn')", name="ck_subjects_status"),
    )
    op.create_index("ix_subjects_profile", "subjects", ["student_profile_id"])
    op.execute(
        """
        CREATE OR REPLACE FUNCTION final_subjects_normalize() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.title_ar_normalized := coalesce(final_ar_normalize(NEW.title_ar), '');
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_subjects_normalize
        BEFORE INSERT OR UPDATE OF title_ar ON subjects
        FOR EACH ROW EXECUTE FUNCTION final_subjects_normalize()
        """
    )

    op.create_table(
        "class_sessions",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("subject_id", UUID, nullable=False),
        sa.Column("kind", sa.String(20), server_default="lecture", nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("starts_at", sa.Time(), nullable=False),
        sa.Column("ends_at", sa.Time(), nullable=False),
        sa.Column("location", sa.String(200), nullable=True),
        sa.Column("instructor", sa.String(200), nullable=True),
        sa.Column("recurs_until", sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.id"], ondelete="CASCADE"),
        sa.CheckConstraint("weekday BETWEEN 1 AND 7", name="ck_class_sessions_weekday"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_class_sessions_time_order"),
        sa.CheckConstraint(
            "kind IN ('lecture','section','lab','office_hours')", name="ck_class_sessions_kind"
        ),
    )
    op.create_index("ix_class_sessions_subject", "class_sessions", ["subject_id"])

    op.create_table(
        "assessments",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("subject_id", UUID, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("weight_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("location", sa.String(200), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "kind IN ('midterm','final','quiz','assignment','project','practical')",
            name="ck_assessments_kind",
        ),
        sa.CheckConstraint(
            "weight_pct IS NULL OR (weight_pct > 0 AND weight_pct <= 100)",
            name="ck_assessments_weight",
        ),
    )
    op.create_index("ix_assessments_subject", "assessments", ["subject_id"])
    op.create_index("ix_assessments_due", "assessments", ["due_at"])


def downgrade() -> None:
    for table in (
        "assessments",
        "class_sessions",
        "subjects",
        "student_profiles",
        "curriculum_courses",
        "courses",
        "curriculum_terms",
        "curricula",
        "programmes",
        "departments",
        "faculties",
        "universities",
        "countries",
        "refresh_tokens",
        "users",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION IF EXISTS final_subjects_normalize() CASCADE")
    op.execute("DROP FUNCTION IF EXISTS final_ar_normalize(text)")
