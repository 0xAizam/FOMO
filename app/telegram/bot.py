"""Interactive Telegram bot + alert broadcaster.

* Commands: /hot /smart /wallets /feed /alerts /watchlist /status /mute /unmute
* Anyone allowed (TELEGRAM_ALLOWED_USERS, or the TELEGRAM_CHAT_ID owner) who sends
  /start is registered; every new alert is then pushed to all registered chats.
* The bot only reads data. It never trades and holds no wallet keys.
"""

from __future__ import annotations

import asyncio
import logging
import re
from html import escape as escape_html
from typing import Any

from sqlalchemy import select

from app.config.settings import Settings
from app.database.models import Alert, WatchlistItem
from app.services import smart_money as sm
from app.services import token_socials
from app.telegram.formatter import (
    TIMEFRAMES,
    format_alert_row,
    format_good_traders,
    format_history,
    format_holders,
    format_hot_list,
    format_hype,
    format_inspection,
    format_picks,
    format_smart_list,
    format_trades,
    format_wallet,
    format_wallets,
    list_buttons,
    money,
    short,
    timeframe_buttons,
    token_buttons,
    token_links,
)
from app.telegram.formatter_fa import (
    HELP_FA,
    format_good_traders_fa,
    format_history_fa,
    format_hype_fa,
    format_picks_fa,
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
    "/check &lt;contract&gt; — safety check, holders and who holds the token\n"
    "/trades &lt;contract&gt; — the real buys and sells of a token (fake ones hidden)\n"
    "/good [chain] — wallets that enter before pumps and exit before dumps\n"
    "/app — open the full dashboard inside Telegram (when configured)\n"
    "/picks — the radar's recommended tokens with targets and stop, and its track record\n"
    "/history — every pick and signal and how it ended\n"
    "/hype — tokens with the most promotion, searches and followed X posts\n"
    "/lang " + chr(8212) + " Persian or English messages / زبان فارسی\n"
    "Under every token message: 🔍 Check · 👥 Holders · 🧾 Trades · 📈 5m / 15m / 1h chart buttons\n"
    "/wallet &lt;address&gt; [chain] — wallet PnL, win rate, early-entry score · /track · /untrack\n"
    "/signals — recent watchlist dump-then-pump signals\n"
    "/chart &lt;contract&gt; [5m|15m|1h] — candlestick charts + trend read\n"
    "/watch &lt;contract&gt; — add any token to your watchlist · /unwatch &lt;contract&gt;\n"
    "/watchlist — your pinned tokens\n"
    "/status — data freshness\n"
    "/mute · /unmute — stop or resume push alerts\n\n"
    "Tip: add a chain to filter, e.g. <code>/hot sol</code>."
)
ADMIN_HELP = (
    "\n\n<b>Admin</b>\n"
    "/adduser @username — allow someone (they then send /start to this bot)\n"
    "/removeuser @username — revoke access and stop their alerts\n"
    "/users — who has access, with ❌ buttons to remove and ➕ to add\n"
    "Tip: the 👥 Users · ➕ Add user · ➖ Remove user buttons under the chat do the same without typing commands."
)
USER_RE = re.compile(r"^(?:[a-z0-9_]{5,32}|\d{5,15})$")


def normalize_user(value: str | None) -> str:
    """'@Alice' -> 'alice'; numeric Telegram ids are kept as digits."""
    return (value or "").strip().lstrip("@").lower()


