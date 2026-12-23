#!/bin/sh
# Container start: normalise the database URL, migrate, seed, serve.
set -e

# Render's "add from database" link hands the service a DATABASE_URL. The app
# reads FINAL_DATABASE_URL, so map it rather than typing a password anywhere.
if [ -z "${FINAL_DATABASE_URL:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
    FINAL_DATABASE_URL="$DATABASE_URL"
fi

# SQLAlchemy needs the psycopg3 driver named in the scheme; providers hand out
# postgres:// or postgresql://.
case "${FINAL_DATABASE_URL:-}" in
    postgres://*)   FINAL_DATABASE_URL="postgresql+psycopg://${FINAL_DATABASE_URL#postgres://}" ;;
    postgresql://*) FINAL_DATABASE_URL="postgresql+psycopg://${FINAL_DATABASE_URL#postgresql://}" ;;
esac
export FINAL_DATABASE_URL

echo "[entrypoint] migrating"
alembic upgrade head

echo "[entrypoint] seeding catalogue"
python -m scripts.seed_catalog || echo "[entrypoint] seed reported a problem; continuing"

# The student-facing session does SET LOCAL role authenticated (see
# app/core/db.py). Supabase provisions that membership; a plain Postgres does
# not, and without it every student route fails with InsufficientPrivilege.
echo "[entrypoint] RLS role membership"
python - <<'PYEOF' || true
from sqlalchemy import text
from app.core.db import get_engine

with get_engine().begin() as conn:
    row = conn.execute(
        text("SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user")
    ).first()
    print("[entrypoint] connected as", row[0], "superuser:", row[1], flush=True)
    try:
        conn.execute(text("GRANT authenticated TO CURRENT_USER"))
        print("[entrypoint] granted authenticated to", row[0], flush=True)
    except Exception as exc:  # noqa: BLE001 - report, never block the boot
        print("[entrypoint] grant failed:", exc, flush=True)
PYEOF

# The API only enqueues ingest work: POST /v1/library/documents writes a
# content_jobs row and returns. app/jobs/ingest_worker.py is the process that
# claims it. Without it every upload sits at status "queued" for ever, which is
# exactly what happened on the first deploy.
# One-off proof that this image can shape and render Arabic. Costs a couple of
# seconds and only runs when the flag is set, so the flag is set for the deploy
# that introduces the renderer and then turned off.
if [ "${FINAL_PROVE_RENDER:-0}" = "1" ]; then
    echo "[entrypoint] proving the Arabic renderer"
    python /app/infra/prove_render.py || echo "[entrypoint] render proof FAILED (see above)"
fi

echo "[entrypoint] starting ingest worker"
python -m app.jobs.ingest_worker --loop &

echo "[entrypoint] serving on ${PORT:-8000}"
exec uvicorn infra.serve:app --host 0.0.0.0 --port "${PORT:-8000}" --timeout-keep-alive 75
