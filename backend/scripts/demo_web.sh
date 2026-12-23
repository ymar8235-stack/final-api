#!/usr/bin/env bash
# One command to let a person try the product in a browser.
#
#   ./scripts/demo_web.sh
#
# Starts the API and the ingest worker, then prints the URL. Local only: it binds
# 127.0.0.1 and mounts the demo page only when FINAL_ENV is not production.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-8011}"
export FINAL_ENV="${FINAL_ENV:-local}"
export FINAL_ENGINE_DATA_DIR="${FINAL_ENGINE_DATA_DIR:-/tmp/final-engine-data}"
export FINAL_STORAGE_LOCAL_ROOT="${FINAL_STORAGE_LOCAL_ROOT:-/tmp/final-files}"
export FINAL_TESSDATA_DIR="${FINAL_TESSDATA_DIR:-$PWD/tessdata}"

if [ ! -f tessdata/ara.traineddata ]; then
  echo "note: no Arabic OCR data; scanned books will not read. Run scripts/fetch_tessdata.sh"
fi

python -m alembic upgrade head >/dev/null
python -m app.jobs.ingest_worker --loop --interval 0.4 &
WORKER=$!
trap 'kill $WORKER 2>/dev/null || true' EXIT

echo
echo "  افتح في المتصفح:  http://127.0.0.1:$PORT/demo"
echo
exec python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
