"""Accounts: password hashing and the signed-cookie session.

Sessions are stored entirely in a cookie signed with SECRET_KEY (Starlette's
SessionMiddleware), so any web replica can verify them without shared state.
"""

from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import User

_hasher = PasswordHasher()

# Verified against when the email is unknown, so a login attempt takes about the
# same time whether or not the account exists.
_DUMMY_HASH = _hasher.hash("opencloset-dummy-password")

MIN_PASSWORD_LENGTH = 8


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def normalize_email(email: str) -> str:
    return email.strip().lower()


class LoginRequired(Exception):
    """Raised by current_user; turned into a redirect to /login by the app."""


def log_in(request: Request, user: User) -> None:
    request.session.clear()
    request.session["uid"] = user.user_id


def log_out(request: Request) -> None:
    request.session.clear()


def current_user(
    request: Request, db: Annotated[Session, Depends(get_session)]
) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if isinstance(uid, int) else None
    if user is None:
        request.session.clear()
        raise LoginRequired
    return user


CurrentUser = Annotated[User, Depends(current_user)]
DB = Annotated[Session, Depends(get_session)]
