"""The CI guard that keeps the service key out of student-facing code."""

from __future__ import annotations

import subprocess
import sys


def test_service_key_appears_only_in_the_jobs_folder():
    result = subprocess.run(
        [sys.executable, "-m", "scripts.check_service_key_usage"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "ok:" in result.stdout
