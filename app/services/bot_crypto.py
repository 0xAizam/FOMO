"""Encryption of user-supplied Telegram bot tokens (never stored or logged in clear).

Tokens are encrypted with Fernet (AES-128-CBC + HMAC). The key comes from ``BOT_ENCRYPTION_KEY`` or, if unset,
from a local key file ``.runtime/bot_secret.key`` that is created on first use (owner-only permissions where the OS
supports them). The key is never in the database or the repository: a copy of the database alone cannot reveal a token.
Losing the key means the stored tokens cannot be read; they must be added again.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,60}$")
DEFAULT_KEY_FILE = Path(".runtime") / "bot_secret.key"


class CryptoError(RuntimeError):
    pass


def _from_settings() -> str | None:
    """BOT_ENCRYPTION_KEY set in .env (pydantic reads .env without exporting it to os.environ)."""
    try:
        from app.config.settings import get_settings

        return get_settings().bot_encryption_key
    except Exception:
        return None


def _key(explicit: str | None = None, key_file: Path | None = None) -> bytes:
    value = (explicit or os.environ.get("BOT_ENCRYPTION_KEY") or _from_settings() or "").strip()
    if value:
        return value.encode()
    path = key_file or DEFAULT_KEY_FILE
    if path.exists():
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    path.write_bytes(key)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return key


def _fernet(explicit: str | None, key_file: Path | None) -> Fernet:
    try:
        return Fernet(_key(explicit, key_file))
    except ValueError as exc:
        raise CryptoError("BOT_ENCRYPTION_KEY is not a valid Fernet key (generate one with Fernet.generate_key()).") from exc


def valid_token_format(token: str) -> bool:
    return bool(TOKEN_RE.match((token or "").strip()))


def encrypt_token(token: str, key: str | None = None, key_file: Path | None = None) -> str:
    return _fernet(key, key_file).encrypt(token.strip().encode()).decode()


def decrypt_token(blob: str, key: str | None = None, key_file: Path | None = None) -> str:
    try:
        return _fernet(key, key_file).decrypt(blob.encode()).decode()
    except InvalidToken as exc:
        raise CryptoError("Stored token cannot be decrypted (the encryption key changed). Add the bot again.") from exc


def fingerprint(token: str) -> str:
    """One-way identifier used only to detect the same bot being added twice."""
    return hashlib.sha256(token.strip().encode()).hexdigest()


def public_bot_id(token: str) -> str:
    """The numeric part before ':' is the bot's public id, not a secret."""
    return token.split(":", 1)[0]
