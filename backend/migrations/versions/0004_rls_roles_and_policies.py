"""Row level security: roles, grants, and policies keyed to the session

Why this migration exists
-------------------------
The API connects as `postgres`, a role that bypasses row level security. Under
that role every RLS policy is inert: it compiles, it looks like protection, and
it filters nothing.
That is worse than no policy, because it reads as a guarantee.

Two things fix it, and both are here:

1. The roles and grants Supabase provisions for us in production, created here
   so a local database behaves the same way. Without this, the RLS path is only
   ever exercised in production, which is the wrong place to find out.

2. `app_current_user_id()`, which reads the caller's id from
   `request.jwt.claims`. The API sets that setting per transaction (see
   app/core/db.py::student_session) together with `SET LOCAL role authenticated`.

After `SET LOCAL role authenticated` the effective role is `authenticated`,
which neither owns the tables nor bypasses RLS, so policies apply to it even
though the connection was opened as `postgres`. That is the whole mechanism,
and it is the same one Supabase relies on.

Tables that students must never reach (`refresh_tokens`, `content_jobs`) get RLS
enabled with no policy at all: default deny.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Tables a signed-in student may read but never write: shared content, deduped
# across students, reachable only through a document they own.
READ_ONLY_CONTENT = (
    "document_blobs",
    "content_nodes",
    "document_pages",
    "segments",
    "chunks",
    "chunk_embeddings",
)

# Tables the student owns rows in.
OWNED = (
    "users",
    "student_profiles",
    "subjects",
    "class_sessions",
    "assessments",
    "documents",
    "study_artifacts",
)

# Public reference data: readable by any signed-in student, writable only by ops.
CATALOG = (
    "countries",
    "universities",
    "faculties",
    "departments",
    "programmes",
    "curricula",
    "curriculum_terms",
    "courses",
    "curriculum_courses",
)

# Reachable only with a service key, from the worker. RLS on, no policy: deny all.
DENY_ALL = ("refresh_tokens", "content_jobs", "artifact_citations")


def upgrade() -> None:
    # ---------------------------------------------------------------- roles
    # Supabase creates these already; the guard makes this a no-op there and
    # creates them locally so local and production agree.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                CREATE ROLE authenticated NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                CREATE ROLE anon NOLOGIN;
            END IF;
        END
        $$;
        """
    )

    # --------------------------------------------------------------- grants
    op.execute("GRANT USAGE ON SCHEMA public TO authenticated")

    for table in CATALOG:
        op.execute(f"GRANT SELECT ON {table} TO authenticated")

    for table in READ_ONLY_CONTENT:
        op.execute(f"GRANT SELECT ON {table} TO authenticated")

    for table in OWNED:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO authenticated")

    # Countries uses a serial id; the catalogue is seeded by ops, never by a
    # student, so no sequence grant is needed.

    # ------------------------------------------------------- session identity
    # Mirrors Supabase's auth.uid(): the id is the `sub` claim of the caller's
    # JWT, which the API puts in request.jwt.claims for the transaction.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION app_current_user_id() RETURNS uuid
        LANGUAGE sql
        STABLE
        AS $$
            SELECT CASE
                WHEN nullif(current_setting('request.jwt.claims', true), '') IS NULL
                    THEN NULL
                ELSE nullif(
                    (nullif(current_setting('request.jwt.claims', true), '')::json ->> 'sub'),
                    ''
                )::uuid
            END
        $$
        """
    )

    # ------------------------------------------------------------------ RLS
    for table in OWNED + READ_ONLY_CONTENT + DENY_ALL:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")

    # A student reads and edits only their own account row.
    op.execute(
        "CREATE POLICY users_self_select ON users FOR SELECT TO authenticated "
        "USING (id = app_current_user_id())"
    )
    op.execute(
        "CREATE POLICY users_self_update ON users FOR UPDATE TO authenticated "
        "USING (id = app_current_user_id()) WITH CHECK (id = app_current_user_id())"
    )

    op.execute(
        "CREATE POLICY student_profiles_own ON student_profiles FOR ALL TO authenticated "
        "USING (user_id = app_current_user_id()) "
        "WITH CHECK (user_id = app_current_user_id())"
    )

    op.execute(
        "CREATE POLICY subjects_own ON subjects FOR ALL TO authenticated "
        "USING (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = subjects.student_profile_id AND p.user_id = app_current_user_id())) "
        "WITH CHECK (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = subjects.student_profile_id AND p.user_id = app_current_user_id()))"
    )

    op.execute(
        "CREATE POLICY class_sessions_own ON class_sessions FOR ALL TO authenticated "
        "USING (EXISTS (SELECT 1 FROM subjects s JOIN student_profiles p ON p.id = s.student_profile_id "
        "  WHERE s.id = class_sessions.subject_id AND p.user_id = app_current_user_id())) "
        "WITH CHECK (EXISTS (SELECT 1 FROM subjects s JOIN student_profiles p ON p.id = s.student_profile_id "
        "  WHERE s.id = class_sessions.subject_id AND p.user_id = app_current_user_id()))"
    )

    op.execute(
        "CREATE POLICY assessments_own ON assessments FOR ALL TO authenticated "
        "USING (EXISTS (SELECT 1 FROM subjects s JOIN student_profiles p ON p.id = s.student_profile_id "
        "  WHERE s.id = assessments.subject_id AND p.user_id = app_current_user_id())) "
        "WITH CHECK (EXISTS (SELECT 1 FROM subjects s JOIN student_profiles p ON p.id = s.student_profile_id "
        "  WHERE s.id = assessments.subject_id AND p.user_id = app_current_user_id()))"
    )

    op.execute(
        "CREATE POLICY documents_own ON documents FOR ALL TO authenticated "
        "USING (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = documents.student_profile_id AND p.user_id = app_current_user_id())) "
        "WITH CHECK (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = documents.student_profile_id AND p.user_id = app_current_user_id()))"
    )

    # The attack this blocks: a student changes a file id in a URL and reads
    # someone else's textbook. A blob is visible only if the caller owns a
    # document pointing at it. The same shape applies to everything hanging off
    # a blob, because a page or a segment is only meaningful inside a document
    # the student actually has.
    owned_blob = (
        "EXISTS (SELECT 1 FROM documents d JOIN student_profiles p ON p.id = d.student_profile_id "
        "WHERE d.blob_id = {col} AND p.user_id = app_current_user_id())"
    )
    # document_blobs is the blob itself, so its own id is the column to match;
    # everything else hangs off a blob_id foreign key.
    op.execute(
        "CREATE POLICY document_blobs_via_owned_document ON document_blobs "
        "FOR SELECT TO authenticated "
        f"USING ({owned_blob.format(col='document_blobs.id')})"
    )
    for table in ("content_nodes", "document_pages", "segments", "chunks"):
        op.execute(
            f"CREATE POLICY {table}_via_owned_document ON {table} FOR SELECT TO authenticated "
            f"USING ({owned_blob.format(col=f'{table}.blob_id')})"
        )

    op.execute(
        "CREATE POLICY chunk_embeddings_via_owned_document ON chunk_embeddings FOR SELECT TO authenticated "
        "USING (EXISTS (SELECT 1 FROM chunks c JOIN documents d ON d.blob_id = c.blob_id "
        "  JOIN student_profiles p ON p.id = d.student_profile_id "
        "  WHERE c.id = chunk_embeddings.chunk_id AND p.user_id = app_current_user_id()))"
    )

    op.execute(
        "CREATE POLICY study_artifacts_own ON study_artifacts FOR ALL TO authenticated "
        "USING (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = study_artifacts.student_profile_id AND p.user_id = app_current_user_id())) "
        "WITH CHECK (EXISTS (SELECT 1 FROM student_profiles p "
        "  WHERE p.id = study_artifacts.student_profile_id AND p.user_id = app_current_user_id()))"
    )

    # Catalog is shared reference data. RLS stays off and the grant is SELECT
    # only, which is simpler than a policy that always evaluates true.


def downgrade() -> None:
    for table in OWNED + READ_ONLY_CONTENT + DENY_ALL:
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    for table in (
        "chunk_embeddings",
        "chunks",
        "segments",
        "document_pages",
        "content_nodes",
        "document_blobs",
        "study_artifacts",
        "documents",
        "assessments",
        "class_sessions",
        "subjects",
        "student_profiles",
        "users",
    ):
        op.execute(f"DROP POLICY IF EXISTS {table}_own ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_via_owned_document ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_self_select ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_self_update ON {table}")

    op.execute("DROP FUNCTION IF EXISTS app_current_user_id()")
