from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.models import Base
from app.telegram.bot import TelegramHub
from app.telegram.formatter import (
    format_hot_list,
    format_smart_list,
    format_token_alert,
    money,
)

HOT = {
    "chain": "sol", "address": "Mint1111111111111111111111111111111111111111", "symbol": "<b>EVIL</b>",
    "heat": 81.4, "market_cap_usd": 1_250_000, "liquidity_usd": 90_000, "volume_usd": 3_000_000,
    "change_5m": 12.5, "change_1h": -3.0, "reasons": ["GMGN trending 5m #1"], "flags": ["bundlers 56%"],
    "smart_money": {"smart_buyers": 3, "kol_buyers": 1, "buy_usd": 4200, "level": "strong"},
}


def settings(**kw):
    return Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", **kw)


def test_money_formatting():
    assert money(1_250_000) == "$1.2M" and money(950) == "$950" and money(None) == "—"


def test_hot_list_escapes_html_and_includes_links():
    text = format_hot_list([HOT])
    assert "&lt;b&gt;EVIL&lt;/b&gt;" in text and "<b>EVIL</b>" not in text
    assert "gmgn.ai/sol/token/Mint" in text and "dexscreener.com/solana/Mint" in text
    assert "bundlers 56%" in text and "3 smart + 1 KOL" in text


def test_empty_lists_have_friendly_text():
    assert "Nothing yet" in format_hot_list([])
    assert "No smart-money" in format_smart_list([])


def test_token_alert_message():
    msg = format_token_alert("GMGN_SMART_MONEY", {"text": "cluster <3>", "chain": "bsc", "address": "0xabc"})
    assert "SMART MONEY" in msg and "&lt;3&gt;" in msg and "gmgn.ai/bsc/token/0xabc" in msg


def test_access_control():
    open_hub = TelegramHub(settings(telegram_bot_token="t"))
    assert open_hub.is_allowed(1, None)
    owner = TelegramHub(settings(telegram_bot_token="t", telegram_chat_id="42"))
    assert owner.is_allowed(42, "x") and not owner.is_allowed(7, "x")
    restricted = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="@alice, other"))
    assert restricted.is_allowed(5, "alice") and restricted.is_allowed(6, "Other")
    assert not restricted.is_allowed(7, "stranger") and not restricted.is_allowed(7, None)


async def test_send_broadcasts_to_unmuted_chats_only():
    hub = TelegramHub(settings(telegram_bot_token="t"))
    hub.chats, hub.muted = {1, 2, 3}, {2}
    sent = []

    class FakeBot:
        async def send_message(self, chat, text, **kwargs):
            sent.append((chat, kwargs.get("parse_mode")))

    hub._bot = FakeBot()
    assert await hub.send("hi", html=True)
    assert sorted(c for c, _ in sent) == [1, 3] and all(mode == "HTML" for _, mode in sent)
    hub.chats = set()
    assert not await hub.send("nobody")


async def test_disabled_hub_never_sends_and_chats_persist():
    assert not await TelegramHub(settings()).send("x")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    hub = TelegramHub(settings(telegram_bot_token="t"), factory)
    hub.chats, hub.muted = {10, 11}, {11}
    await hub._save_chats()
    fresh = TelegramHub(settings(telegram_bot_token="t"), factory)
    await fresh.load_chats()
    assert fresh.chats == {10, 11} and fresh.muted == {11}
    assert fresh.build_dispatcher() is not None
    await engine.dispose()
