"""Telegram Mini App sign-in: verify the ``initData`` Telegram gives the page, check the person is on the access list, issue a session.

Verification follows Telegram's documented scheme: ``secret = HMAC_SHA256("WebAppData", bot_token)``, ``hash = HMAC_SHA256(secret, data_check_string)``.
The page can only get valid ``initData`` from Telegram itself, signed with the bot's token, and it expires (``MAX_AGE``).
Accounts created here always have the plain ``user`` role (never admin), a random password nobody knows, and a short session.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.services import accounts
from app.services.smart_money import load_snapshot

MAX_AGE = 24 * 3600
SESSION_DAYS = 1
CHATS_KEY = "telegram_chats"


class WebAppError(Exception):
    pass


def verify_init_data(init_data: str, bot_token: str, now: float | None = None, max_age: int = MAX_AGE) -> dict[str, Any]:
    """The signed Telegram user data, or WebAppError. Never trusts anything that is not covered by the signature."""
    if not init_data or not bot_token or len(init_data) > 4096:
        raise WebAppError("missing Telegram data")
    fields = dict(parse_qsl(init_data, keep_blank_values=True))
    received = fields.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not received or not hmac.compare_digest(expected, received):
        raise WebAppError("the Telegram signature is not valid")
    try:
        age = (now or time.time()) - int(fields.get("auth_date", "0"))
    except ValueError as exc:
        raise WebAppError("bad auth_date") from exc
    if age > max_age or age < -300:
        raise WebAppError("the Telegram data has expired: reopen the app from the bot")
    try:
        user = json.loads(fields.get("user", ""))
        int(user["id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise WebAppError("no Telegram user in the data") from exc
    return user


def _norm(value: Any) -> str:
    return str(value or "").strip().lstrip("@").lower()


async def is_on_access_list(session: AsyncSession, settings: Settings, user: dict[str, Any]) -> bool:
    """Same rule as the bot: the owner chat, TELEGRAM_ALLOWED_USERS and the users added with the admin buttons."""
    stored, _ = await load_snapshot(session, CHATS_KEY)
    dynamic = {_norm(u) for u in (stored or {}).get("users", [])} if isinstance(stored, dict) else set()
    static = {_norm(u) for u in settings.telegram_allowed_users.split(",") if u.strip()}
    everyone = static | dynamic
    owner = (settings.telegram_chat_id or "").strip()
    if owner.lstrip("-").isdigit() and int(owner) == int(user["id"]):
        return True
    if not everyone and not owner:
        return False                                  # a public page must never be open just because no list was configured
    return bool({_norm(user.get("username")), str(user["id"])} & everyone)


async def sign_in(session: AsyncSession, settings: Settings, init_data: str, now: float | None = None) -> tuple[str, dict[str, Any]]:
    if not settings.telegram_bot_token:
        raise WebAppError("the Telegram bot is not configured")
    user = verify_init_data(init_data, settings.telegram_bot_token, now)
    if not await is_on_access_list(session, settings, user):
        raise WebAppError("you are not on the access list")
    name = f"tg{int(user['id'])}"
    account = await accounts.get_by_name(session, name)
    if account is None:
        account = await accounts.create_user(session, name, secrets.token_urlsafe(48), "user")
    if getattr(account, "disabled", False):
        raise WebAppError("this account is disabled")
    token = await accounts._issue(session, account, "session", "telegram mini app", SESSION_DAYS)
    return token, user
