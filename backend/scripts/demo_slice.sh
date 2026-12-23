#!/usr/bin/env bash
# Walks the vertical slice against a running API, the way the app would.
# Usage: ./scripts/demo_slice.sh [base_url]
set -euo pipefail

BASE="${1:-http://127.0.0.1:8011}"
EMAIL="ahmed$(date +%s)@example.com"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

step "1. Health"
curl -sf "$BASE/health" | jq .

step "2. Sign up (Arabic display name, ar locale)"
cat > "$TMP/signup.json" <<'JSON'
{"email":"__EMAIL__","password":"correct-horse-battery","display_name":"أحمد عمار","locale":"ar"}
JSON
sed -i "s/__EMAIL__/$EMAIL/" "$TMP/signup.json"
curl -sf -X POST "$BASE/v1/auth/signup" -H 'content-type: application/json' \
  --data @"$TMP/signup.json" > "$TMP/auth.json"
jq '{user: .user, access_token_prefix: (.tokens.access_token[0:24] + "...")}' "$TMP/auth.json"
TOKEN=$(jq -r '.tokens.access_token' "$TMP/auth.json")
AUTH="Authorization: Bearer $TOKEN"

step "3. Browse the catalogue: universities in Egypt"
curl -sf "$BASE/v1/catalog/universities?country=EG" | jq -r '.[] | "\(.slug)\t\(.name_ar)"'
UNI=$(curl -sf "$BASE/v1/catalog/universities?country=EG" | jq -r '.[] | select(.slug=="cairo-university") | .id')

step "4. Faculties at Cairo University"
curl -sf "$BASE/v1/catalog/universities/$UNI/faculties" | jq -r '.[] | "\(.slug)\t\(.name_ar)"'
FAC=$(curl -sf "$BASE/v1/catalog/universities/$UNI/faculties" | jq -r '.[] | select(.slug=="engineering") | .id')

step "5. Departments in the Faculty of Engineering"
curl -sf "$BASE/v1/catalog/faculties/$FAC/departments" | jq -r '.[] | "\(.slug)\t\(.name_ar)"'
DEP=$(curl -sf "$BASE/v1/catalog/faculties/$FAC/departments" | jq -r '.[] | select(.slug=="computer-engineering") | .id')

step "6. Programmes in that department (note level_kind and duration)"
curl -sf "$BASE/v1/catalog/departments/$DEP/programmes" | jq .

step "7. Create the academic profile"
cat > "$TMP/profile.json" <<'JSON'
{
  "country_code": "EG",
  "university_slug": "cairo-university",
  "faculty_slug": "engineering",
  "department_slug": "computer-engineering",
  "programme_slug": "computer-engineering",
  "current_level": 2,
  "current_term_index": 1,
  "academic_year": "2026/2027",
  "credit_hours_completed": 34,
  "goal_kind": "gpa_target",
  "goal": "أرفع المعدل التراكمي فوق 3.5",
  "target_gpa": 3.5
}
JSON
curl -sf -X PUT "$BASE/v1/me/academic-profile" -H "$AUTH" \
  -H 'content-type: application/json' --data @"$TMP/profile.json" > "$TMP/prof.json"
jq '{university_id, programme_id, curriculum_id, current_level, current_term_index, credit_hours_required, goal, needs_catalog_review}' "$TMP/prof.json"

step "8. Add a subject"
cat > "$TMP/subject.json" <<'JSON'
{
  "title_ar": "هياكل البيانات",
  "title_en": "Data Structures",
  "code": "CS201",
  "credit_hours": 3,
  "instructor": "د. منى حسن",
  "color_hex": "#2F6FED"
}
JSON
curl -sf -X POST "$BASE/v1/me/subjects" -H "$AUTH" \
  -H 'content-type: application/json' --data @"$TMP/subject.json" > "$TMP/subj.json"
jq '{id, title_ar, code, credit_hours, level, term_index, academic_year, status}' "$TMP/subj.json"
SUBJ=$(jq -r '.id' "$TMP/subj.json")

step "9. Add its lecture time (Saturday 09:00, ISO weekday 6)"
cat > "$TMP/session.json" <<'JSON'
{"kind":"lecture","weekday":6,"starts_at":"09:00:00","ends_at":"10:30:00","location":"مبنى الحاسبات - قاعة 3"}
JSON
curl -sf -X POST "$BASE/v1/me/subjects/$SUBJ/sessions" -H "$AUTH" \
  -H 'content-type: application/json' --data @"$TMP/session.json" | jq .

step "10. Add its midterm"
cat > "$TMP/assess.json" <<'JSON'
{"kind":"midterm","due_at":"2026-11-15T09:00:00+02:00","weight_pct":30,"location":"قاعة 3"}
JSON
curl -sf -X POST "$BASE/v1/me/subjects/$SUBJ/assessments" -H "$AUTH" \
  -H 'content-type: application/json' --data @"$TMP/assess.json" | jq .

step "11. Read the subjects back"
curl -sf "$BASE/v1/me/subjects" -H "$AUTH" | jq '[.[] | {title_ar, credit_hours, sessions: (.sessions|length), assessments: (.assessments|length)}]'

step "12. Upload is honestly 501, with the planned flow in the body"
curl -s -X POST "$BASE/v1/library/documents" -H "$AUTH" -w '\nHTTP %{http_code}\n' | jq -R . 2>/dev/null || true
curl -s -X POST "$BASE/v1/library/documents" -H "$AUTH" -o "$TMP/501.json" -w 'status=%{http_code}\n'
jq '.error | {code, message, planned: .details.planned_flow}' "$TMP/501.json"
