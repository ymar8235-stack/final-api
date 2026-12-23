"""Fail CI if a service-role key appears outside app/jobs/.

The careless break, in the security review's words: a new route takes a file id
from the request and reaches for the service-role key to get past permissions.
That key ignores RLS, so any student edits a number in the URL and reads
someone else's file, and nothing in the UI complains.

The structural answer is the single door (app/access/door.py) plus this check.
A grep is a blunt instrument and that is the point: it does not depend on a
reviewer noticing.

Run: python -m scripts.check_service_key_usage
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ALLOWED_DIR = REPO_ROOT / "app" / "jobs"
SCAN_SUFFIXES = {".py", ".sql", ".yml", ".yaml", ".toml", ".sh", ".env"}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "node_modules"}

# Every spelling we might plausibly type. Covers the env var, the JWT role name
# and the Supabase client option.
PATTERNS = [
    re.compile(r"SERVICE_ROLE", re.IGNORECASE),
    re.compile(r"service[_-]role", re.IGNORECASE),
    re.compile(r"BYPASSRLS", re.IGNORECASE),
    re.compile(r"supabase[_-]?key", re.IGNORECASE),
]


def iter_files(root: Path):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in SCAN_SUFFIXES or path.name in {".env.example"}:
            yield path


def main() -> int:
    violations: list[str] = []
    for path in iter_files(REPO_ROOT):
        if ALLOWED_DIR in path.parents:
            continue
        # This script names the patterns it looks for.
        if path.resolve() == Path(__file__).resolve():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if any(p.search(line) for p in PATTERNS):
                rel = path.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: {line.strip()[:100]}")

    if violations:
        print("Service-role key or BYPASSRLS reference outside app/jobs/:", file=sys.stderr)
        for v in violations:
            print(f"  {v}", file=sys.stderr)
        print(
            "\nStudent-facing code must use the RLS-bound session "
            "(app.api.deps.student_db) and app.access.door, never a service key.",
            file=sys.stderr,
        )
        return 1

    print("ok: no service-role key outside app/jobs/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
