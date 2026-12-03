import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.models import Alert, Base
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services import watchlist_service
from app.services.alert_service import AlertService
from app.services.watch_signals import SignalScanner, find_dump_pump, signal_text
from app.telegram.bot import TelegramHub
from app.telegram.formatter import format_token_alert
from tests.unit.test_telegram_hub import Conversation
from tests.unit.test_telegram_hub import settings as hub_settings

NOW = 1_700_100_000
STEP = 300


def c(i, o, close, n_total=10):
    """Candle i of n_total, the last one ending just before NOW."""
    t = NOW - (n_total - i) * STEP
    return {"t": t, "o": o, "c": close, "h": max(o, close) * 1.01, "l": min(o, close) * 0.99, "v": 1.0}


def flat(n, price=1.0):
    return [c(i, price, price, n) for i in range(n)]


def with_pattern(drop=-12.0, rise=14.0, n=10):
    candles = flat(n)
    p = 1.0
    candles[-2] = {**candles[-2], "o": p, "c": p * (1 + drop / 100)}
    low = candles[-2]["c"]
    candles[-1] = {**candles[-1], "o": low, "c": low * (1 + rise / 100)}
    return candles


def test_dump_then_pump_is_found_with_exact_numbers():
    (event,) = find_dump_pump(with_pattern(-12, 14), now=NOW, resolution_seconds=STEP)
    assert event["dump_pct"] == pytest.approx(-12.0) and event["pump_pct"] == pytest.approx(14.0)
    assert event["forming"] is False  # the pump candle ended before NOW
    (forming,) = find_dump_pump(with_pattern(), now=NOW - 100, resolution_seconds=STEP)
    assert forming["forming"] is True


def test_thresholds_are_inclusive_and_configurable():
    assert find_dump_pump(with_pattern(-10, 10), now=NOW)  # exactly 10% / 10%
    assert not find_dump_pump(with_pattern(-9.9, 14), now=NOW)  # drop too small
    assert not find_dump_pump(with_pattern(-12, 9.9), now=NOW)  # pump too small
    assert find_dump_pump(with_pattern(-6, 7), dump_pct=5, pump_pct=5, now=NOW)


def test_only_a_red_candle_directly_followed_by_a_green_one_counts():
    only_dump = flat(10)
    only_dump[-1] = {**only_dump[-1], "o": 1.0, "c": 0.85}
    assert not find_dump_pump(only_dump, now=NOW)
    pump_after_green = flat(10)
    pump_after_green[-2] = {**pump_after_green[-2], "o": 1.0, "c": 1.05}
    pump_after_green[-1] = {**pump_after_green[-1], "o": 1.05, "c": 1.3}
    assert not find_dump_pump(pump_after_green, now=NOW)
    gap = with_pattern()
    gap[-1] = {**gap[-1], "o": gap[-1]["o"], "c": gap[-1]["o"]}  # the candle after the dump is flat
    gap[-3] = {**gap[-3], "o": 1.0, "c": 1.2}                    # ...and a pump comes later, not next
    assert not find_dump_pump(gap, now=NOW)


def test_only_recent_pairs_are_examined():
    candles = flat(12)
    candles[2] = {**candles[2], "o": 1.0, "c": 0.8}
    candles[3] = {**candles[3], "o": 0.8, "c": 1.0}  # an old pattern: already history
    assert find_dump_pump(candles, lookback=3, now=NOW) == []
    assert find_dump_pump(candles, lookback=12, now=NOW)


def test_text_and_telegram_message():
    (event,) = find_dump_pump(with_pattern(), now=NOW)
    text = signal_text("HADES", "15m", event)
    assert "HADES 15m" in text and "-12.0%" in text and "+14.0%" in text and "candle closed" in text
    message = format_token_alert("GMGN_WATCH_SIGNAL", {"text": text, "chain": "robinhood", "address": "0xabc"})
    assert "📡" in message and "WATCH SIGNAL" in message and "gmgn.ai/robinhood/token/0xabc" in message


def test_timeframe_setting_parsing():
    base = {"_env_file": None, "database_url": "sqlite+aiosqlite:///:memory:"}
    assert Settings(**base, watch_signal_timeframes="5m, 1h ,junk,5m").watch_signal_timeframe_list == ["5m", "1h"]
    assert Settings(**base, watch_signal_timeframes="nope").watch_signal_timeframe_list == ["5m", "15m", "1h"]


class FakeNotifier:
    def __init__(self):
        self.texts, self.photos = [], []

    async def send(self, message, html=False, chat_ids=None):
        self.texts.append(message)
        return True

    async def send_photo(self, png, caption=""):
        self.photos.append((png[:8], caption))
        return True


