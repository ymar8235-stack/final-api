#!/usr/bin/env bash
# Wake the service before anyone is given the link.
#
# The service sleeps when idle, and the first request after that takes tens of
# seconds while the browser shows a white page. Nobody who opens a link and sees
# white thinks "cold start" - they think the app is broken. Run this fifteen
# minutes before the link goes out, and again five minutes before if the room is
# quiet.
#
#   scripts/warm.sh                       # against the live service
#   scripts/warm.sh http://localhost:8000 # anywhere else
set -uo pipefail

BASE="${1:-https://final-api-otnu.onrender.com}"
PATHS=(/health / /main.dart.js /v1/me/stats)

start=$(date +%s)
for path in "${PATHS[@]}"; do
  # /v1/me/stats answers 401 without a token, and a 401 is a warm server: the
  # question here is whether the process is up, not whether it will let us in.
  code=$(curl -s -o /dev/null -m 120 -w '%{http_code}' "$BASE$path" || echo 000)
  echo "$(date +%H:%M:%S) $path -> $code"
  if [ "$code" = "000" ]; then
    echo "no answer from $BASE$path - the instance is not up yet" >&2
    exit 1
  fi
done
echo "warm in $(( $(date +%s) - start ))s"

# Second pass: the first request pays the start, the rest should be quick, and if
# this one is also slow the instance is not warm - it is thrashing.
start=$(date +%s)
for path in "${PATHS[@]}"; do
  curl -s -o /dev/null -m 120 "$BASE$path" || true
done
echo "second pass in $(( $(date +%s) - start ))s"
