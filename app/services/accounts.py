"""User accounts: password hashing, login with lockout, session / API tokens, audit log.

* passwords are hashed with scrypt (stdlib) and a random salt; comparison is constant time;
* sessions and API keys are random 256-bit secrets shown ONCE; only their SHA-256 is stored;
* 5 wrong passwords lock the account for 15 minutes; unknown users and wrong passwords give the same answer;
* roles: ``admin`` (manage users, sees every tenant) and ``user`` (own bots only). The local owner
  (loopback / ``API_AUTH_KEYS``) is a role above both and is not an account.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import AuditLog, AuthToken, User

ROLES = ("user", "admin")
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
MIN_PASSWORD = 10
MAX_FAILED = 5
LOCK_MINUTES = 15
SESSION_DAYS = 7
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


class AccountError(ValueError):
    """A refused request; the message is safe to show to the caller."""


class LoginError(AccountError):
    pass


def _aware(value: datetime | None) -> datetime | None:
    return value if value is None or value.tzinfo else value.replace(tzinfo=UTC)


# ------------------------------------------------------------------ passwords

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    n, r, p = _SCRYPT["n"], _SCRYPT["r"], _SCRYPT["p"]
    return f"scrypt${n}${r}${p}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def check_password_policy(username: str, password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"password must be at least {MIN_PASSWORD} characters")
    if len(password) > 200:
        raise AccountError("password is too long")
    if password.lower() == username.lower() or password.lower() in {"password123", "1234567890", "qwertyuiop"}:
        raise AccountError("password is too easy to guess")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ------------------------------------------------------------------ users

def user_dict(user: User) -> dict[str, Any]:
    return {"id": user.id, "username": user.username, "role": user.role, "plan": user.plan, "disabled": bool(user.disabled),
            "locked_until": _aware(user.locked_until), "created_at": _aware(user.created_at),
            "last_login_at": _aware(user.last_login_at)}


async def get_by_name(session: AsyncSession, username: str) -> User | None:
    return await session.scalar(select(User).where(User.username == (username or "").strip().lower()))


async def create_user(session: AsyncSession, username: str, password: str, role: str = "user") -> User:
    name = (username or "").strip().lower()
    if not USERNAME_RE.match(name):
        raise AccountError("username must be 3-32 characters: letters, digits, _ . -")
    if role not in ROLES:
        raise AccountError("role must be user or admin")
    check_password_policy(name, password)
    if await get_by_name(session, name):
        raise AccountError("that username is taken")
    user = User(username=name, password_hash=hash_password(password), role=role)
    session.add(user)
    await session.commit()
    return user


async def set_password(session: AsyncSession, user: User, password: str) -> None:
    check_password_policy(user.username, password)
    user.password_hash = hash_password(password)
    user.failed_logins, user.locked_until = 0, None
    await session.execute(delete(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "session"))
    await session.commit()


async def delete_user(session: AsyncSession, user: User) -> None:
    from app.database.models import Bot

    owned = (await session.scalars(select(Bot.id).where(Bot.owner_user_id == user.id))).all()
    if owned:
        raise AccountError(f"this user still owns {len(owned)} bot(s); delete or reassign them first")
    await session.execute(delete(AuthToken).where(AuthToken.user_id == user.id))
    await session.delete(user)
    await session.commit()


# ------------------------------------------------------------------ login and tokens

async def _issue(session: AsyncSession, user: User, kind: str, name: str | None, days: int | None) -> str:
    secret = ("fomo_" if kind == "api" else "sess_") + secrets.token_urlsafe(32)
    session.add(AuthToken(user_id=user.id, kind=kind, name=name, token_hash=hash_token(secret),
                          expires_at=datetime.now(UTC) + timedelta(days=days) if days else None))
    await session.commit()
    return secret


async def login(session: AsyncSession, username: str, password: str) -> tuple[str, User]:
    user = await get_by_name(session, username)
    now = datetime.now(UTC)
    generic = LoginError("wrong username or password")
    if user is None:
        verify_password(password, hash_password("x"))  # same work for unknown users (no timing oracle)
        raise generic
    if user.locked_until and _aware(user.locked_until) > now:
        raise LoginError("too many failed attempts: try again in a few minutes")
    if user.disabled or not verify_password(password, user.password_hash):
        if not user.disabled:
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILED:
                user.locked_until, user.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
            await session.commit()
        raise generic
    user.failed_logins, user.locked_until, user.last_login_at = 0, None, now
    token = await _issue(session, user, "session", "login", SESSION_DAYS)
    return token, user


async def create_api_token(session: AsyncSession, user: User, name: str, days: int | None = None) -> str:
    if not (name or "").strip() or len(name) > 80:
        raise AccountError("a token name is required (max 80 characters)")
    return await _issue(session, user, "api", name.strip(), days)


async def resolve_token(session: AsyncSession, token: str) -> tuple[User, AuthToken] | None:
    """The account behind a session / API token, or None (unknown, revoked, expired or disabled user)."""
    row = await session.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(token)))
    if row is None or row.revoked:
        return None
    now = datetime.now(UTC)
    if row.expires_at and _aware(row.expires_at) <= now:
        return None
    user = await session.get(User, row.user_id)
    if user is None or user.disabled:
        return None
    if row.last_used_at is None or now - _aware(row.last_used_at) > timedelta(minutes=5):
        row.last_used_at = now
        await session.commit()
    return user, row


async def revoke_token(session: AsyncSession, user: User, token_id: int) -> bool:
    row = await session.get(AuthToken, token_id)
    if row is None or row.user_id != user.id:
        return False
    row.revoked = True
    await session.commit()
    return True


def token_dict(row: AuthToken) -> dict[str, Any]:
    return {"id": row.id, "kind": row.kind, "name": row.name, "created_at": _aware(row.created_at),
            "expires_at": _aware(row.expires_at), "last_used_at": _aware(row.last_used_at), "revoked": bool(row.revoked)}


# ------------------------------------------------------------------ audit

async def audit(session: AsyncSession, actor: str, action: str, target: str | None = None, ip: str | None = None,
                detail: str | None = None) -> None:
    """Record who did what. Never pass secrets in ``detail``."""
    session.add(AuditLog(at=datetime.now(UTC), actor=actor[:40], action=action[:40], target=(target or None) and target[:120],
                         ip=(ip or None) and ip[:64], detail=(detail or None) and detail[:300]))
    await session.commit()