class FakeKline(GmgnClient):
    def __init__(self, signal_for=None, error=None):
        super().__init__(auto_install=False)
        self.signal_for, self.error, self.calls = signal_for or set(), error, []

    async def market_kline(self, chain, address, resolution="1m", since=None, until=None):
        self.calls.append((chain, address, resolution))
        if self.error:
            raise self.error
        step = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}[resolution]
        import time as _t

        now = int(_t.time())
        n = 30
        rows = []
        for i in range(n):
            o = c_price = 1.0
            if (address, resolution) in self.signal_for and i == n - 2:
                c_price = 0.85
            if (address, resolution) in self.signal_for and i == n - 1:
                o, c_price = 0.85, 0.85 * 1.15
            rows.append({"time": (now - (n - i) * step) * 1000, "open": str(o), "close": str(c_price),
                         "high": str(max(o, c_price) * 1.01), "low": str(min(o, c_price) * .99), "volume": "5"})
        return rows


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol,robinhood,elysium",
                    watch_signal_budget=6)


async def seed(factory):
    async with factory() as session:
        await watchlist_service.add_token(session, "robinhood", "0xHADES", "HADES")
        await watchlist_service.add_token(session, "sol", "SolMoon", "MOON")
        await watchlist_service.add_token(session, "elysium", "0xELYS", "ELYS")  # not on GMGN
        await session.commit()


async def test_scanner_raises_one_signal_with_a_chart_and_respects_the_budget(db):
    await seed(db)
    notifier = FakeNotifier()
    alerts = AlertService(notifier=notifier)
    client = FakeKline(signal_for={("0xHADES", "15m")})
    scanner = SignalScanner()
    async with db() as session:
        first = await scanner.scan(session, SETTINGS, client, alerts)
        # 2 GMGN tokens x 4 timeframes = 8 due pairs, budget 6: the rest wait for the next pass
        assert first["checked"] == 6 and len(client.calls) == 6
        assert not any(call[1] == "0xELYS" for call in client.calls)
        second = await scanner.scan(session, SETTINGS, client, alerts)
        assert second["checked"] == 2  # the 2 pairs left over; nothing is re-checked before its interval
        total = first["signals"] + second["signals"]
        assert total == 1
    assert len(notifier.texts) == 1 and "WATCH SIGNAL" in notifier.texts[0] and "15m candle: red" in notifier.texts[0]
    assert len(notifier.photos) == 1 and notifier.photos[0][0] == b"\x89PNG\r\n\x1a\n"


async def test_the_same_pump_candle_never_alerts_twice(db):
    await seed(db)
    notifier = FakeNotifier()
    alerts = AlertService(notifier=notifier)
    client = FakeKline(signal_for={("0xHADES", "5m")})
    scanner = SignalScanner()
    async with db() as session:
        await scanner.scan(session, SETTINGS, client, alerts)
        scanner.last_checked.clear()  # force a re-check of everything
        await scanner.scan(session, SETTINGS, client, alerts)
        scanner.last_checked.clear()
        await scanner.scan(session, SETTINGS, client, alerts)
    assert len(notifier.texts) == 1 and len(notifier.photos) == 1
    async with db() as session:
        from sqlalchemy import select

        rows = (await session.scalars(select(Alert).where(Alert.alert_type == "GMGN_WATCH_SIGNAL"))).all()
    assert len(rows) == 1 and rows[0].payload["resolution"] == "5m" and rows[0].payload["pump_pct"] > 10


async def test_rate_limit_stops_the_pass_instead_of_hammering_gmgn(db):
    await seed(db)
    client = FakeKline(error=GmgnProviderError("GMGN rate limit active: wait 30s"))
    async with db() as session:
        result = await SignalScanner().scan(session, SETTINGS, client, AlertService())
    assert result == {"checked": 0, "signals": 0, "errors": 1} and len(client.calls) == 1


async def test_disabled_and_other_errors(db):
    await seed(db)
    off = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", watch_signals_enabled=False)
    async with db() as session:
        assert await SignalScanner().scan(session, off, FakeKline(), AlertService()) == {"checked": 0, "signals": 0, "errors": 0}
        client = FakeKline(error=GmgnProviderError("timeout"))
        result = await SignalScanner().scan(session, SETTINGS, client, AlertService())
    assert result["errors"] == 6 and result["checked"] == 0  # a plain error does not stop the pass


async def test_signals_command_lists_rule_and_recent_signals(db, monkeypatch):
    hub = TelegramHub(hub_settings(telegram_bot_token="t", telegram_allowed_users="boss_user"), db)
    async with db() as session:
        session.add(Alert(alert_type="GMGN_WATCH_SIGNAL", event_key="k1", payload={
            "text": "HADES 15m: red candle -12.0% then a +14.0% pump", "chain": "robinhood", "address": "0xabc"}))
        await session.commit()
    chat = Conversation(monkeypatch, hub)
    reply = await chat.say("boss_user", "/signals")
    assert "red candle ≤ -10%" in reply and "HADES 15m" in reply and "5m, 15m, 1h, 4h" in reply
    assert "private" in (await chat.say("stranger_x", "/signals")).lower()
