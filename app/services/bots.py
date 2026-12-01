"""Bots, their whitelist (levels + expiry) and alert rules.

Levels: ``viewer`` (read commands), ``trader`` (+ watchlist / wallet tracking / alert rules), ``admin`` (+ manages the
bot's users). Access can expire: an expired user is treated like a stranger. Tokens are encrypted at rest
(``bot_crypto``) and are never returned by any function here except ``decrypt_bot_token`` (used only to start polling).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import AlertDelivery, AlertRule, Bot, BotUser
from app.services import bot_crypto

LEVELS = ("viewer", "trader", "admin")
USER_RE = re.compile(r"^(?:[a-z0-9_]{5,32}|\d{5,15})$")


class BotError(ValueError):
    """A request the platform refuses (bad token, duplicate, unknown user ...). The message is safe to show."""


def _aware(value: datetime | None) -> datetime | None:
    return value if value is None or value.tzinfo else value.replace(tzinfo=UTC)


def normalize_user(value: str | None) -> str:
    return (value or "").strip().lstrip("@").lower()


def level_at_least(level: str, needed: str) -> bool:
    return LEVELS.index(level) >= LEVELS.index(needed)


# ------------------------------------------------------------------ bots

def bot_dict(bot: Bot) -> dict[str, Any]:
    """Public view: never contains the token or anything derived from it except the bot's public numeric id."""
    return {"id": bot.id, "name": bot.name, "username": bot.username, "telegram_id": bot.telegram_id,
            "enabled": bool(bot.enabled), "last_error": bot.last_error, "owner_user_id": bot.owner_user_id, "settings": bot.settings or {},
            "created_at": _aware(bot.created_at), "token": "stored encrypted"}


async def add_bot(session: AsyncSession, name: str, token: str, username: str | None = None,
                  telegram_id: int | None = None, reserved_fingerprints: set[str] | None = None) -> Bot:
    token = (token or "").strip()
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise BotError("name is required (max 80 characters)")
    if not bot_crypto.valid_token_format(token):
        raise BotError("That does not look like a Telegram bot token (expected 123456:ABC...)")
    fp = bot_crypto.fingerprint(token)
    if fp in (reserved_fingerprints or set()):
        raise BotError("That token is already used by the main bot configured in .env")
    if await session.scalar(select(Bot.id).where(Bot.token_fingerprint == fp)):
        raise BotError("That bot is already added")
    bot = Bot(name=name, token_encrypted=bot_crypto.encrypt_token(token), token_fingerprint=fp,
              username=username, telegram_id=telegram_id or int(bot_crypto.public_bot_id(token)))
    session.add(bot)
    await session.commit()
    return bot


async def get_bot(session: AsyncSession, bot_id: int) -> Bot:
    bot = await session.get(Bot, bot_id)
    if bot is None:
        raise LookupError("unknown bot")
    return bot


async def set_enabled(session: AsyncSession, bot_id: int, enabled: bool) -> Bot:
    bot = await get_bot(session, bot_id)
    bot.enabled, bot.updated_at = enabled, datetime.now(UTC)
    await session.commit()
    return bot


async def delete_bot(session: AsyncSession, bot_id: int) -> None:
    await get_bot(session, bot_id)
    rule_ids = list((await session.scalars(select(AlertRule.id).where(AlertRule.bot_id == bot_id))).all())
    if rule_ids:
        await session.execute(delete(AlertDelivery).where(AlertDelivery.rule_id.in_(rule_ids)))
    await session.execute(delete(AlertRule).where(AlertRule.bot_id == bot_id))
    await session.execute(delete(BotUser).where(BotUser.bot_id == bot_id))
    await session.execute(delete(Bot).where(Bot.id == bot_id))
    await session.commit()


def decrypt_bot_token(bot: Bot) -> str:
    return bot_crypto.decrypt_token(bot.token_encrypted)


async def record_error(session: AsyncSession, bot_id: int, error: str | None) -> None:
    bot = await session.get(Bot, bot_id)
    if bot is not None:
        bot.last_error = (error or None) and error[:300]
        await session.commit()


