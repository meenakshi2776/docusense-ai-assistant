"""Passwords, login sessions, CSRF, credential encryption and rate limiting."""
import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db, utcnow
from .models import LoginSession, User

COOKIE = "docusense_session"
SESSION_DAYS = 14
_hasher = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)
_DUMMY = _hasher.hash("timing-equaliser")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored: str | None, password: str) -> bool:
    """Always does one hash check, so a missing account takes as long as a wrong password."""
    try:
        return _hasher.verify(stored or _DUMMY, password) and stored is not None
    except (Argon2Error, InvalidHashError):
        return False


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def keyed_digest(value: str) -> str:
    return hmac.new(get_settings().secret_key.encode(), value.encode(), hashlib.sha256).hexdigest()


def _fernet() -> Fernet:
    key = hashlib.sha256(b"credentials:" + get_settings().secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def start_session(db: Session, user: User) -> tuple[str, LoginSession]:
    token = secrets.token_urlsafe(32)
    row = LoginSession(
        token_hash=digest(token), user_id=user.id, csrf_token=secrets.token_urlsafe(24),
        expires_at=utcnow() + timedelta(days=SESSION_DAYS),
    )
    db.add(row)
    db.commit()
    return token, row


def set_cookie(response, token: str) -> None:
    response.set_cookie(
        COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
        secure=get_settings().production, path="/",
    )


def current_session(request: Request, db: Session = Depends(get_db)) -> LoginSession | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    row = db.get(LoginSession, digest(token))
    now = utcnow()
    if row is None or row.expires_at < now or (row.user.expires_at and row.user.expires_at < now):
        return None
    return row


def api_user(request: Request, session: LoginSession | None = Depends(current_session)) -> User:
    """Authenticated user for the JSON API. State-changing calls must carry the CSRF token."""
    if session is None:
        raise HTTPException(401, "Please sign in again.")
    if request.method not in ("GET", "HEAD"):
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent, session.csrf_token):
            raise HTTPException(403, "This page is out of date. Reload it and try again.")
    return session.user


class RateLimiter:
    """Sliding-window limiter held in memory: enough for the single-process deployment used here."""

    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, seconds: int) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 20_000:
                self._hits.clear()
            hits = self._hits[key]
            while hits and hits[0] < now - seconds:
                hits.popleft()
            if len(hits) >= limit:
                raise HTTPException(429, "Too many attempts. Please wait a few minutes and try again.")
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
