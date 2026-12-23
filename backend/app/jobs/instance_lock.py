"""One heavy job at a time on a single instance.

The free instance has 512 MB. An ingest through Tesseract and a booklet render
through headless Chrome each fit alone and do not fit together. The failure is
not an exception: the kernel kills a process, Render reports the container
exiting with status 137, and the job dies without saying why.

`SKIP LOCKED` protects a row. It does not protect the instance, because the
ingest worker and the booklet worker claim from different tables and would
happily run at the same moment. One Postgres advisory lock, held for the
duration of a single job, serialises them across processes with no shared
memory and no coordination beyond the database they already share: whoever
holds it runs, the other waits its turn.

If a process is killed while holding the lock, its connection dies and Postgres
releases the lock by itself, so a crashed job cannot wedge the queue.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text

from app.core.db import get_engine

# Any constant works. It only has to be the same number in every worker process.
LOCK_KEY = 4_912_017_331


@contextmanager
def one_job_at_a_time() -> Iterator[None]:
    """Block until no other heavy job is running, then hold the lock for this one."""
    with get_engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": LOCK_KEY})
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
