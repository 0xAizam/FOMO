import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import Signal
from app.services import bot_crypto
from app.services import bots as svc
from app.telegram import platform
from app.telegram.platform import BotManager, PlatformBotHub

TOKEN = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
TOKEN2 = "987654321:ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210"
SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    started, sent = [], []

    async def fake_polling(self):
        started.append((self.bot_id, self._token))
        await asyncio.sleep(3600)

    async def fake_send(self, text, html=False, chat_ids=None, token=None):
        sent.append((self.bot_id, chat_ids, text))
        return True

    async def fake_close(self):
        return None

    monkeypatch.setattr(PlatformBotHub, "run_polling", fake_polling)
    monkeypatch.setattr(PlatformBotHub, "send", fake_send)
    monkeypatch.setattr(PlatformBotHub, "aclose", fake_close)
    return started, sent


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'mgr.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_manager_starts_stops_and_rotates_bots(factory, isolated):
    started, _ = isolated
    manager = BotManager(SETTINGS, factory)
    async with factory() as s:
        one = await svc.add_bot(s, "One", TOKEN)
        two = await svc.add_bot(s, "Two", TOKEN2)
    await manager.sync()
    await asyncio.sleep(0)
    assert sorted(b for b, _ in started) == sorted([one.id, two.id]) and {t for _, t in started} == {TOKEN, TOKEN2}
    await manager.sync()
    assert len(started) == 2                                        # unchanged bots are not restarted
    async with factory() as s:
        await svc.set_enabled(s, two.id, False)
    await manager.sync()
    assert list(manager.hubs) == [one.id]
    async with factory() as s:
        await svc.delete_bot(s, one.id)
    await manager.sync()
    assert manager.hubs == {}
    for task in manager._tasks.values():
        task.cancel()


async def test_manager_reports_an_unreadable_token_instead_of_crashing(factory, tmp_path, monkeypatch):
    async with factory() as s:
        bot = await svc.add_bot(s, "One", TOKEN)
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "different.key")   # the key was lost
    manager = BotManager(SETTINGS, factory)
    await manager.sync()
    assert manager.hubs == {}
    async with factory() as s:
        assert "cannot be decrypted" in (await svc.get_bot(s, bot.id)).last_error


async def test_manager_delivers_rules_through_the_right_bot(factory, isolated):
    _, sent = isolated
    manager = BotManager(SETTINGS, factory)
    async with factory() as s:
        bot = await svc.add_bot(s, "One", TOKEN)
        user = await svc.add_user(s, bot.id, "friend_one", "viewer")
        user.chat_id = 555
        rule = await svc.add_rule(s, bot.id, "r", "consensus_signal", {"min_level": "weak"})
        rule.created_at = datetime.now(UTC) - timedelta(hours=1)
        s.add(Signal(signal_key="x", chain="sol", token_address="TOKX", token_symbol="TX", detected_at=datetime.now(UTC),
                     level="strong", score=70, independent_buyers=3, entry_price=1, status="pending"))
        await s.commit()
    await manager.sync()
    stats = await manager.deliver()
    assert stats["sent"] == 1 and sent[0][0] == bot.id and sent[0][1] == [555] and "CONSENSUS SIGNAL" in sent[0][2]
    assert (await manager.deliver())["sent"] == 0
    for task in manager._tasks.values():
        task.cancel()
    assert platform.SYNC_SECONDS > 0
