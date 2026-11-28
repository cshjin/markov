import hashlib
import json
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Lock
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem
from markov.models import Credential, User

_passwords = PasswordHasher()
_dummy_hash = _passwords.hash(secrets.token_urlsafe(32))


def sha256(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def canonical_hash(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def password_hash(password: str) -> str:
    return _passwords.hash(password)


def verify_password(password: str, hashed: str | None) -> bool:
    try:
        return _passwords.verify(hashed or _dummy_hash, password) and hashed is not None
    except (VerificationError, InvalidHashError):
        return False


def issue_credential(
    db: Session,
    user_id: str,
    kind: str,
    name: str,
    ttl: int,
    runner_id: str | None = None,
    *,
    device_login: bool = False,
) -> tuple[str, Credential]:
    token = "mk_" + secrets.token_urlsafe(36)
    credential = persist(
        db,
        Credential(
            token_hash=sha256(token),
            user_id=user_id,
            kind=kind,
            name=name,
            runner_id=runner_id,
            device_login=device_login,
            expires_at=time.time() + ttl,
        ),
    )
    return token, credential


@dataclass(frozen=True)
class Principal:
    user: User
    credential: Credential


def authenticate(db: Session, token: str | None, *, runner: bool = False) -> Principal:
    if not token or len(token) > 200:
        raise Problem(401, "UNAUTHORIZED", "Sign in to continue.")
    cred = db.scalar(select(Credential).where(Credential.token_hash == sha256(token)))
    if not cred or cred.revoked_at or cred.expires_at <= time.time():
        raise Problem(
            401, "UNAUTHORIZED", "Your session has expired or was revoked. Sign in again."
        )
    if (cred.kind == "runner") != runner:
        raise Problem(403, "FORBIDDEN", "This credential cannot be used for this operation.")
    user = db.get(User, cred.user_id)
    if not user or not user.active:
        raise Problem(401, "UNAUTHORIZED", "This account is inactive.")
    return Principal(user, cred)


class RateLimiter:
    """Bounded per-process limiter for the local profile; proxy limits complement it."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str, limit: int = 15, seconds: int = 60) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._buckets) > 10000:
                self._buckets = defaultdict(
                    deque,
                    {k: v for k, v in self._buckets.items() if v and v[-1] > now - seconds},
                )
            bucket = self._buckets[key]
            while bucket and bucket[0] <= now - seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                raise Problem(
                    429, "RATE_LIMITED", "Too many attempts. Please try again in a minute."
                )
            bucket.append(now)
