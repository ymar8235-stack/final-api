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

echo "[entrypoint] serving on ${PORT:-8000}"
exec uvicorn infra.serve:app --host 0.0.0.0 --port "${PORT:-8000}" --timeout-keep-alive 75
