from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import Base
from app.services import inspector, watchlist_service
from app.telegram.bot import TelegramHub
from app.telegram.formatter import format_inspection
from tests.unit.test_telegram_hub import Conversation, settings

SOL = "GXjSWDoMQkDEbhon9ALxz8chUUsVKg3x8V3NajjDpump"

REPORT = {
    "chain": "sol", "address": SOL, "symbol": "<MOON>", "name": "Moon", "price_usd": 0.00025,
    "market_cap_usd": 300000, "liquidity_usd": 50000, "volume_24h_usd": 4_000_000, "holder_count": 3349,
    "security": {"honeypot": 0, "buy_tax": "0"},
    "verdict": {"level": "caution", "label": "CAUTION - check manually", "reasons": ["bundler wallets hold 34%"]},
    "holders": {
        "risk": {"score": 20, "level": "caution", "reasons": ["+20 bundler wallets hold 34%"]},
        "metrics": {"top10_pct": 0.136, "bundler_pct": 0.34, "received_pct": 0.116, "bought_pct": 0.4,
                    "largest_cluster_pct": 0.04, "largest_cluster_wallets": 9},
        "nodes": [
            {"rank": 1, "address": "Pool" + "1" * 40, "pct": 0.1, "roles": ["pool"], "origin": "pool", "received_from": None},
            {"rank": 2, "address": "Wallet" + "2" * 38, "pct": 0.03, "roles": ["bundler"], "origin": "received",
             "received_from": "Sender" + "3" * 38},
            {"rank": 3, "address": "Wallet" + "4" * 38, "pct": 0.02, "roles": [], "origin": "bought", "received_from": None},
        ],
    },
}


def test_inspection_message_is_escaped_and_complete():
    text = format_inspection(REPORT)
    assert "&lt;MOON&gt;" in text and "<MOON>" not in text
    assert "Holders: <b>3349</b>" in text and "Bubblemap risk" in text
    assert "received from" in text and "bought" in text and "gmgn.ai/sol/token/" in text
    assert len(text) < 4096
    assert "pool/LP" not in text  # pools are not listed as people


async def test_check_and_watch_commands(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    hub = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"), factory)

    async def fake_inspect(client, s, address, chain=None, **kw):
        if address != SOL:
            raise ValueError("unknown")
        return REPORT

    async def fake_resolve(address):
        return {"chain": "sol", "address": address, "symbol": "MOON"} if address == SOL else None

    monkeypatch.setattr(inspector, "inspect_token", fake_inspect)
    monkeypatch.setattr(inspector, "resolve_token", fake_resolve)
    chat = Conversation(monkeypatch, hub)

    assert "Usage" in await chat.say("boss_user", "/check")
    assert "Usage" in await chat.say("boss_user", "/check not-an-address")
    await chat.say("boss_user", f"/check {SOL}")
    assert any("Bubblemap risk" in r for r in chat.replies)
    assert "private" in (await chat.say("stranger_x", f"/check {SOL}")).lower()

    assert "added to the watchlist" in await chat.say("boss_user", f"/watch {SOL}")
    async with factory() as session:
        items = await watchlist_service.list_items(session)
    assert [(i.chain, i.address) for i in items] == [("sol", SOL)]

    assert "Removed" in await chat.say("boss_user", f"/unwatch {SOL}")
    assert "not on the watchlist" in await chat.say("boss_user", f"/unwatch {SOL}")
    await engine.dispose()
