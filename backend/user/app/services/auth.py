"""Password hashing, bearer sessions, and role dependencies."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.auth_session import AuthSession
from user.app.models.user import User

PASSWORD_ITERATIONS = 310_000
SESSION_HOURS = 12
ALLOWED_ROLES = {"viewer", "scheduler", "approver"}
POSITION_ROLES = {"동대장": "approver", "상근예비역": "scheduler", "감사실": "viewer"}
bearer_scheme = HTTPBearer(auto_error=False)
_password_hasher = PasswordHasher()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, encoded: str) -> bool:
    if encoded.startswith("$argon2"):
        try:
            return _password_hasher.verify(encoded, password)
        except (InvalidHashError, VerificationError, VerifyMismatchError):
            return False
    try:
        algorithm, iteration_text, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iteration_text)
        if not 100_000 <= iterations <= 2_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return secrets.compare_digest(actual, expected)


def issue_session(
    db: Session, user: User, now: datetime | None = None
) -> tuple[str, datetime]:
    issued_at = now or _now()
    token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    expires_at = issued_at + timedelta(hours=SESSION_HOURS)
    db.add(AuthSession(
        token_hash=token_hash,
        user_id=user.id,
        created_at=issued_at,
        expires_at=expires_at,
    ))
    db.flush()
    return token, expires_at


def resolve_session(
    db: Session, token: str, now: datetime | None = None
) -> User | None:
    token_hash = hashlib.sha256(token.encode("ascii", errors="ignore")).hexdigest()
    session = db.get(AuthSession, token_hash)
    current_time = now or _now()
    if session is None or session.revoked_at is not None or session.expires_at <= current_time:
        return None
    user = db.get(User, session.user_id)
    if user is not None and not user.is_active:
        return None
    return user


def _unauthenticated_user() -> User:
    # Temporary development fallback: anonymous API calls act as an approver.
    return User(
        username="unauthenticated",
        password_hash="",
        role="approver",
        is_active=True,
        unit_code="",
        position="",
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is not None and credentials.scheme.lower() == "bearer":
        user = resolve_session(db, credentials.credentials)
        if user is not None:
            return user
    return _unauthenticated_user()


def require_roles(*roles: str) -> Callable[..., User]:
    # Temporary development mode: all role-guarded routes are public.
    def dependency() -> User:
        return _unauthenticated_user()

    return dependency


def require_authenticated_roles(*roles: str) -> Callable[..., User]:
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.username == "unauthenticated":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="인증이 필요합니다.")
        if not user.is_active or user.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 작업을 수행할 권한이 없습니다.")
        return user

    return dependency


require_viewer = require_roles("viewer", "scheduler", "approver")
require_scheduler = require_roles("scheduler", "approver")
require_approver = require_roles("approver")
require_authenticated_scheduler = require_authenticated_roles("scheduler", "approver")


def seed_dev_account(db: Session) -> None:
    """개발용 시드 계정 (부대코드/아이디/비밀번호 모두 1234). SEED_DEV_ACCOUNT=0 이면 건너뜀."""
    if os.getenv("SEED_DEV_ACCOUNT", "1") != "1":
        return
    if db.scalar(select(User).where(User.username == "1234")) is not None:
        return
    db.add(User(
        username="1234",
        password_hash=hash_password("1234"),
        role=POSITION_ROLES["동대장"],
        unit_code="1234",
        position="동대장",
        service_number="1234",
        is_active=True,
    ))
    db.commit()
