"""Bot platform endpoints (/api/v1): bots, whitelist (levels + expiry) and alert rules.

Tokens are accepted ONLY in the JSON body of ``POST /bots`` (never in a URL), stored encrypted, and never returned.
Until the accounts phase these endpoints are owner-level (same access control as the rest of the API).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, ok
from app.config.settings import get_settings
from app.database.session import get_session
from app.services import bot_crypto
from app.services import bots as bots_service
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["bots"])


class BotIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    token: str = Field(min_length=10, max_length=200, repr=False)
    verify: bool = True  # ask Telegram (getMe) that the token works and learn the bot's @username


class UserIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    level: str = "viewer"
    days: int | None = Field(None, ge=1, le=3650, description="access expires after this many days (omit = never)")


class UserPatch(BaseModel):
    level: str | None = None
    days: int | None = Field(None, ge=1, le=3650)
    clear_expiry: bool = False
    muted: bool | None = None


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: str
    params: dict[str, Any] = {}
    bot_user_id: int | None = None


class EnabledIn(BaseModel):
    enabled: bool


async def verify_token(token: str) -> dict[str, Any]:
    """Ask Telegram who this token belongs to. Raises ValueError with a safe message."""
    from aiogram import Bot

    bot = Bot(token)
    try:
        me = await bot.get_me()
        return {"username": me.username, "telegram_id": me.id}
    except Exception as exc:
        raise ValueError(f"Telegram rejected the token or could not be reached ({type(exc).__name__})") from exc
    finally:
        await bot.session.close()


def _refuse(exc: Exception) -> ApiError:
    if isinstance(exc, LookupError):
        return ApiError(404, "not_found", str(exc))
    return ApiError(422, "validation_error", str(exc))


@router.get("/bots", summary="Bots (tokens are never returned)")
async def list_bots(session: AsyncSession = Depends(get_session)):
    from sqlalchemy import select

    from app.database.models import Bot

    rows = (await session.scalars(select(Bot).order_by(Bot.id))).all()
    return ok([bots_service.bot_dict(b) for b in rows])


@router.post("/bots", status_code=201, summary="Add a bot (token goes in the body, is verified and stored encrypted)")
async def add_bot(body: BotIn, session: AsyncSession = Depends(get_session)):
    token = body.token.strip()
    info: dict[str, Any] = {}
    if not bot_crypto.valid_token_format(token):
        raise ApiError(422, "validation_error", "That does not look like a Telegram bot token (expected 123456:ABC...)")
    main = get_settings().telegram_bot_token
    reserved = {bot_crypto.fingerprint(main)} if main else set()
    if body.verify:
        try:
            info = await verify_token(token)
        except ValueError as exc:
            raise ApiError(422, "validation_error", str(exc)) from exc
    try:
        bot = await bots_service.add_bot(session, body.name, token, username=info.get("username"),
                                         telegram_id=info.get("telegram_id"), reserved_fingerprints=reserved)
    except (bots_service.BotError, bot_crypto.CryptoError) as exc:
        raise _refuse(exc) from exc
    return ok(bots_service.bot_dict(bot), note="The bot starts polling within about 20 seconds (worker must be running).")


@router.patch("/bots/{bot_id}", summary="Enable or disable a bot")
async def patch_bot(bot_id: int, body: EnabledIn, session: AsyncSession = Depends(get_session)):
    try:
        return ok(bots_service.bot_dict(await bots_service.set_enabled(session, bot_id, body.enabled)))
    except LookupError as exc:
        raise _refuse(exc) from exc


@router.delete("/bots/{bot_id}", summary="Delete a bot with its users and rules")
async def delete_bot(bot_id: int, session: AsyncSession = Depends(get_session)):
    try:
        await bots_service.delete_bot(session, bot_id)
    except LookupError as exc:
        raise _refuse(exc) from exc
    return ok({"deleted": bot_id})


# ------------------------------------------------------------------ whitelist

@router.get("/bots/{bot_id}/users", summary="The bot's whitelist")
async def list_users(bot_id: int, session: AsyncSession = Depends(get_session)):
    try:
        await bots_service.get_bot(session, bot_id)
    except LookupError as exc:
        raise _refuse(exc) from exc
    return ok(wi._json_safe([bots_service.user_dict(u) for u in await bots_service.list_users(session, bot_id)]))


@router.post("/bots/{bot_id}/users", status_code=201, summary="Allow a user (level + optional expiry)")
async def add_user(bot_id: int, body: UserIn, session: AsyncSession = Depends(get_session)):
    expires = datetime.now(UTC) + timedelta(days=body.days) if body.days else None
    try:
        user = await bots_service.add_user(session, bot_id, body.username, body.level, expires)
    except (bots_service.BotError, LookupError) as exc:
        raise _refuse(exc) from exc
    return ok(wi._json_safe(bots_service.user_dict(user)), note="The user must open the bot in a private chat and send /start.")


@router.patch("/bots/{bot_id}/users/{username}", summary="Change level / expiry / mute")
async def patch_user(bot_id: int, username: str, body: UserPatch, session: AsyncSession = Depends(get_session)):
    expires = datetime.now(UTC) + timedelta(days=body.days) if body.days else None
    try:
        user = await bots_service.update_user(session, bot_id, username, body.level, expires, body.clear_expiry, body.muted)
    except (bots_service.BotError, LookupError) as exc:
        raise _refuse(exc) from exc
    return ok(wi._json_safe(bots_service.user_dict(user)))


@router.delete("/bots/{bot_id}/users/{username}", summary="Revoke a user's access and alerts")
async def remove_user(bot_id: int, username: str, session: AsyncSession = Depends(get_session)):
    if not await bots_service.remove_user(session, bot_id, username):
        raise ApiError(404, "not_found", "unknown user")
    return ok({"removed": username})


# ------------------------------------------------------------------ rules

@router.get("/bots/{bot_id}/rules", summary="Alert rules of a bot")
async def list_rules(bot_id: int, session: AsyncSession = Depends(get_session)):
    try:
        await bots_service.get_bot(session, bot_id)
    except LookupError as exc:
        raise _refuse(exc) from exc
    return ok(wi._json_safe([bots_service.rule_dict(r) for r in await bots_service.list_rules(session, bot_id)]),
              kinds=list(bots_service.RULE_KINDS))


@router.post("/bots/{bot_id}/rules", status_code=201, summary="Create an alert rule (only future events are delivered)")
async def add_rule(bot_id: int, body: RuleIn, session: AsyncSession = Depends(get_session)):
    try:
        rule = await bots_service.add_rule(session, bot_id, body.name, body.kind, body.params, body.bot_user_id)
    except (bots_service.BotError, LookupError) as exc:
        raise _refuse(exc) from exc
    return ok(wi._json_safe(bots_service.rule_dict(rule)))


@router.delete("/bots/{bot_id}/rules/{rule_id}", summary="Delete an alert rule")
async def delete_rule(bot_id: int, rule_id: int, session: AsyncSession = Depends(get_session)):
    if not await bots_service.delete_rule(session, bot_id, rule_id):
        raise ApiError(404, "not_found", "unknown rule")
    return ok({"deleted": rule_id})
