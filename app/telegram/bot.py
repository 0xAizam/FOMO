"""Interactive Telegram bot + alert broadcaster.

* Commands: /hot /smart /wallets /feed /alerts /watchlist /status /mute /unmute
* Anyone allowed (TELEGRAM_ALLOWED_USERS, or the TELEGRAM_CHAT_ID owner) who sends
  /start is registered; every new alert is then pushed to all registered chats.
* The bot only reads data. It never trades and holds no wallet keys.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from app.config.settings import Settings
from app.database.models import Alert, WatchlistItem
from app.services import smart_money as sm
from app.telegram.formatter import (
    format_alert_row,
    format_hot_list,
    format_smart_list,
    format_wallets,
    money,
    short,
    token_links,
)

LOGGER = logging.getLogger(__name__)

CHAINS = {"sol", "bsc", "base", "eth", "robinhood", "elysium", "arc", "stable"}
CHATS_KEY = "telegram_chats"
HELP = (
    "<b>Token Radar</b>\n"
    "/hot [sol|bsc|base|robinhood|elysium] — hottest tokens right now\n"
    "/smart [chain] — tokens smart money is buying\n"
    "/wallets — most active smart wallets\n"
    "/feed — latest smart-money trades\n"
    "/alerts — recent alerts\n"
    "/watchlist — your pinned tokens\n"
    "/status — data freshness\n"
    "/mute · /unmute — stop or resume push alerts\n\n"
    "Tip: add a chain to filter, e.g. <code>/hot sol</code>."
)


class TelegramHub:
    """Bot + broadcaster. `send()` matches the old notifier interface."""

    def __init__(self, settings: Settings, session_factory=None) -> None:
        self.settings = settings
        self._token = settings.telegram_bot_token
        self.enabled = bool(self._token)
        self._session_factory = session_factory
        self.chats: set[int] = set()
        self.muted: set[int] = set()
        self._bot = None
        self._dispatcher = None
        self._warned_no_chats = False
        self.allowed_users = {
            u.strip().lstrip("@").lower() for u in settings.telegram_allowed_users.split(",") if u.strip()
        }
        owner = (settings.telegram_chat_id or "").strip()
        self.owner_chat = int(owner) if owner.lstrip("-").isdigit() else None
        if self.owner_chat is not None:
            self.chats.add(self.owner_chat)
        if not self.enabled:
            LOGGER.info("Telegram disabled: set TELEGRAM_BOT_TOKEN to enable the bot.")

    # ---- registry ----

    async def load_chats(self) -> None:
        if not self._session_factory:
            return
        async with self._session_factory() as session:
            payload, _ = await sm.load_snapshot(session, CHATS_KEY)
        if isinstance(payload, dict):
            self.chats.update(int(c) for c in payload.get("chats", []))
            self.muted.update(int(c) for c in payload.get("muted", []))

    async def _save_chats(self) -> None:
        if not self._session_factory:
            return
        async with self._session_factory() as session:
            await sm.save_snapshot(session, CHATS_KEY, {
                "chats": sorted(self.chats), "muted": sorted(self.muted),
            })
            await session.commit()

    def is_allowed(self, chat_id: int, username: str | None) -> bool:
        if self.allowed_users:
            return bool(username) and username.lower() in self.allowed_users
        if self.owner_chat is not None:
            return chat_id == self.owner_chat
        return True  # open until an owner is configured; /start then registers

    # ---- sending ----

    def _get_bot(self):
        if self._bot is None:
            from aiogram import Bot
            from aiogram.client.default import DefaultBotProperties
            from aiogram.enums import ParseMode

            self._bot = Bot(self._token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        return self._bot

    async def send(self, message: str, html: bool = False, chat_ids: list[int] | None = None) -> bool:
        """Broadcast to every registered, un-muted chat. Plain text unless html=True."""
        if not self.enabled:
            return False
        targets = chat_ids if chat_ids is not None else [c for c in self.chats if c not in self.muted]
        if not targets:
            if not self._warned_no_chats:
                LOGGER.info("Telegram has no registered chat yet: open the bot and send /start.")
                self._warned_no_chats = True
            return False
        sent = False
        bot = self._get_bot()
        for chat in targets:
            try:
                await bot.send_message(
                    chat, message, parse_mode="HTML" if html else None,
                    disable_web_page_preview=True,
                )
                sent = True
            except Exception as exc:
                LOGGER.warning("Telegram send to %s failed: %s", chat, type(exc).__name__)
        return sent

    # ---- data helpers ----

    async def _hot(self, chain: str | None) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            rows, _ = await sm.load_snapshot(session, "hot_tokens")
        rows = [r for r in rows or [] if not chain or r.get("chain") == chain]
        return rows

    async def _smart(self, chain: str | None) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            trades = await sm.recent_trades(session, self.settings.smart_money_window_minutes, chain)
        return sm.aggregate_tokens(
            trades, min_trade_usd=self.settings.smart_money_min_trade_usd,
            cluster_min=self.settings.smart_money_cluster_min_wallets,
        )

    # ---- dispatcher ----

    def build_dispatcher(self):
        from aiogram import Dispatcher, F, Router
        from aiogram.filters import Command, CommandObject
        from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

        router = Router()
        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔥 Hot"), KeyboardButton(text="🧠 Smart money")],
                [KeyboardButton(text="👛 Wallets"), KeyboardButton(text="🔔 Alerts")],
            ],
            resize_keyboard=True,
        )

        def chain_arg(command: CommandObject | None) -> str | None:
            arg = (command.args or "").strip().lower() if command else ""
            return arg if arg in CHAINS else None

        async def guard(message: Message) -> bool:
            user = message.from_user.username if message.from_user else None
            if self.is_allowed(message.chat.id, user):
                return True
            await message.answer("⛔ This bot is private.")
            return False

        @router.message(Command("start"))
        async def start(message: Message) -> None:
            if not await guard(message):
                return
            new = message.chat.id not in self.chats
            self.chats.add(message.chat.id)
            self.muted.discard(message.chat.id)
            await self._save_chats()
            greeting = "✅ Registered — new alerts will be pushed here.\n\n" if new else "👋 Welcome back.\n\n"
            await message.answer(greeting + HELP, reply_markup=keyboard)

        @router.message(Command("help"))
        async def help_(message: Message) -> None:
            if await guard(message):
                await message.answer(HELP, reply_markup=keyboard)

        @router.message(Command("hot"))
        @router.message(F.text == "🔥 Hot")
        async def hot(message: Message, command: CommandObject | None = None) -> None:
            if await guard(message):
                chain = chain_arg(command)
                await message.answer(format_hot_list(await self._hot(chain), "🔥 Hot tokens" + (f" · {chain}" if chain else "")))

        @router.message(Command("smart"))
        @router.message(F.text == "🧠 Smart money")
        async def smart(message: Message, command: CommandObject | None = None) -> None:
            if await guard(message):
                await message.answer(format_smart_list(await self._smart(chain_arg(command))))

        @router.message(Command("wallets"))
        @router.message(F.text == "👛 Wallets")
        async def wallets(message: Message) -> None:
            if not await guard(message):
                return
            async with self._session_factory() as session:
                trades = await sm.recent_trades(session, 240)
            await message.answer(format_wallets(sm.aggregate_wallets(trades)))

        @router.message(Command("feed"))
        async def feed(message: Message) -> None:
            if not await guard(message):
                return
            async with self._session_factory() as session:
                trades = await sm.recent_trades(session, 120, limit=10)
            if not trades:
                await message.answer("No smart-money trades yet.")
                return
            lines = ["<b>📡 Latest smart-money trades</b>"]
            for t in trades:
                icon = "🟢" if t["side"] == "buy" else "🔴"
                lines.append(
                    f"{icon} {t['side'].upper()} <b>{t['token_symbol'] or short(t['token_address'])}</b> "
                    f"({t['chain']}) {money(t['amount_usd'])} · {t['source']} · "
                    f"{token_links(t['chain'], t['token_address'])}"
                )
            await message.answer("\n".join(lines))

        @router.message(Command("alerts"))
        @router.message(F.text == "🔔 Alerts")
        async def alerts(message: Message) -> None:
            if not await guard(message):
                return
            async with self._session_factory() as session:
                rows = (await session.scalars(
                    select(Alert).where(Alert.alert_type.like("GMGN_%")).order_by(Alert.created_at.desc()).limit(8)
                )).all()
            await message.answer(
                "<b>🔔 Recent alerts</b>\n" + "\n".join(format_alert_row(a) for a in rows)
                if rows else "No alerts yet."
            )

        @router.message(Command("watchlist"))
        async def watchlist(message: Message) -> None:
            if not await guard(message):
                return
            async with self._session_factory() as session:
                items = (await session.scalars(select(WatchlistItem).order_by(WatchlistItem.created_at))).all()
            if not items:
                await message.answer("Your watchlist is empty. Pin tokens (★) in the web dashboard.")
                return
            lines = ["<b>⭐ Watchlist</b>"]
            for item in items:
                payload = item.payload or {}
                lines.append(
                    f"• <b>{item.symbol or short(item.address)}</b> ({item.chain}) "
                    f"{money(payload.get('market_cap_usd'))} · {token_links(item.chain, item.address)}"
                )
            await message.answer("\n".join(lines))

        @router.message(Command("status"))
        async def status(message: Message) -> None:
            if not await guard(message):
                return
            async with self._session_factory() as session:
                hot_rows, hot_at = await sm.load_snapshot(session, "hot_tokens")
                smart_rows, smart_at = await sm.load_snapshot(session, "smart_money_tokens")
            from datetime import UTC, datetime

            def age(ts):
                return "never" if ts is None else f"{int((datetime.now(UTC) - ts).total_seconds())}s ago"

            await message.answer(
                "<b>📊 Status</b>\n"
                f"Hot tokens: {len(hot_rows or [])} (updated {age(hot_at)})\n"
                f"Smart money tokens: {len(smart_rows or [])} (updated {age(smart_at)})\n"
                f"Chains: {', '.join(self.settings.chain_list)}\n"
                f"Registered chats: {len(self.chats)} · push {'muted' if message.chat.id in self.muted else 'on'}"
            )

        @router.message(Command("mute"))
        async def mute(message: Message) -> None:
            if await guard(message):
                self.muted.add(message.chat.id)
                await self._save_chats()
                await message.answer("🔕 Push alerts muted. /unmute to resume.")

        @router.message(Command("unmute"))
        async def unmute(message: Message) -> None:
            if await guard(message):
                self.chats.add(message.chat.id)
                self.muted.discard(message.chat.id)
                await self._save_chats()
                await message.answer("🔔 Push alerts on.")

        dispatcher = Dispatcher()
        dispatcher.include_router(router)
        return dispatcher

    async def run_polling(self) -> None:
        """Run until cancelled. A bad token or network error never kills the worker."""
        if not self.enabled or not self._session_factory:
            return
        try:
            await self.load_chats()
            self._dispatcher = self.build_dispatcher()
            bot = self._get_bot()
            me = await bot.get_me()
            LOGGER.info("Telegram bot @%s is polling (%s chat(s) registered)", me.username, len(self.chats))
            await self._dispatcher.start_polling(bot, handle_signals=False, close_bot_session=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.error("Telegram bot stopped: %s: %s", type(exc).__name__, exc)

    async def aclose(self) -> None:
        if self._bot is not None:
            await self._bot.session.close()
            self._bot = None


# Backwards-compatible name used by older code.
TelegramNotifier = TelegramHub
