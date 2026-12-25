#!/usr/bin/env bash
# Publish a Flutter web build as the app served at /app on the API service.
#
#   scripts/publish_web.sh ../apps/mobile/build/web
#
# One command, because the alternative is remembering four steps under time
# pressure: copy the bundle, drop the old one entirely (a stale main.dart.js
# beside a new index.html is a blank screen nobody can explain), commit, push.
# The deploy itself is the service's Manual Deploy, and `/version` is what
# confirms it - never the dashboard page.
set -euo pipefail

BUILD_DIR="${1:-}"
if [ -z "$BUILD_DIR" ] || [ ! -f "$BUILD_DIR/index.html" ]; then
  echo "usage: $0 <flutter-build-web-dir>   (must contain index.html)" >&2
  exit 2
fi

HERE="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="$HERE/app/web"

rm -rf "$TARGET"
mkdir -p "$TARGET"
cp -R "$BUILD_DIR"/. "$TARGET"/

# Flutter names its entry point; without it the mount serves an empty directory.
if [ ! -f "$TARGET/index.html" ]; then
  echo "the build has no index.html - refusing to publish an empty app" >&2
  exit 1
fi

cd "$HERE"
git add -A app/web
git -c user.email=ops@final-app.dev -c user.name="Final ops" \
  commit -q -m "web: publish the Flutter bundle

$(find app/web -type f | wc -l | tr -d ' ') files, $(du -sh app/web | cut -f1). Served at /app by the API service." || echo "nothing changed"
git -c credential.helper='!f(){ echo "username=x-access-token"; echo "password=$(cat /tmp/gh_token)"; }; f' \
  push -q https://github.com/ymar8235-stack/final-api.git HEAD:main
echo "pushed $(git rev-parse --short HEAD) - deploy it with Manual Deploy, then confirm /version"
