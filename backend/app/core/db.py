"""Database engine and session plumbing.

Sync SQLAlchemy on purpose: every engineer can read it, and the API is I/O
bound on Postgres, not on Python. Async can be added per endpoint later without
touching the schema or the module boundaries.

The engine is created lazily so importing models (for migrations, or for the
OpenAPI schema) never requires a driver or a live connection.

Two kinds of session, and the difference is a security boundary
---------------------------------------------------------------
`get_db()` is the privileged session. It connects with the database user from
FINAL_DATABASE_URL, which on Supabase is `postgres`, a role that bypasses row
level security. The policies do not apply to it. It is for work that has no student identity:
signup, login, refresh, catalogue reads, seeding, migrations.

`get_student_db()` is the session for anything a signed-in student asks for. It
runs every request inside a transaction that first sets `request.jwt.claims`
and then `SET LOCAL role authenticated`. From that point the effective role is
`authenticated`, which neither owns the tables nor bypasses RLS, so the policies
in migration 0004 apply even though the connection was opened as `postgres`.

The rule that follows, and the one to hold in review: student data is only ever
read through `get_student_db`. If a student-scoped route takes `get_db`, the
policies are inert for it and the only thing standing between students is
whatever WHERE clause the author remembered to write.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Declarative base. All models live in their feature module, never here."""


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    # A write to a pooler that has already closed the socket must fail in seconds,
    # not wait on TCP for minutes. `pool_pre_ping` catches a dead connection
    # before it is handed out; `tcp_user_timeout` is what bounds the case it
    # cannot see - a connection that dies while a statement is being sent - and
    # a worker that waits forever on a socket is how a job goes silent with no
    # error anywhere.
    return create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        pool_pre_ping=True,
        echo=settings.db_echo,
        future=True,
        connect_args={
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 3,
            "tcp_user_timeout": 30_000,
        },
    )


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Iterator[Session]:
    """Privileged session. No student identity, RLS does not apply. See module docstring."""
    db = _session_factory()()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def student_session(claims: dict) -> Iterator[Session]:
    """A session whose transaction carries the student's identity.

    SET LOCAL only lives as long as the transaction, so the session is opened
    in an explicit transaction and every request gets a fresh, correctly scoped
    connection. A pooled connection cannot leak one student's identity into the
    next request, because the settings die with the transaction.

    `set_config(..., true)` is used rather than SET LOCAL because it accepts a
    bind parameter, so the claims JSON never gets interpolated into SQL.
    """
    session = _session_factory()()
    try:
        session.begin()
        session.execute(
            text("SELECT set_config('request.jwt.claims', :claims, true)"),
            {"claims": json.dumps(claims, separators=(",", ":"))},
        )
        # Older Supabase helpers read the flat claim setting.
        session.execute(
            text("SELECT set_config('request.jwt.claim.sub', :sub, true)"),
            {"sub": str(claims.get("sub", ""))},
        )
        session.execute(text("SET LOCAL role authenticated"))
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_student_db(claims: dict) -> Iterator[Session]:
    """FastAPI dependency. Must be used with current_claims, which supplies the identity."""
    with student_session(claims) as session:
        yield session
