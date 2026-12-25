"""A prompt edit must not make the library go dark.

`prompt_version` is a digest of every prompt body, so a one-line edit used to make
every stored chapter unreachable until the fill rewrote it: a quality improvement
turned into a library-wide outage, and the better the prompts got the more chapters
went dark. `stored()` now tries the exact version first and falls back to the newest
row for the key whatever version wrote it, and the row keeps the version that
produced it so staleness stays visible in the data.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from app.modules.library import booklet_books
from app.modules.library.models import BookletChapter
from final_engine import booklet_prompts, booklet_store
from tests.test_booklet_store import BRIEF, _chapter


def _row(db, blob_id, *, chapter_n=1, prompt_version="oldv", status="done", chapter=None):
    row = booklet_store.entry(
        chapter or _chapter(),
        blob_id=blob_id,
        chapter_n=chapter_n,
        quality_tier="standard",
        prompt_version=prompt_version,
        brief=BRIEF,
        render={"ok": True, "problems": []},
    )
    row = {k: v for k, v in row.items() if k != "key"}
    db.add(BookletChapter(**row))
    db.commit()


def _book(db):
    from tests.conftest import signup  # noqa: F401  (kept for symmetry with other tests)

    blob_id = db.execute(
        text(
            "INSERT INTO document_blobs (sha256, byte_size, mime_type, storage_key) "
            "VALUES (repeat('e', 64), 2048, 'application/pdf', 'prompt.pdf') RETURNING id"
        )
    ).scalar()
    db.commit()
    return blob_id


def test_a_chapter_written_by_an_older_prompt_is_still_served(client, db):
    blob_id = _book(db)
    _row(db, blob_id, prompt_version="oldv")

    chapter = booklet_books.stored(db, blob_id, 1, "standard")

    assert chapter["n"] == 1
    # the row keeps the version that produced it, so staleness is visible
    assert chapter["prompt_version"] == "oldv"


def test_the_exact_prompt_version_wins_over_an_older_row(client, db):
    blob_id = _book(db)
    _row(db, blob_id, prompt_version="oldv")
    _row(db, blob_id, prompt_version=booklet_prompts.PROMPT_VERSION, chapter=_chapter(title_ar="الجديد"))

    chapter = booklet_books.stored(db, blob_id, 1, "standard")

    assert chapter["prompt_version"] == booklet_prompts.PROMPT_VERSION
    assert chapter["title_ar"] == "الجديد"


def test_a_row_that_was_never_written_is_still_a_sentence(client, db):
    blob_id = _book(db)

    try:
        booklet_books.stored(db, blob_id, 7, "standard")
    except booklet_books.ChapterNotStored as exc:
        assert exc.chapter_n == 7
    else:  # pragma: no cover
        raise AssertionError("an empty store must still refuse by name")
