"""Multi-bot Telegram platform: one polling hub per bot stored in the database.

``PlatformBotHub`` reuses every command of ``TelegramHub`` but takes its access control from the database:

* only users on the bot's whitelist can use it (an empty whitelist means NOBODY, never "open");
* each user has a level - ``viewer`` (read), ``trader`` (+ watchlist, wallet tracking, own alert rules), ``admin``
  (+ manages the bot's users) - and an optional expiry; an expired user is a stranger;
* the bot token is decrypted only to start polling and is never logged or returned.

``BotManager`` keeps one hub per enabled bot running, picks up added / disabled / removed bots and refreshed
whitelists every ``SYNC_SECONDS`` and delivers alert rules.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from html import escape as escape_html
from typing import Any

from sqlalchemy import select

from app.config.settings import Settings
from app.database.models import AlertRule, Bot, BotUser
from app.services import alert_rules, bot_crypto
from app.services import bots as bot_service
from app.telegram.bot import TelegramHub, normalize_user

LOGGER = logging.getLogger(__name__)
SYNC_SECONDS = 20
TRADER_COMMANDS = {"watch", "unwatch", "track", "untrack", "addrule", "delrule"}
ADMIN_COMMANDS = {"adduser", "removeuser", "users", "setlevel"}
PLATFORM_HELP = (
    "\n\n<b>Alert rules</b>\n"
    "/rules — your alert rules\n"
    "/addrule signal [weak|moderate|strong|very_strong] [chain] — consensus signals\n"
    "/addrule early [min score] [chain] — early entries by smart wallets\n"
    "/delrule &lt;id&gt;"
)
PLATFORM_ADMIN_HELP = "\n/setlevel @user viewer|trader|admin [days] — change access level / expiry"


def _command(message: Any) -> str:
    text = (getattr(message, "text", None) or "").strip()
    if not text.startswith("/"):
        return ""
    return text[1:].split(None, 1)[0].split("@", 1)[0].lower()


class PlatformBotHub(TelegramHub):
    webapp_enabled = False
    admin_removal_hint = "⛔ That user is an admin of this bot. Change their level first (/setlevel @user viewer)."

    def __init__(self, settings: Settings, session_factory, bot_id: int, token: str) -> None:
        super().__init__(settings.model_copy(update={"telegram_bot_token": token, "telegram_chat_id": None,
                                                      "telegram_allowed_users": ""}), session_factory)
        self.bot_id = bot_id
        self.users: dict[str, dict[str, Any]] = {}
        self._loaded_dynamic: set[str] = set()

    # ---- whitelist from the database ----

    @staticmethod
    def _keys(username: str | None, user_id: int | None) -> list[str]:
        return [k for k in (normalize_user(username), str(user_id) if user_id else "") if k]

    def _find(self, username: str | None, user_id: int | None) -> dict[str, Any] | None:
        for key in self._keys(username, user_id):
            if key in self.users:
                return self.users[key]
        return None

    def _active(self, entry: dict[str, Any] | None) -> bool:
        return bool(entry) and (entry["expires_at"] is None or entry["expires_at"] > datetime.now(UTC))

    async def refresh_users(self) -> None:
        async with self._session_factory() as session:
            rows = await bot_service.list_users(session, self.bot_id)
        self.users = {}
        self.chats, self.muted, self.names = set(), set(), {}
        admins, others = set(), set()
        for u in rows:
            entry = {"id": u.id, "level": u.level, "expires_at": bot_service._aware(u.expires_at), "name": u.username}
            for key in {u.username, str(u.telegram_user_id) if u.telegram_user_id else None} - {None}:
                self.users[key] = entry
            if not self._active(entry):
                continue
            (admins if u.level == "admin" else others).add(u.username)
            if u.chat_id is not None:
                self.chats.add(int(u.chat_id))
                self.names[int(u.chat_id)] = u.username
                if u.muted:
                    self.muted.add(int(u.chat_id))
        self.allowed_users, self.dynamic_users = admins, others
        self._loaded_dynamic = set(others)

    async def load_chats(self) -> None:
        await self.refresh_users()

    async def _save_chats(self) -> None:
        """Reconcile what the shared command handlers changed (adduser/removeuser/start/mute) with the database."""
        async with self._session_factory() as session:
            existing = {u.username: u for u in await bot_service.list_users(session, self.bot_id)}
            for name in self.dynamic_users - self._loaded_dynamic:
                if name not in existing:
                    await bot_service.add_user(session, self.bot_id, name, "viewer")
            for name in self._loaded_dynamic - self.dynamic_users:
                await bot_service.remove_user(session, self.bot_id, name)
            existing = {u.username: u for u in await bot_service.list_users(session, self.bot_id)}
            by_chat = {chat: name for chat, name in self.names.items()}
            for u in existing.values():
                chat = next((c for c, n in by_chat.items() if n == u.username), None)
                u.chat_id = chat if chat in self.chats else None
                u.muted = chat in self.muted if chat is not None else False
            await session.commit()
        await self.refresh_users()

    # ---- access ----

    def is_admin(self, chat_id: int, username: str | None, user_id: int | None = None) -> bool:
        entry = self._find(username, user_id)
        return self._active(entry) and entry["level"] == "admin"

    def is_allowed(self, chat_id: int, username: str | None, user_id: int | None = None) -> bool:
        return self._active(self._find(username, user_id))

    def denied_message(self, username: str | None, user_id: int | None) -> str:
        entry = self._find(username, user_id)
        if entry and not self._active(entry):
            return "⌛ Your access to this bot has expired. Ask the bot owner to renew it."
        return super().denied_message(username, user_id)

    async def authorize(self, message: Any) -> bool:
        entry = self._find(message.from_user.username if message.from_user else None,
                           message.from_user.id if message.from_user else None)
        command = _command(message)
        if command in TRADER_COMMANDS and not (entry and bot_service.level_at_least(entry["level"], "trader")):
            await message.answer("⛔ This needs the trader level. Ask the bot admin.")
            return False
        if entry and message.from_user and message.chat.type == "private":
            await self._touch(entry["id"], message.from_user.id, message.chat.id)
        return True

    async def _touch(self, user_pk: int, telegram_id: int, chat_id: int) -> None:
        async with self._session_factory() as session:
            user = await session.get(BotUser, user_pk)
            if user is not None and (user.telegram_user_id != telegram_id or user.last_seen_at is None
                                     or datetime.now(UTC) - bot_service._aware(user.last_seen_at) > timedelta(minutes=10)):
                user.telegram_user_id, user.last_seen_at = telegram_id, datetime.now(UTC)
                await session.commit()

    def extra_help(self, admin: bool) -> str:
        return PLATFORM_HELP + (PLATFORM_ADMIN_HELP if admin else "")

    # ---- commands ----

    def extra_routes(self, router: Any, guard: Any, admin_guard: Any) -> None:
        from aiogram.filters import Command, CommandObject
        from aiogram.types import Message

        async def me(message: Message) -> dict[str, Any] | None:
            return self._find(message.from_user.username if message.from_user else None,
                              message.from_user.id if message.from_user else None)

        @router.message(Command("setlevel"))
        async def setlevel(message: Message, command: CommandObject) -> None:
            if not await admin_guard(message):
                return
            parts = (command.args or "").split()
            if len(parts) < 2 or parts[1].lower() not in bot_service.LEVELS:
                await message.answer("Usage: <code>/setlevel @user viewer|trader|admin [days]</code>")
                return
            expires = None
            if len(parts) > 2:
                if not parts[2].isdigit() or not 1 <= int(parts[2]) <= 3650:
                    await message.answer("days must be a number between 1 and 3650")
                    return
                expires = datetime.now(UTC) + timedelta(days=int(parts[2]))
            target = normalize_user(parts[0])
            if target == normalize_user(message.from_user.username) and parts[1].lower() != "admin":
                await message.answer("⛔ You cannot lower your own level.")
                return
            try:
                async with self._session_factory() as session:
                    await bot_service.update_user(session, self.bot_id, target, level=parts[1].lower(),
                                                  expires_at=expires, clear_expiry=expires is None)
            except LookupError:
                await message.answer(f"ℹ️ {escape_html(target)} is not on this bot's list. Add them with /adduser first.")
                return
            await self.refresh_users()
            until = f" until {expires:%Y-%m-%d}" if expires else ""
            await message.answer(f"✅ <b>{escape_html(target)}</b> is now <b>{parts[1].lower()}</b>{until}.")

        @router.message(Command("rules"))
        async def rules(message: Message) -> None:
            if not await guard(message):
                return
            entry = await me(message)
            async with self._session_factory() as session:
                rows = [r for r in await bot_service.list_rules(session, self.bot_id)
                        if r.bot_user_id in (None, entry["id"] if entry else None)]
            if not rows:
                await message.answer("No alert rules yet. Example: <code>/addrule signal strong sol</code>")
                return
            lines = ["<b>🔔 Alert rules</b>"]
            for r in rows:
                scope = "everyone" if r.bot_user_id is None else "you"
                lines.append(f"#{r.id} <b>{escape_html(r.kind)}</b> {escape_html(str(r.params))} · {scope}"
                             + ("" if r.enabled else " · off"))
            await message.answer("\n".join(lines))

        @router.message(Command("addrule"))
        async def addrule(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            entry = await me(message)
            parts = (command.args or "").lower().split()
            usage = ("Usage: <code>/addrule signal [weak|moderate|strong|very_strong] [chain]</code> or "
                     "<code>/addrule early [min score] [chain]</code>")
            if not parts or parts[0] not in ("signal", "early"):
                await message.answer(usage)
                return
            rest = parts[1:]
            params: dict[str, Any] = {}
            try:
                if parts[0] == "signal":
                    kind = "consensus_signal"
                    if rest and rest[0] in ("weak", "moderate", "strong", "very_strong"):
                        params["min_level"] = rest.pop(0)
                else:
                    kind = "early_entry"
                    if rest and rest[0].replace(".", "", 1).isdigit():
                        params["min_score"] = float(rest.pop(0))
                if rest:
                    params["chains"] = [rest[0]]
                async with self._session_factory() as session:
                    rule = await bot_service.add_rule(session, self.bot_id, f"{parts[0]} via Telegram", kind, params,
                                                      bot_user_id=entry["id"])
            except bot_service.BotError as exc:
                await message.answer(f"❌ {escape_html(str(exc))}")
                return
            await message.answer(f"✅ Rule #{rule.id} created. You will get new matching alerts here (not past ones).")

        @router.message(Command("delrule"))
        async def delrule(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            entry = await me(message)
            arg = (command.args or "").strip()
            if not arg.isdigit():
                await message.answer("Usage: <code>/delrule &lt;id&gt;</code>")
                return
            async with self._session_factory() as session:
                rule = await session.get(AlertRule, int(arg))
                mine = rule and rule.bot_id == self.bot_id and (rule.bot_user_id == entry["id"] or entry["level"] == "admin")
                if not mine:
                    await message.answer("ℹ️ No such rule of yours.")
                    return
                await bot_service.delete_rule(session, self.bot_id, rule.id)
            await message.answer("✅ Rule removed.")


class BotManager:
    """Runs one PlatformBotHub per enabled bot and delivers alert rules."""

    def __init__(self, settings: Settings, session_factory) -> None:
        self.settings = settings
        self._session_factory = session_factory
        self.hubs: dict[int, PlatformBotHub] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._fingerprints: dict[int, str] = {}

    async def sync(self) -> None:
        async with self._session_factory() as session:
            bots = (await session.scalars(select(Bot).where(Bot.enabled.is_(True)))).all()
        wanted = {b.id: b for b in bots}
        for bot_id in [i for i in self.hubs if i not in wanted or self._fingerprints.get(i) != wanted[i].token_fingerprint]:
            await self._stop(bot_id)
        for bot_id, bot in wanted.items():
            if bot_id not in self.hubs:
                try:
                    token = bot_service.decrypt_bot_token(bot)
                except bot_crypto.CryptoError as exc:
                    async with self._session_factory() as session:
                        await bot_service.record_error(session, bot_id, str(exc))
                    continue
                hub = PlatformBotHub(self.settings, self._session_factory, bot_id, token)
                self.hubs[bot_id] = hub
                self._fingerprints[bot_id] = bot.token_fingerprint
                self._tasks[bot_id] = asyncio.create_task(self._run(bot_id, hub))
        for hub in self.hubs.values():
            try:
                await hub.refresh_users()
            except Exception:
                LOGGER.exception("could not refresh the whitelist of bot %s", hub.bot_id)

    async def _run(self, bot_id: int, hub: PlatformBotHub) -> None:
        try:
            await hub.run_polling()
        except asyncio.CancelledError:
            raise
        finally:
            LOGGER.info("bot %s stopped", bot_id)

    async def _stop(self, bot_id: int) -> None:
        task = self._tasks.pop(bot_id, None)
        hub = self.hubs.pop(bot_id, None)
        self._fingerprints.pop(bot_id, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if hub:
            await hub.aclose()

    async def send(self, bot_id: int, chat_id: int, html: str, token: tuple[str, str] | None = None) -> bool:
        hub = self.hubs.get(bot_id)
        return bool(hub and await hub.send(html, html=True, chat_ids=[chat_id], token=token))

    send.accepts_token = True  # alert rules then pass (chain, address) so the message gets the token buttons

    async def deliver(self) -> dict[str, int]:
        async with self._session_factory() as session:
            return await alert_rules.dispatch(session, self.send)

    async def run_loop(self) -> None:
        try:
            while True:
                try:
                    await self.sync()
                    stats = await self.deliver()
                    if stats["sent"]:
                        LOGGER.info("alert rules: %s delivered, %s failed", stats["sent"], stats["failed"])
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOGGER.exception("bot manager pass failed")
                await asyncio.sleep(SYNC_SECONDS)
        finally:
            for bot_id in list(self.hubs):
                await self._stop(bot_id)
