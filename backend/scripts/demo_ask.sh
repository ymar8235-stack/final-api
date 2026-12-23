#!/usr/bin/env bash
# The morning demo: upload a book, ask a question, get the page and the quote.
set -euo pipefail
BASE="${1:-http://127.0.0.1:8011}"
PDF="${2:-tests/fixtures/arabic_notes.pdf}"
EMAIL="ask$(date +%s)@example.com"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

step "1. Sign up and set the academic profile"
cat > "$TMP/s.json" <<JSON
{"email":"$EMAIL","password":"correct-horse-battery","display_name":"أحمد","locale":"ar"}
JSON
curl -sf -X POST "$BASE/v1/auth/signup" -H 'content-type: application/json' \
  --data @"$TMP/s.json" > "$TMP/a.json"
AUTH="Authorization: Bearer $(jq -r '.tokens.access_token' "$TMP/a.json")"
cat > "$TMP/p.json" <<'JSON'
{"university_slug":"cairo-university","faculty_slug":"engineering",
 "department_slug":"computer-engineering","current_level":1,"current_term_index":1}
JSON
curl -sf -X PUT "$BASE/v1/me/academic-profile" -H "$AUTH" \
  -H 'content-type: application/json' --data @"$TMP/p.json" > /dev/null

step "2. Upload the notes"
curl -s -X POST "$BASE/v1/library/documents" -H "$AUTH" \
  -F "file=@$PDF;type=application/pdf" -F "kind=lecture_notes" \
  -F "title=مذكرة الفيزياء" -o "$TMP/up.json" -w 'HTTP %{http_code}\n'
DOC=$(jq -r '.document_id' "$TMP/up.json")

step "3. Ingest worker"
python3 -m app.jobs.ingest_worker --once

step "4. Ask: إيه تعريف شدة التيار الكهربائي؟"
cat > "$TMP/q.json" <<'JSON'
{"question":"إيه تعريف شدة التيار الكهربائي؟"}
JSON
curl -sf -X POST "$BASE/v1/study/ask" -H "$AUTH" -H 'content-type: application/json' \
  --data @"$TMP/q.json" -o "$TMP/a1.json"
jq '{status, intent, message, page_rule,
     citations: [.citations[] | {display_page, page_source, file_page, heading, quote: .quote[0:70]}],
     conversation_id}' "$TMP/a1.json"
CONV=$(jq -r '.conversation_id' "$TMP/a1.json")

step "5. Follow-up in the same conversation: وبعدين؟"
cat > "$TMP/q2.json" <<JSON
{"question":"وبعدين؟","conversation_id":"$CONV"}
JSON
curl -sf -X POST "$BASE/v1/study/ask" -H "$AUTH" -H 'content-type: application/json' \
  --data @"$TMP/q2.json" | jq '{status, intent, message, refusal_reason: (.refusal.reason // null)}'

step "6. Ask something the book does not cover"
cat > "$TMP/q3.json" <<'JSON'
{"question":"ما هي عاصمة فرنسا؟"}
JSON
curl -sf -X POST "$BASE/v1/study/ask" -H "$AUTH" -H 'content-type: application/json' \
  --data @"$TMP/q3.json" -w '\nHTTP %{http_code}\n' -o "$TMP/a3.json"
jq '{status, message, refusal, citations}' "$TMP/a3.json"