class TelegramHub:
    webapp_enabled = True  # the Mini App signs in with the main bot's token, so only this hub offers it
    supports_buttons = True  # send(token=(chain, address)) puts Check / Holders / Trades / chart buttons under the message

    """Bot + broadcaster. `send()` matches the old notifier interface."""

    def __init__(self, settings: Settings, session_factory=None) -> None:
        self.settings = settings
        self._token = settings.telegram_bot_token
        self.enabled = bool(self._token)
        self._session_factory = session_factory
        self.chats: set[int] = set()
        self.muted: set[int] = set()
        # Users added through the bot (/adduser). Users listed in .env are admins.
        self.dynamic_users: set[str] = set()
        self.names: dict[int, str] = {}  # chat id -> username/id that registered it
        self.langs: dict[int, str] = {}  # chat id -> 'fa' | 'en' (default en)
        self._pending_add: set[int] = set()  # admin chats that tapped "Add user" and now owe us a username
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
            self.dynamic_users.update(normalize_user(u) for u in payload.get("users", []))
            self.names.update({int(c): str(n) for c, n in (payload.get("names") or {}).items()})
            self.langs.update({int(c): str(v) for c, v in (payload.get("langs") or {}).items() if v in ("fa", "en")})

    async def _save_chats(self) -> None:
        if not self._session_factory:
            return
        async with self._session_factory() as session:
            await sm.save_snapshot(session, CHATS_KEY, {
                "chats": sorted(self.chats), "muted": sorted(self.muted),
                "users": sorted(self.dynamic_users),
                "names": {str(c): n for c, n in self.names.items()},
                "langs": {str(c): v for c, v in self.langs.items()},
            })
            await session.commit()

    def is_admin(self, chat_id: int, username: str | None, user_id: int | None = None) -> bool:
        """Admins = usernames in .env (TELEGRAM_ALLOWED_USERS) and the TELEGRAM_CHAT_ID owner."""
        if self.owner_chat is not None and chat_id == self.owner_chat:
            return True
        names = {n for n in (normalize_user(username), str(user_id) if user_id else "") if n}
        return bool(names & self.allowed_users)

    def is_allowed(self, chat_id: int, username: str | None, user_id: int | None = None) -> bool:
        everyone = self.allowed_users | self.dynamic_users
        if not everyone and self.owner_chat is None:
            return True  # open until an owner is configured; /start then registers
        if self.owner_chat is not None and chat_id == self.owner_chat:
            return True
        names = {n for n in (normalize_user(username), str(user_id) if user_id else "") if n}
        return bool(names & everyone)

    # ---- hooks (overridden by the multi-bot platform hub) ----

    admin_removal_hint = "⛔ That user is an admin set in .env; edit TELEGRAM_ALLOWED_USERS to remove them."

    def denied_message(self, username: str | None, user_id: int | None) -> str:
        """What someone NOT on the access list is told; names who to contact when TELEGRAM_ACCESS_CONTACT is set."""
        contact = (self.settings.telegram_access_contact or "").strip().lstrip("@")
        text = "⛔ This bot is private and you are not on the access list."
        if contact:
            text += f"\n\nTo get access, send a message to @{escape_html(contact)} on Telegram."
        return text

    async def authorize(self, message: Any) -> bool:
        """Extra per-command check after the allow-list (levels). The single-bot hub allows everything."""
        return True

    def extra_help(self, admin: bool) -> str:
        return ""

    def extra_routes(self, router: Any, guard: Any, admin_guard: Any) -> None:
        """Platform hubs register more commands here."""

    # ---- sending ----

    def _get_bot(self):
        if self._bot is None:
            from aiogram import Bot
            from aiogram.client.default import DefaultBotProperties
            from aiogram.enums import ParseMode

            self._bot = Bot(self._token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        return self._bot

    def lang_of(self, chat_id: int) -> str:
        return self.langs.get(chat_id, "en")

    async def send(self, message: str, html: bool = False, chat_ids: list[int] | None = None,
                   token: tuple[str, str] | None = None, fa: str | None = None) -> bool:
        """Broadcast to every registered, un-muted chat. Plain text unless html=True. ``token=(chain, address)`` adds the token buttons."""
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
        markup = token_buttons(*token) if token else None
        for chat in targets:
            try:
                await bot.send_message(
                    chat, fa if (fa and self.lang_of(chat) == "fa") else message, parse_mode="HTML" if html else None,
                    disable_web_page_preview=True, reply_markup=markup,
                )
                sent = True
            except Exception as exc:
                LOGGER.warning("Telegram send to %s failed: %s", chat, type(exc).__name__)
        return sent

    async def send_photo(self, png: bytes, caption: str = "") -> bool:
        """Broadcast an image (e.g. a chart) to every registered, un-muted chat."""
        if not self.enabled:
            return False
        from aiogram.types import BufferedInputFile

        sent = False
        bot = self._get_bot()
        for chat in [c for c in self.chats if c not in self.muted]:
            try:
                await bot.send_photo(chat, BufferedInputFile(png, filename="chart.png"), caption=caption[:1000])
                sent = True
            except Exception as exc:
                LOGGER.warning("Telegram photo to %s failed: %s", chat, type(exc).__name__)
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
        from aiogram.types import (
            CallbackQuery,
            InlineKeyboardButton,
            InlineKeyboardMarkup,
            KeyboardButton,
            Message,
            ReplyKeyboardMarkup,
        )

        router = Router()
        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔥 Hot"), KeyboardButton(text="🧠 Smart money")],
                [KeyboardButton(text="👛 Wallets"), KeyboardButton(text="🔔 Alerts")],
            ],
            resize_keyboard=True,
        )

        admin_keyboard = ReplyKeyboardMarkup(
            keyboard=[*keyboard.keyboard, [KeyboardButton(text="👥 Users"), KeyboardButton(text="➕ Add user"), KeyboardButton(text="➖ Remove user")]],
            resize_keyboard=True,
        )

        def keyboard_for(message: Message):
            who = message.from_user
            admin = bool(who) and self.is_admin(message.chat.id, who.username, who.id)
            return admin_keyboard if admin else keyboard

        def chain_arg(command: CommandObject | None) -> str | None:
            arg = (command.args or "").strip().lower() if command else ""
            return arg if arg in CHAINS else None

        async def guard(message: Message) -> bool:
            user = message.from_user.username if message.from_user else None
            uid = message.from_user.id if message.from_user else None
            if self.is_allowed(message.chat.id, user, uid):
                return await self.authorize(message)
            await message.answer(self.denied_message(user, uid))
            return False

        @router.message(Command("start"))
        async def start(message: Message) -> None:
            if not await guard(message):
                return
            if message.chat.type != "private":
                # A group would show every alert to all of its members.
                await message.answer("🔒 Open the bot in a private chat and send /start there.")
                return
            new = message.chat.id not in self.chats
            self.chats.add(message.chat.id)
            self.muted.discard(message.chat.id)
            who = message.from_user
            self.names[message.chat.id] = normalize_user(who.username) or str(who.id)
            await self._save_chats()
            greeting = "✅ Registered — new alerts will be pushed here.\n\n" if new else "👋 Welcome back.\n\n"
            admin = self.is_admin(message.chat.id, who.username, who.id)
            fa = self.lang_of(message.chat.id) == "fa"
            await message.answer(greeting + (HELP_FA if fa else HELP) + (ADMIN_HELP if admin else "") + self.extra_help(admin), reply_markup=keyboard_for(message))

        async def admin_guard(message: Message) -> bool:
            if not await guard(message):
                return False
            who = message.from_user
            if not self.is_admin(message.chat.id, who.username if who else None, who.id if who else None):
                await message.answer("⛔ Admins only.")
                return False
            return True

        async def do_add(raw: str) -> str:
            target = normalize_user(raw)
            if not USER_RE.match(target):
                return "❌ That is not a valid Telegram @username (5-32 letters, digits, _) or numeric id."
            if target in self.allowed_users or target in self.dynamic_users:
                return f"ℹ️ {escape_html(target)} already has access."
            self.dynamic_users.add(target)
            await self._save_chats()
            return (f"✅ <b>{escape_html(target)}</b> added.\n"
                    "Ask them to open this bot in a private chat and send /start - then they get the alerts.")

        async def do_remove(raw: str) -> str:
            target = normalize_user(raw)
            if target in self.allowed_users:
                return self.admin_removal_hint
            if target not in self.dynamic_users:
                return f"ℹ️ {escape_html(target or '?')} is not in the list. See /users."
            self.dynamic_users.discard(target)
            for chat in [c for c, n in self.names.items() if n == target]:
                self.chats.discard(chat)
                self.muted.discard(chat)
                self.names.pop(chat, None)
            await self._save_chats()
            return f"✅ <b>{escape_html(target)}</b> removed and will no longer receive alerts."

        def users_panel():
            registered = set(self.names.values())
            lines = ["<b>👥 Access list</b>"]
            for name in sorted(self.allowed_users):
                state = "✅ registered" if name in registered else "(not started yet)"
                lines.append(f"• {escape_html(name)} — admin {state}")
            for name in sorted(self.dynamic_users):
                state = "✅ registered" if name in registered else "⏳ waiting for /start"
                lines.append(f"• {escape_html(name)} — {state}")
            rows = [[InlineKeyboardButton(text=f"❌ Remove {name}", callback_data=f"rmu:{name}")] for name in sorted(self.dynamic_users)[:25]]
            rows.append([InlineKeyboardButton(text="➕ Add user", callback_data="addu")])
            return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

        ADD_PROMPT = ("➕ Send the <b>@username</b> (or numeric Telegram id) of the person to allow.\n"
                      "Send /cancel to stop.")

        @router.message(Command("adduser"))
        async def adduser(message: Message, command: CommandObject) -> None:
            if not await admin_guard(message):
                return
            if not USER_RE.match(normalize_user(command.args)):
                await message.answer("Usage: <code>/adduser @username</code> (or a numeric Telegram id)")
                return
            await message.answer(await do_add(command.args or ""))

        @router.message(Command("removeuser"))
        async def removeuser(message: Message, command: CommandObject) -> None:
            if not await admin_guard(message):
                return
            await message.answer(await do_remove(command.args or ""))

        @router.message(Command("users"))
        @router.message(F.text.in_({"👥 Users", "➖ Remove user"}))
        async def users(message: Message) -> None:
            if not await admin_guard(message):
                return
            text, markup = users_panel()
            await message.answer(text, reply_markup=markup)

        @router.message(F.text == "➕ Add user")
        async def add_user_button(message: Message) -> None:
            if not await admin_guard(message):
                return
            self._pending_add.add(message.chat.id)
            await message.answer(ADD_PROMPT)

        @router.message(Command("cancel"))
        async def cancel(message: Message) -> None:
            if await guard(message):
                self._pending_add.discard(message.chat.id)
                await message.answer("Cancelled.")

        def callback_admin(query: CallbackQuery) -> bool:
            who, msg = query.from_user, query.message
            return bool(msg) and self.is_allowed(msg.chat.id, who.username, who.id) and self.is_admin(msg.chat.id, who.username, who.id)

        @router.callback_query(F.data == "addu")
        async def add_user_inline(query: CallbackQuery) -> None:
            if not callback_admin(query):
                await query.answer("Admins only.", show_alert=True)
                return
            self._pending_add.add(query.message.chat.id)
            await query.answer()
            await query.message.answer(ADD_PROMPT)

        @router.callback_query(F.data.startswith("rmu:"))
        async def remove_ask(query: CallbackQuery) -> None:
            if not callback_admin(query):
                await query.answer("Admins only.", show_alert=True)
                return
            name = query.data[4:]
            confirm = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Yes, remove", callback_data=f"rmy:{name}"),
                InlineKeyboardButton(text="✖ Cancel", callback_data="rmn"),
            ]])
            await query.message.edit_text(f"Remove <b>{escape_html(name)}</b> and stop their alerts?", reply_markup=confirm)
            await query.answer()

        @router.callback_query(F.data.startswith("rmy:"))
        async def remove_confirmed(query: CallbackQuery) -> None:
            if not callback_admin(query):
                await query.answer("Admins only.", show_alert=True)
                return
            result = await do_remove(query.data[4:])
            text, markup = users_panel()
            await query.message.edit_text(result + "\n\n" + text, reply_markup=markup)
            await query.answer("Done")

        @router.callback_query(F.data == "rmn")
        async def remove_cancelled(query: CallbackQuery) -> None:
            if not callback_admin(query):
                await query.answer("Admins only.", show_alert=True)
                return
            text, markup = users_panel()
            await query.message.edit_text(text, reply_markup=markup)
            await query.answer("Cancelled")

        @router.message(Command("help"))
        async def help_(message: Message) -> None:
            if await guard(message):
                await message.answer(HELP_FA if self.lang_of(message.chat.id) == "fa" else HELP, reply_markup=keyboard_for(message))

        @router.message(Command("hot"))
        @router.message(F.text == "🔥 Hot")
        async def hot(message: Message, command: CommandObject | None = None) -> None:
            if await guard(message):
                chain = chain_arg(command)
                rows = await self._hot(chain)
                await token_socials.prefetch([(r.get("chain"), r.get("address")) for r in rows[:10]])
                await message.answer(format_hot_list(rows, "🔥 Hot tokens" + (f" · {chain}" if chain else "")), reply_markup=list_buttons(rows))

        @router.message(Command("smart"))
        @router.message(F.text == "🧠 Smart money")
        async def smart(message: Message, command: CommandObject | None = None) -> None:
            if await guard(message):
                rows = await self._smart(chain_arg(command))
                await token_socials.prefetch([(r.get("chain"), r.get("address")) for r in rows[:10]])
                await message.answer(format_smart_list(rows), reply_markup=list_buttons(rows))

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
                    f"{token_links(t['chain'], t['token_address'], socials=False)}"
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

        async def inspect(address: str, chain: str | None = None) -> dict[str, Any]:
            from app.providers.gmgn import GmgnClient
            from app.services.inspector import inspect_token

            client = GmgnClient(
                command=self.settings.gmgn_cli_command,
                request_timeout_seconds=self.settings.gmgn_request_timeout_seconds,
                auto_install=False,
            )
            try:
                return await inspect_token(client, self.settings, address, chain)
            finally:
                await client.aclose()

        def parse_address(command: CommandObject | None) -> str | None:
            from app.services.inspector import address_kind

            text = ((command.args if command else "") or "").strip().split()
            return text[0] if text and address_kind(text[0]) else None

        @router.message(Command("check"))
        async def check(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            address = parse_address(command)
            if not address:
                await message.answer("Usage: <code>/check &lt;token contract address&gt;</code>")
                return
            await message.answer("🔎 Checking… (about 5-10 seconds)")
            try:
                report = await inspect(address)
            except Exception as exc:
                await message.answer(f"❌ Could not read that token: {escape_html(str(exc))[:200]}")
                return
            await message.answer(format_inspection(report), reply_markup=token_buttons(report.get("chain"), report.get("address")))

        async def send_chart(message: Message, found: dict[str, Any], resolutions: list[str]) -> None:
            """Candlestick image(s) with a trend read for the given timeframes; used by /chart and the chart buttons."""
            from aiogram.types import BufferedInputFile

            from app.providers.gmgn import GmgnClient
            from app.services.charts import get_chart, multi_timeframe, render_chart_png

            await message.answer("📈 Loading charts…")
            client = GmgnClient(
                command=self.settings.gmgn_cli_command,
                request_timeout_seconds=self.settings.gmgn_request_timeout_seconds, auto_install=False,
            )
            analyses: dict[str, dict] = {}
            try:
                for res in resolutions:
                    data = await get_chart(client, found["chain"], found["address"], res)
                    analyses[res] = data["analysis"]
                    title = f"{found.get('symbol') or short(found['address'])} · {found['chain']}"
                    png = render_chart_png(data["candles"], title, res)
                    note = data["analysis"]["notes"][0] if data["analysis"].get("notes") else ""
                    await message.answer_photo(
                        BufferedInputFile(png, filename=f"chart_{res}.png"),
                        caption=escape_html(f"{res}: {note}")[:1000],
                    )
            except Exception as exc:
                await message.answer(f"❌ Could not read the chart: {escape_html(str(exc))[:200]}")
                return
            finally:
                await client.aclose()
            lines = [f"<b>📈 {escape_html(str(found.get('symbol') or short(found['address'])))}</b> ({found['chain']})",
                     escape_html(multi_timeframe(analyses))]
            for res, a in analyses.items():
                if a.get("ok"):
                    lines.append(f"<b>{res}</b>: " + escape_html("; ".join(a["notes"][:4])))
            lines.append("<i>Description of the candles only, not a prediction or advice.</i>")
            await token_socials.prefetch([(found["chain"], found["address"])])
            lines.append(token_links(found["chain"], found["address"]))
            await message.answer("\n".join(lines)[:4000], reply_markup=token_buttons(found["chain"], found["address"]))

        @router.message(Command("chart"))
        async def chart(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return

            from app.services.charts import (
                RESOLUTIONS,
            )
            from app.services.inspector import resolve_token

            parts = ((command.args or "").strip().split())
            address = parse_address(command)
            wanted = [p.lower() for p in parts[1:] if p.lower() in RESOLUTIONS]
            if not address:
                await message.answer("Usage: <code>/chart &lt;contract&gt; [5m|15m|1h]</code>")
                return
            found = await resolve_token(address)
            if not found:
                await message.answer("❌ Could not find that contract on any supported network.")
                return
            await send_chart(message, found, wanted[:1] or list(TIMEFRAMES))

        @router.message(Command("signals"))
        async def signals(message: Message) -> None:
            if not await guard(message):
                return
            s = self.settings
            async with self._session_factory() as session:
                rows = (await session.scalars(
                    select(Alert).where(Alert.alert_type == "GMGN_WATCH_SIGNAL").order_by(Alert.created_at.desc()).limit(8)
                )).all()
            lines = [
                "<b>📡 Watchlist signals</b>",
                f"Rule: red candle ≤ -{s.watch_signal_dump_pct:g}% then green candle ≥ +{s.watch_signal_pump_pct:g}% "
                f"on {', '.join(s.watch_signal_timeframe_list)}.",
            ]
            lines += [format_alert_row(a) for a in rows] or ["No signals yet."]
            await message.answer("\n".join(lines))

        async def wallet_target(command: CommandObject | None) -> tuple[str, str | None] | None:
            parts = ((command.args if command else "") or "").split()
            if not parts or not re.fullmatch(r"[A-Za-z0-9]{20,100}", parts[0]):
                return None
            chain = parts[1].lower() if len(parts) > 1 else None
            return parts[0], chain if chain in CHAINS else None

        @router.message(Command("wallet"))
        async def wallet_cmd(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            target = await wallet_target(command)
            if not target:
                await message.answer("Usage: <code>/wallet &lt;address&gt; [chain]</code>")
                return
            from app.services import early_entries as ee_service
            from app.services import wallet_intel as wi_service

            address, chain = target
            async with self._session_factory() as session:
                try:
                    resolved = await wi_service.resolve_wallet_chain(session, address, chain)
                except wi_service.AmbiguousWallet as exc:
                    await message.answer(f"ℹ️ {escape_html(str(exc))}")
                    return
                except LookupError:
                    await message.answer("Unknown wallet. Send <code>/track &lt;address&gt; &lt;chain&gt;</code> to follow it.")
                    return
                wallet = await wi_service.get_wallet(session, resolved, address)
                report = await wi_service.compute_performance(session, wallet, persist=False)
                profile = {
                    "wallet": wi_service.wallet_dict(wallet),
                    "provider": await wi_service.provider_snapshots(session, wallet.chain, wallet.address),
                    "computed": {k: report[k] for k in ("windows", "unrealized", "coverage")},
                    "early_entries": await ee_service.wallet_entry_summary(session, wallet.chain, wallet.address),
                }
            await message.answer(format_wallet(profile))

        @router.message(Command("track"))
        async def track_cmd(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            target = await wallet_target(command)
            if not target or not target[1]:
                await message.answer("Usage: <code>/track &lt;address&gt; &lt;chain&gt;</code> (chain: sol, bsc, base, eth, robinhood)")
                return
            from app.services import wallet_intel as wi_service

            if target[1] not in self.settings.gmgn_chain_list:
                await message.answer(f"❌ {escape_html(target[1])} has no wallet data in the configured providers.")
                return
            async with self._session_factory() as session:
                await wi_service.set_tracked(session, target[1], target[0], True)
            await message.answer("⭐ Tracking started. Trades, PnL snapshots and positions sync within a few minutes; "
                                 f"then send <code>/wallet {escape_html(target[0])} {escape_html(target[1])}</code>.")

        @router.message(Command("untrack"))
        async def untrack_cmd(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            target = await wallet_target(command)
            if not target or not target[1]:
                await message.answer("Usage: <code>/untrack &lt;address&gt; &lt;chain&gt;</code>")
                return
            from app.services import wallet_intel as wi_service

            async with self._session_factory() as session:
                wallet = await wi_service.get_wallet(session, target[1], target[0])
                if wallet is None:
                    await message.answer("ℹ️ That wallet is not known.")
                    return
                await wi_service.set_tracked(session, target[1], target[0], False)
            await message.answer("✅ Stopped tracking (stored history is kept).")

        async def trades_view(address: str):
            """(message text, buttons) for the real trades of a token - used by /trades and the Trades button."""
            from app.analyzers import trade_quality
            from app.services import intelligence as intel_service

            async with self._session_factory() as session:
                try:
                    chain, stored = await intel_service.token_trades_raw(session, None, address)
                except ValueError as exc:
                    return f"ℹ️ {escape_html(str(exc))}", None
            if not stored:
                return "ℹ️ No smart-money or KOL wallet has traded this token yet, so there is nothing to list.", None
            real, filtered, counts = trade_quality.split(stored, self.settings.smart_money_min_trade_usd)
            rows = sorted(real, key=lambda t: t["traded_at"], reverse=True)
            items = [{"side": t["side"], "usd": t.get("amount_usd"), "wallet": t["wallet"], "wallet_name": t.get("wallet_name"),
                      "closes_position": t.get("is_open_or_close") == 1 and t["side"] == "sell"} for t in rows]
            symbol = next((t["token_symbol"] for t in stored if t.get("token_symbol")), None)
            return format_trades(symbol, chain, address, items, trade_quality.summarize(real, filtered, counts)), token_buttons(chain, address)

        @router.message(Command("app"))
        async def app_cmd(message: Message) -> None:
            if not await guard(message):
                return
            url = (self.settings.telegram_webapp_url or "").strip() if self.webapp_enabled else ""
            if not url.startswith("https://"):
                await message.answer("📱 The in-Telegram dashboard is not set up yet. The owner needs to set TELEGRAM_WEBAPP_URL to a public https address "
                                     "(see docs/telegram_miniapp.md).")
                return
            if message.chat.type != "private":
                await message.answer("🔒 Open the bot in a private chat and send /app there.")
                return
            from aiogram.types import WebAppInfo

            await message.answer("📱 <b>Token Radar dashboard</b>\nHot tokens, smart money, picks, good traders, wallets, signals and more - inside Telegram.",
                                 reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📊 Open dashboard", web_app=WebAppInfo(url=url))]]),
                                 parse_mode="HTML")

        @router.message(Command("lang"))
        async def lang_cmd(message: Message) -> None:
            if not await guard(message):
                return
            rows = [[InlineKeyboardButton(text="🇬🇧 English", callback_data="lang:en"), InlineKeyboardButton(text="🇮🇷 فارسی", callback_data="lang:fa")]]
            await message.answer("🌐 Choose the language of the messages / زبان پیام‌ها را انتخاب کنید", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

        @router.callback_query(F.data.startswith("lang:"))
        async def lang_pick(query: CallbackQuery) -> None:
            code = (query.data or "")[5:]
            chat = query.message.chat.id if query.message else None
            if code not in ("fa", "en") or chat is None or not self.is_allowed(chat, query.from_user.username, query.from_user.id):
                await query.answer()
                return
            self.langs[chat] = code
            await self._save_chats()
            await query.answer("✅")
            await query.message.answer("✅ زبان فارسی انتخاب شد. پیک‌ها، نتیجه‌ها، تاریخچه و راهنما حالا فارسی می‌آیند." if code == "fa"
                                       else "✅ English selected. Picks, results, history and help now come in English.")

        @router.message(Command("hype"))
        async def hype_cmd(message: Message) -> None:
            if not await guard(message):
                return
            from app.services import hype as hype_service

            async with self._session_factory() as session:
                data = await hype_service.ranking(session, limit=8)
            await message.answer(format_hype_fa(data) if self.lang_of(message.chat.id) == "fa" else format_hype(data), parse_mode="HTML")

        @router.message(Command("history"))
        async def history_cmd(message: Message) -> None:
            if not await guard(message):
                return
            from app.services import picks as picks_service

            async with self._session_factory() as session:
                data = await picks_service.history(session, "all", None, 10, 0)
            fa = self.lang_of(message.chat.id) == "fa"
            await message.answer(format_history_fa(data) if fa else format_history(data), parse_mode="HTML")

        @router.message(Command("picks"))
        async def picks_cmd(message: Message) -> None:
            if not await guard(message):
                return
            from sqlalchemy import select

            from app.database.models import Pick
            from app.services import picks as picks_service

            async with self._session_factory() as session:
                rows = (await session.scalars(select(Pick).where(Pick.status == "open").order_by(Pick.score.desc()))).all()
                record = await picks_service.track_record(session)
                items = [picks_service.pick_dict(p) for p in rows]
            fa = self.lang_of(message.chat.id) == "fa"
            await message.answer(format_picks_fa(items, record) if fa else format_picks(items, record))

        @router.message(Command("good"))
        async def good_cmd(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            from app.services import trader_db

            async with self._session_factory() as session:
                rows = await trader_db.good_traders(session, chain_arg(command))
            fa = self.lang_of(message.chat.id) == "fa"
            await message.answer(format_good_traders_fa(rows) if fa else format_good_traders(rows))

        @router.message(Command("trades"))
        async def trades_cmd(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            address = parse_address(command)
            if not address:
                await message.answer("Usage: <code>/trades &lt;token contract address&gt;</code>")
                return
            text, markup = await trades_view(address)
            await message.answer(text, reply_markup=markup)

        @router.message(Command("watch"))
        async def watch(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            address = parse_address(command)
            if not address:
                await message.answer("Usage: <code>/watch &lt;token contract address&gt;</code>")
                return
            from app.services import watchlist_service
            from app.services.inspector import resolve_token

            found = await resolve_token(address)
            if not found:
                await message.answer("❌ Could not find that contract on any supported network.")
                return
            async with self._session_factory() as session:
                await watchlist_service.add_token(
                    session, found["chain"], found["address"], found.get("symbol"), "added from Telegram",
                )
                await session.commit()
            await message.answer(
                f"⭐ <b>{escape_html(str(found.get('symbol') or ''))}</b> ({found['chain']}) added to the watchlist.\n"
                f"Run <code>/check {escape_html(found['address'])}</code> for the safety check."
            )

        @router.message(Command("unwatch"))
        async def unwatch(message: Message, command: CommandObject) -> None:
            if not await guard(message):
                return
            address = parse_address(command)
            if not address:
                await message.answer("Usage: <code>/unwatch &lt;token contract address&gt;</code>")
                return
            from app.services import watchlist_service

            removed = False
            async with self._session_factory() as session:
                for item in await watchlist_service.list_items(session):
                    if item.address.lower() == address.lower():
                        removed = await watchlist_service.remove_token(session, item.chain, item.address) or removed
                await session.commit()
            await message.answer("✅ Removed from the watchlist." if removed else "ℹ️ That token is not on the watchlist.")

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
                    f"{money(payload.get('market_cap_usd'))} · {token_links(item.chain, item.address, socials=False)}"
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

        self.extra_routes(router, guard, admin_guard)

        busy: set[tuple[int, str]] = set()

        @router.callback_query(F.data.startswith("t:"))
        async def token_button(query: CallbackQuery) -> None:
            """Check / Holders / Trades / chart buttons under a token message."""
            who, msg = query.from_user, query.message
            if msg is None or not self.is_allowed(msg.chat.id, who.username, who.id):
                await query.answer("You are not on the access list.", show_alert=True)
                return
            try:
                _, action, chain, address = (query.data or "").split(":", 3)
            except ValueError:
                await query.answer("Unknown button.")
                return
            from app.services.inspector import address_kind

            if chain not in CHAINS or address_kind(address) is None or action not in {"chk", "hol", "trd", "cm", "c5m", "c15m", "c1h"}:
                await query.answer("Unknown button.")
                return
            key = (msg.chat.id, query.data or "")
            if key in busy:
                await query.answer("Still working on that one…")
                return
            busy.add(key)
            try:
                await query.answer({"chk": "Checking…", "hol": "Loading holders…", "trd": "Loading trades…", "cm": "Pick a timeframe"}.get(action, "Loading chart…"))
                if action == "cm":
                    await msg.answer("📈 Which timeframe?", reply_markup=timeframe_buttons(chain, address))
                elif action == "trd":
                    text, markup = await trades_view(address)
                    await msg.answer(text, reply_markup=markup)
                elif action in ("chk", "hol"):
                    try:
                        report = await inspect(address, chain)
                    except Exception as exc:
                        await msg.answer(f"❌ Could not read that token: {escape_html(str(exc))[:200]}")
                        return
                    text = format_inspection(report) if action == "chk" else format_holders(report)
                    await msg.answer(text, reply_markup=token_buttons(chain, address))
                else:
                    await send_chart(msg, {"chain": chain, "address": address, "symbol": None}, [action[1:]])
            finally:
                busy.discard(key)

        @router.message()
        async def anything_else(message: Message) -> None:
            """Any other message (free text, unknown command, sticker ...) from someone who is not allowed gets the warning too."""
            who = message.from_user
            if who is None:
                return
            if not self.is_allowed(message.chat.id, who.username, who.id):
                await message.answer(self.denied_message(who.username, who.id))
            elif message.chat.id in self._pending_add and self.is_admin(message.chat.id, who.username, who.id) and message.text:
                self._pending_add.discard(message.chat.id)          # the admin tapped "Add user" and this is the username
                await message.answer(await do_add(message.text))

        dispatcher = Dispatcher()
        dispatcher.include_router(router)
        return dispatcher

    async def _set_menu_button(self, bot) -> None:
        """Put an "Open dashboard" button next to the message box of every chat with the bot (only with an https TELEGRAM_WEBAPP_URL)."""
        url = (self.settings.telegram_webapp_url or "").strip()
        if not self.webapp_enabled or not url.startswith("https://"):
            return
        try:
            from aiogram.types import MenuButtonWebApp, WebAppInfo

            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Dashboard", web_app=WebAppInfo(url=url)))
            LOGGER.info("Telegram menu button now opens the dashboard")
        except Exception as exc:
            LOGGER.warning("could not set the Telegram menu button: %s", type(exc).__name__)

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
            await self._set_menu_button(bot)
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