# ------------------------------------------------------------------ whitelist

def user_dict(user: BotUser, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    expires = _aware(user.expires_at)
    return {"id": user.id, "bot_id": user.bot_id, "username": user.username, "telegram_user_id": user.telegram_user_id,
            "level": user.level, "expires_at": expires, "expired": bool(expires and expires <= now),
            "registered": user.chat_id is not None, "muted": bool(user.muted), "prefs": user.prefs or {}, "last_seen_at": _aware(user.last_seen_at)}


def is_active(user: BotUser, now: datetime | None = None) -> bool:
    expires = _aware(user.expires_at)
    return expires is None or expires > (now or datetime.now(UTC))


async def list_users(session: AsyncSession, bot_id: int) -> list[BotUser]:
    return list((await session.scalars(select(BotUser).where(BotUser.bot_id == bot_id).order_by(BotUser.id))).all())


async def add_user(session: AsyncSession, bot_id: int, username: str, level: str = "viewer",
                   expires_at: datetime | None = None) -> BotUser:
    await get_bot(session, bot_id)
    name = normalize_user(username)
    if not USER_RE.match(name):
        raise BotError("username must be a Telegram @username (5-32 letters, digits, _) or a numeric id")
    if level not in LEVELS:
        raise BotError("level must be one of: " + ", ".join(LEVELS))
    if expires_at is not None and _aware(expires_at) <= datetime.now(UTC):
        raise BotError("expires_at must be in the future")
    existing = await session.scalar(select(BotUser).where(BotUser.bot_id == bot_id, BotUser.username == name))
    if existing:
        raise BotError(f"{name} is already on this bot's list (use update)")
    user = BotUser(bot_id=bot_id, username=name, level=level, expires_at=expires_at)
    session.add(user)
    await session.commit()
    return user


PREF_KEYS = {"quiet_start", "quiet_end", "utc_offset", "max_per_hour", "quiet_allows_high"}


def clean_prefs(prefs: dict[str, Any]) -> dict[str, Any]:
    """Validate per-user notification preferences (quiet hours in the user's own clock, hourly cap)."""
    unknown = set(prefs) - PREF_KEYS
    if unknown:
        raise BotError("unknown preference: " + ", ".join(sorted(unknown)))
    out: dict[str, Any] = {}
    for key in ("quiet_start", "quiet_end"):
        if prefs.get(key) is not None:
            if not isinstance(prefs[key], int) or isinstance(prefs[key], bool) or not 0 <= prefs[key] <= 23:
                raise BotError(f"{key} must be an hour 0-23")
            out[key] = prefs[key]
    if (("quiet_start" in out) != ("quiet_end" in out)) or (out.get("quiet_start") is not None and out["quiet_start"] == out["quiet_end"]):
        raise BotError("set both quiet_start and quiet_end (different hours)")
    if prefs.get("utc_offset") is not None:
        if not isinstance(prefs["utc_offset"], (int, float)) or isinstance(prefs["utc_offset"], bool) or not -12 <= prefs["utc_offset"] <= 14:
            raise BotError("utc_offset must be between -12 and 14 hours")
        out["utc_offset"] = prefs["utc_offset"]
    if prefs.get("max_per_hour") is not None:
        if not isinstance(prefs["max_per_hour"], int) or isinstance(prefs["max_per_hour"], bool) or not 1 <= prefs["max_per_hour"] <= 200:
            raise BotError("max_per_hour must be 1-200")
        out["max_per_hour"] = prefs["max_per_hour"]
    if prefs.get("quiet_allows_high") is not None:
        out["quiet_allows_high"] = bool(prefs["quiet_allows_high"])
    return out


async def update_user(session: AsyncSession, bot_id: int, username: str, level: str | None = None,
                      expires_at: datetime | None = None, clear_expiry: bool = False, muted: bool | None = None,
                      prefs: dict[str, Any] | None = None) -> BotUser:
    user = await session.scalar(select(BotUser).where(BotUser.bot_id == bot_id, BotUser.username == normalize_user(username)))
    if user is None:
        raise LookupError("unknown user")
    if level is not None:
        if level not in LEVELS:
            raise BotError("level must be one of: " + ", ".join(LEVELS))
        user.level = level
    if clear_expiry:
        user.expires_at = None
    elif expires_at is not None:
        if _aware(expires_at) <= datetime.now(UTC):
            raise BotError("expires_at must be in the future")
        user.expires_at = expires_at
    if muted is not None:
        user.muted = muted
    if prefs is not None:
        user.prefs = clean_prefs(prefs) or None                 # {} clears them
    await session.commit()
    return user


async def remove_user(session: AsyncSession, bot_id: int, username: str) -> bool:
    user = await session.scalar(select(BotUser).where(BotUser.bot_id == bot_id, BotUser.username == normalize_user(username)))
    if user is None:
        return False
    await session.execute(delete(AlertDelivery).where(AlertDelivery.bot_user_id == user.id))
    await session.execute(delete(AlertRule).where(AlertRule.bot_user_id == user.id))
    await session.execute(delete(BotUser).where(BotUser.id == user.id))
    await session.commit()
    return True


# ------------------------------------------------------------------ rules

PRIORITIES = ("low", "normal", "high")
LIFECYCLE_STAGES = ("newly_launched", "early_discovery", "accumulation", "momentum", "distribution", "declining", "inactive",
                    "high_risk", "consolidation")
# kind -> {parameter: (type, default, min, max)}; a missing parameter takes its default
RULE_SPECS: dict[str, dict[str, tuple[str, Any, float | None, float | None]]] = {
    "consensus_signal": {},
    "early_entry": {"min_score": ("float", 60.0, 0, 100)},
    "smart_money_buy": {"min_usd": ("float", 1000.0, 0, None)},
    "smart_money_sell": {"min_usd": ("float", 1000.0, 0, None)},
    "multi_smart_buys": {"min_wallets": ("int", 3, 2, 50), "window_minutes": ("int", 60, 5, 1440)},
    "whale_accumulation": {"min_net_usd": ("float", 20_000.0, 0, None), "window_minutes": ("int", 60, 5, 1440)},
    "whale_distribution": {"min_net_usd": ("float", 20_000.0, 0, None), "window_minutes": ("int", 60, 5, 1440)},
    "wallet_cluster_activity": {"window_minutes": ("int", 60, 5, 1440)},
    "lifecycle_change": {},
    "liquidity_removal": {},
    "new_pick": {"min_score": ("float", 0.0, 0, 100)},
    "pick_result": {},
}
RULE_KINDS = tuple(RULE_SPECS)
BOT_SETTING_KEYS = {"networks", "alert_types", "min_score", "min_liquidity_usd", "min_volume_usd", "max_risk_score", "alerts_paused"}


def validate_rule(kind: str, params: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(params or {})
    if kind not in RULE_SPECS:
        raise BotError("kind must be one of: " + ", ".join(RULE_KINDS))
    clean: dict[str, Any] = {}
    chains = params.pop("chains", None)
    if chains:
        if not isinstance(chains, list) or not all(isinstance(c, str) for c in chains):
            raise BotError("chains must be a list of chain names")
        clean["chains"] = sorted({c.lower() for c in chains})
    if kind == "consensus_signal":
        level = params.pop("min_level", "moderate")
        if level not in ("weak", "moderate", "strong", "very_strong"):
            raise BotError("min_level must be weak, moderate, strong or very_strong")
        clean["min_level"] = level
    if kind == "lifecycle_change":
        stages = params.pop("stages", None)
        if stages:
            if not isinstance(stages, list) or not set(stages) <= set(LIFECYCLE_STAGES):
                raise BotError("stages must be a list of: " + ", ".join(LIFECYCLE_STAGES))
            clean["stages"] = sorted(set(stages))
    for name, (kind_, default, low, high) in RULE_SPECS[kind].items():
        value = params.pop(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BotError(f"{name} must be a number")
        if (low is not None and value < low) or (high is not None and value > high):
            raise BotError(f"{name} must be between {low} and {high if high is not None else 'infinity'}")
        clean[name] = float(value) if kind_ == "float" else int(value)
    if params:
        raise BotError("unknown parameter(s): " + ", ".join(sorted(params)))
    return clean


def validate_bot_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    settings = dict(settings or {})
    unknown = set(settings) - BOT_SETTING_KEYS
    if unknown:
        raise BotError("unknown setting(s): " + ", ".join(sorted(unknown)))
    clean: dict[str, Any] = {}
    for key in ("networks", "alert_types"):
        value = settings.get(key)
        if value:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise BotError(f"{key} must be a list of strings")
            if key == "alert_types" and not set(value) <= set(RULE_KINDS):
                raise BotError("alert_types must be a subset of: " + ", ".join(RULE_KINDS))
            clean[key] = sorted({v.lower() for v in value})
    for key, high in (("min_score", 100), ("max_risk_score", 100), ("min_liquidity_usd", None), ("min_volume_usd", None)):
        value = settings.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or (high is not None and value > high):
            raise BotError(f"{key} must be a number between 0 and {high if high is not None else 'infinity'}")
        clean[key] = float(value)
    if settings.get("alerts_paused"):
        clean["alerts_paused"] = True
    return clean


async def update_bot_settings(session: AsyncSession, bot_id: int, settings: dict[str, Any]) -> Bot:
    bot = await get_bot(session, bot_id)
    bot.settings, bot.updated_at = validate_bot_settings(settings), datetime.now(UTC)
    await session.commit()
    return bot


async def add_rule(session: AsyncSession, bot_id: int, name: str, kind: str, params: dict[str, Any] | None,
                   bot_user_id: int | None = None, priority: str = "normal", cooldown_minutes: int = 0) -> AlertRule:
    await get_bot(session, bot_id)
    if not (name or "").strip() or len(name) > 80:
        raise BotError("name is required (max 80 characters)")
    if priority not in PRIORITIES:
        raise BotError("priority must be one of: " + ", ".join(PRIORITIES))
    if not 0 <= cooldown_minutes <= 10_080:
        raise BotError("cooldown_minutes must be between 0 and 10080")
    if bot_user_id is not None:
        user = await session.get(BotUser, bot_user_id)
        if user is None or user.bot_id != bot_id:
            raise BotError("that user does not belong to this bot")
    rule = AlertRule(bot_id=bot_id, bot_user_id=bot_user_id, name=name.strip(), kind=kind, priority=priority,
                     cooldown_minutes=cooldown_minutes, params=validate_rule(kind, params), enabled=True)
    session.add(rule)
    await session.commit()
    return rule


async def set_rule_enabled(session: AsyncSession, bot_id: int, rule_id: int, enabled: bool) -> AlertRule | None:
    rule = await session.get(AlertRule, rule_id)
    if rule is None or rule.bot_id != bot_id:
        return None
    rule.enabled = enabled
    await session.commit()
    return rule


def rule_dict(rule: AlertRule) -> dict[str, Any]:
    return {"id": rule.id, "bot_id": rule.bot_id, "bot_user_id": rule.bot_user_id, "name": rule.name, "kind": rule.kind,
            "params": rule.params or {}, "priority": rule.priority, "cooldown_minutes": rule.cooldown_minutes,
            "enabled": bool(rule.enabled), "created_at": _aware(rule.created_at)}


async def list_rules(session: AsyncSession, bot_id: int) -> list[AlertRule]:
    return list((await session.scalars(select(AlertRule).where(AlertRule.bot_id == bot_id).order_by(AlertRule.id))).all())


async def delete_rule(session: AsyncSession, bot_id: int, rule_id: int) -> bool:
    rule = await session.get(AlertRule, rule_id)
    if rule is None or rule.bot_id != bot_id:
        return False
    await session.execute(delete(AlertDelivery).where(AlertDelivery.rule_id == rule_id))
    await session.execute(delete(AlertRule).where(AlertRule.id == rule_id))
    await session.commit()
    return True
