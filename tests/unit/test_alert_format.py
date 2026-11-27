import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import Base
from app.services.alert_service import AlertService


class FakeNotifier:
    def __init__(self):
        self.sent: list[tuple[str, bool]] = []

    async def send(self, message, html=False, chat_ids=None):
        self.sent.append((message, html))
        return True


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


WATCH = {"type": "GMGN_WATCHLIST_MOVE", "chain": "robinhood", "address": "0x" + "a" * 40, "symbol": "HADES",
         "text": "Watchlist HADES is moving · 5m +0.04% · 1h +74.10% · price 0.00014421"}


async def test_watchlist_move_is_a_token_alert_not_a_fake_whale_alert(session):
    notifier = FakeNotifier()
    service = AlertService(notifier=notifier)
    alert = await service.create_provider_alert(session, dict(WATCH), event_id="w1")
    await session.commit()
    message, html = notifier.sent[0]
    assert html is True and "WATCHLIST MOVE" in message and "HADES" in message and "⭐" in message
    assert "WHALE ALERT" not in message and "@unknown" not in message
    assert "gmgn.ai/robinhood/token/" in message
    assert alert.alert_type == "GMGN_WATCHLIST_MOVE" and alert.sent_at is not None


async def test_same_event_id_alerts_only_once(session):
    notifier = FakeNotifier()
    service = AlertService(notifier=notifier)
    assert await service.create_provider_alert(session, dict(WATCH), event_id="watch:robinhood:x:2026112801")
    assert await service.create_provider_alert(session, dict(WATCH), event_id="watch:robinhood:x:2026112801") is None
    assert len(notifier.sent) == 1


async def test_a_token_alert_with_another_type_prefix_still_uses_the_token_format(session):
    notifier = FakeNotifier()
    service = AlertService(notifier=notifier)
    payload = {"type": "SOMETHING_NEW", "chain": "sol", "address": "So" + "1" * 40, "text": "hello token"}
    await service.create_provider_alert(session, payload, event_id="x1")
    assert "WHALE ALERT" not in notifier.sent[0][0] and "hello token" in notifier.sent[0][0]
