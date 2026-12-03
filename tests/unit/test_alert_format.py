import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import Alert, Base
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


def test_alert_shows_market_cap_and_one_metric_per_line():
    from app.telegram.formatter import format_token_alert
    from app.telegram.formatter_fa import format_token_alert_fa
    payload = {"type": "GMGN_WATCHLIST_MOVE", "chain": "sol", "address": "Tok1111111111111111111111111111111111111111", "symbol": "QQ",
               "text": "Watchlist QQ is moving · 5m +3.00% · 1h -2.00% · price 0.0001", "usdValue": 9000,
               "market": {"market_cap_usd": 1_250_000, "price_usd": 0.00001234, "liquidity_usd": 80_000, "volume_usd": 9000,
                          "change_5m": 3.0, "change_1h": -2.0}}
    lines = format_token_alert("GMGN_WATCHLIST_MOVE", payload).split(chr(10))
    assert any(x.startswith("💰 Market cap: <b>$1.2") for x in lines)
    assert any(x.startswith("💵 Price: <code>$0.00001234") for x in lines)
    assert "⏱ 5 min: 🟢 <b>+3.0%</b>" in lines and "🕐 1 hour: 🔴 <b>-2.0%</b>" in lines   # each change on its own line
    fa = format_token_alert_fa("GMGN_WATCHLIST_MOVE", payload)
    assert "ارزش بازار" in fa and "۵ دقیقه" in fa and "۱ ساعت" in fa


def test_price_text_keeps_tiny_prices_readable():
    from app.telegram.formatter import price_text
    assert price_text(0.00001234) == "$0.00001234" and price_text(2.5) == "$2.5" and price_text(None) == "—"


async def test_alert_without_a_stored_market_cap_gets_the_live_one(session, monkeypatch):
    async def live(chain, address):
        return {"market_cap_usd": 146_496, "price_usd": 0.0001543, "liquidity_usd": 32_437, "change_5m": 12.6, "change_1h": 69.3}
    monkeypatch.setattr(AlertService, "_live_market", staticmethod(live))
    notifier = FakeNotifier()
    payload = {"type": "GMGN_SMART_MONEY", "chain": "sol", "address": "Imp1111111111111111111111111111111111111pump", "symbol": "Impeach",
               "text": "Smart money cluster", "details": {"smart_buyers": 4, "kol_buyers": 0, "buy_usd": 524, "span_minutes": 4.4, "level": "strong"},
               "market": {"price_usd": 0.0001278}}
    await AlertService(notifier=notifier).create_provider_alert(session, payload, event_id="sm1")
    message = notifier.sent[0][0]
    await session.commit()
    stored = (await session.scalars(__import__("sqlalchemy").select(Alert))).all()[-1]
    await session.refresh(stored)
    assert stored.payload["market"]["market_cap_usd"] == 146_496          # what was sent is what is stored
    assert "💰 Market cap: <b>$146" in message and "💵 Price: <code>$0.0001543" in message and "⏱ 5 min" in message


def test_smart_money_cluster_market_cap_comes_from_gmgn_supply_and_the_newest_price():
    from app.services.smart_money import _cluster_market, _note_supply
    book: dict = {}
    supply = {"total_supply": "1000000000"}
    _note_supply(book, "sol", {"base_address": "Tok", "price_usd": 0.0002, "timestamp": 20, "base_token": supply})
    _note_supply(book, "sol", {"base_address": "Tok", "price_usd": 0.0001, "timestamp": 10, "base_token": supply})   # older: ignored
    _note_supply(book, "sol", {"base_address": "Bad", "price_usd": 0.1, "timestamp": 30, "base_token": {}})          # no supply: nothing
    assert _cluster_market(book, {"chain": "sol", "address": "Tok"}) == {"price_usd": 0.0002, "market_cap_usd": 200_000}
    assert _cluster_market(book, {"chain": "sol", "address": "Bad", "avg_buy_price_usd": 0.1}) == {"price_usd": 0.1}
