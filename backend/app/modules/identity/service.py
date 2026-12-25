from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, Unauthorized
from app.core.security import (
    create_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)
from app.modules.identity.models import RefreshToken, User
from app.modules.identity.schemas import LoginRequest, SignupRequest, TokenPair

settings = get_settings()


def _issue_tokens(db: Session, user: User) -> TokenPair:
    raw, hashed = new_refresh_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hashed,
            expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_ttl_days),
        )
    )
    return TokenPair(
        access_token=create_access_token(str(user.id)),
        refresh_token=raw,
        expires_in=settings.access_token_ttl_minutes * 60,
    )


def signup(db: Session, payload: SignupRequest) -> tuple[User, TokenPair]:
    email = payload.email.lower().strip()
    exists = db.scalar(select(User.id).where(func.lower(User.email) == email))
    if exists:
        raise Conflict("فيه حساب بالإيميل ده بالفعل. جرّب تسجيل الدخول بدل ما تعمل حساب جديد.")

    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        locale=payload.locale,
    )
    db.add(user)
    db.flush()
    tokens = _issue_tokens(db, user)
    db.commit()
    db.refresh(user)
    return user, tokens


def login(db: Session, payload: LoginRequest) -> tuple[User, TokenPair]:
    email = payload.email.lower().strip()
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    # Same error for unknown email and wrong password: do not leak which.
    if user is None or not verify_password(payload.password, user.password_hash):
        raise Unauthorized("الإيميل أو كلمة المرور مش مظبوطين.")
    if not user.is_active:
        raise Unauthorized("الحساب ده متوقف. كلّم الدعم.")
    tokens = _issue_tokens(db, user)
    db.commit()
    return user, tokens


def refresh(db: Session, raw_token: str) -> TokenPair:
    token_hash = hash_refresh_token(raw_token)
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    now = datetime.now(timezone.utc)
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        raise Unauthorized("الجلسة خلصت. سجّل الدخول تاني.")
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise Unauthorized("الجلسة خلصت. سجّل الدخول تاني.")
    # Rotate: the old token dies with this call.
    row.revoked_at = now
    tokens = _issue_tokens(db, user)
    db.commit()
    return tokens


def get_user(db: Session, user_id: uuid.UUID) -> User | None:
    return db.get(User, user_id)
