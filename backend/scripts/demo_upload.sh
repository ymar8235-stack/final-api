#!/usr/bin/env bash
# Upload -> queue -> worker -> read a page, against a running API.
# Usage: ./scripts/demo_upload.sh [base_url] [pdf_path]
set -euo pipefail

BASE="${1:-http://127.0.0.1:8011}"
PDF="${2:-ingest/tests/fixtures/sample_ar.pdf}"
EMAIL="upload$(date +%s)@example.com"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

step "1. Sign up and create a profile"
cat > "$TMP/s.json" <<JSON
{"email":"$EMAIL","password":"correct-horse-battery","display_name":"سارة","locale":"ar"}
JSON
curl -sf -X POST "$BASE/v1/auth/signup" -H 'content-type: application/json' \
  --data @"$TMP/s.json" > "$TMP/auth.json"
TOKEN=$(jq -r '.tokens.access_token' "$TMP/auth.json")
AUTH="Authorization: Bearer $TOKEN"
cat > "$TMP/p.json" <<'JSON'
{"university_slug":"cairo-university","faculty_slug":"engineering",
 "department_slug":"computer-engineering","current_level":1,"current_term_index":1}
JSON
curl -sf -X PUT "$BASE/v1/me/academic-profile" -H "$AUTH" \
  -H 'content-type: application/json' --data @"$TMP/p.json" > /dev/null
echo "profile created"

step "2. Upload a real Arabic PDF"
curl -s -X POST "$BASE/v1/library/documents" -H "$AUTH" \
  -F "file=@$PDF;type=application/pdf" -F "kind=textbook" \
  -F "title=فيزياء - ملاحظات المحاضرة" -o "$TMP/up.json" -w 'HTTP %{http_code}\n'
jq . "$TMP/up.json"
DOC=$(jq -r '.document_id' "$TMP/up.json")
JOB=$(jq -r '.job_id' "$TMP/up.json")

step "3. Poll the job before the worker runs"
curl -sf "$BASE/v1/library/jobs/$JOB" -H "$AUTH" | jq .

step "4. Run the worker (ingest happens outside the request)"
python3 -m app.jobs.ingest_worker --once

step "5. Poll the job again"
curl -sf "$BASE/v1/library/jobs/$JOB" -H "$AUTH" | jq .

step "6. The document is ready, with its quality block"
curl -sf "$BASE/v1/library/documents/$DOC" -H "$AUTH" | jq '{status, page_count, quality}'

step "7. Read page 2 back"
curl -sf "$BASE/v1/library/documents/$DOC/pages/2" -H "$AUTH" \
  | jq '{page_number, page_label, method, mean_confidence, chars: (.raw_text|length), text: .raw_text[0:120]}'

step "8. Upload the same bytes again as a second student (dedupe)"
EMAIL2="second$(date +%s)@example.com"
cat > "$TMP/s2.json" <<JSON
{"email":"$EMAIL2","password":"correct-horse-battery","display_name":"محمود","locale":"ar"}
JSON
curl -sf -X POST "$BASE/v1/auth/signup" -H 'content-type: application/json' \
  --data @"$TMP/s2.json" > "$TMP/auth2.json"
TOKEN2=$(jq -r '.tokens.access_token' "$TMP/auth2.json")
AUTH2="Authorization: Bearer $TOKEN2"
curl -sf -X PUT "$BASE/v1/me/academic-profile" -H "$AUTH2" \
  -H 'content-type: application/json' --data @"$TMP/p.json" > /dev/null
curl -s -X POST "$BASE/v1/library/documents" -H "$AUTH2" \
  -F "file=@$PDF;type=application/pdf" -o "$TMP/up2.json" -w 'HTTP %{http_code}\n'
jq '{deduplicated, status, page_count, job_id, message}' "$TMP/up2.json"
