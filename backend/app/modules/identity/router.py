from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.db import get_db
from app.modules.identity import service
from app.modules.identity.models import User
from app.modules.identity.schemas import (
    AuthResult,
    LoginRequest,
    RefreshRequest,
    SignupRequest,
    TokenPair,
    UserOut,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/signup", response_model=AuthResult, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, db: Session = Depends(get_db)) -> AuthResult:
    user, tokens = service.signup(db, payload)
    return AuthResult(user=UserOut.model_validate(user), tokens=tokens)


@router.post("/login", response_model=AuthResult)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> AuthResult:
    user, tokens = service.login(db, payload)
    return AuthResult(user=UserOut.model_validate(user), tokens=tokens)


@router.post("/refresh", response_model=TokenPair)
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)) -> TokenPair:
    return service.refresh(db, payload.refresh_token)


me_router = APIRouter(prefix="/me", tags=["me"])


@me_router.get("", response_model=UserOut)
def read_me(user: User = Depends(current_user)) -> UserOut:
    return UserOut.model_validate(user)
