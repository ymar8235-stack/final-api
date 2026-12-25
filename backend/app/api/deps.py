"""Request dependencies shared by every module."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.core.db import get_db, student_session
from app.core.errors import Unauthorized
from app.core.security import decode_token
from app.modules.identity.models import User


def current_claims(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """The verified claims of the caller.

    Shaped like a Supabase JWT payload so the same database policies work
    whether the token was issued by modules/identity or by Supabase Auth.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise Unauthorized("محتاج تسجّل الدخول الأول.")
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = decode_token(token)
    except Exception as exc:  # noqa: BLE001 - every decode failure is the same 401
        raise Unauthorized("الجلسة مش صالحة. سجّل الدخول تاني.") from exc
    if payload.get("typ") != "access":
        raise Unauthorized("الجلسة مش صالحة. سجّل الدخول تاني.")
    try:
        sub = str(uuid.UUID(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise Unauthorized("الجلسة مش صالحة. سجّل الدخول تاني.") from exc
    return {"sub": sub, "role": "authenticated", "aud": "authenticated"}


def student_db(claims: dict[str, Any] = Depends(current_claims)) -> Iterator[Session]:
    """RLS-bound session for student-scoped work."""
    with student_session(claims) as session:
        yield session


def current_user(claims: dict[str, Any] = Depends(current_claims), db: Session = Depends(get_db)) -> User:
    """Resolve the caller's account row.

    Deliberately on the privileged session: this is the lookup that establishes
    who the caller is, and it must not depend on a policy to answer. It reads a
    single row by primary key taken from a signed token, never from the request.
    """
    user = db.get(User, uuid.UUID(claims["sub"]))
    if user is None or not user.is_active:
        raise Unauthorized("الجلسة مش صالحة. سجّل الدخول تاني.")
    return user
