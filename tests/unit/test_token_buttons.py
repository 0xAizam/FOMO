"""Buttons under every token message: Check, Holders, Trades and the chart timeframes."""

from datetime import UTC, datetime, timedelta

from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app.services.alert_service import AlertService
from app.services.inspector import analyze_holders
from app.telegram import bot as bot_module
from app.telegram.bot import TelegramHub
from app.telegram.formatter import (
    callback_data,
    format_holders,
    list_buttons,
    timeframe_buttons,
    token_buttons,
)
from tests.unit.test_telegram_hub import settings

EVM = "0x" + "ab" * 20
SOL = "So11111111111111111111111111111111111111112"


def labels(markup):
    return [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard]


# ---------------------------------------------------------------- the keyboards themselves

def test_token_buttons_have_check_holders_trades_and_three_timeframes():
    rows = labels(token_buttons("sol", SOL))
    assert [t for t, _ in rows[0]] == ["🔍 Check", "👥 Holders", "🧾 Trades"]
    assert [t for t, _ in rows[1]] == ["📈 5m", "📈 15m", "📈 1h"]
    assert rows[0][0][1] == f"t:chk:sol:{SOL}" and rows[1][1][1] == f"t:c15m:sol:{SOL}"
    assert token_buttons(None, SOL) is None and token_buttons("sol", None) is None


def test_every_callback_fits_telegrams_64_byte_limit_on_every_chain():
    for chain in ("sol", "bsc", "base", "eth", "robinhood", "elysium", "arc", "stable"):
        address = SOL if chain == "sol" else EVM
        for row in token_buttons(chain, address).inline_keyboard:
            for b in row:
                assert len(b.callback_data.encode()) <= 64, (chain, b.callback_data)
    assert callback_data("chk", "robinhood", "x" * 80) is None                    # too long: no button instead of a broken one


def test_list_buttons_give_one_row_per_token_and_a_chart_menu():
    rows = [{"chain": "sol", "address": SOL, "symbol": "AAA"}, {"chain": "bsc", "address": EVM, "symbol": None}, {"chain": "sol", "address": None}]
    kb = labels(list_buttons(rows))
    assert len(kb) == 2 and kb[0][0][0] == "🔍 AAA" and [t for t, _ in kb[0][1:]] == ["👥", "🧾", "📈"]
    assert kb[0][3][1] == f"t:cm:sol:{SOL}" and kb[1][0][0].startswith("🔍 0xabab")
    assert list_buttons([]) is None and len(list_buttons([{"chain": "sol", "address": SOL}] * 20).inline_keyboard) == 6
    assert [t for t, _ in labels(timeframe_buttons("sol", SOL))[0]] == ["📈 5m", "📈 15m", "📈 1h"]


# ---------------------------------------------------------------- where the buttons are sent

class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append({"chat": chat, "text": text, "markup": kw.get("reply_markup")})


async def test_hub_send_adds_buttons_only_when_given_a_token():
    hub = TelegramHub(settings(telegram_bot_token="t"))
    hub.chats = {1}
    hub._bot = FakeBot()
    assert hub.supports_buttons is True
    await hub.send("plain", html=True)
    await hub.send("token message", html=True, token=("sol", SOL))
    assert hub._bot.sent[0]["markup"] is None
    assert labels(hub._bot.sent[1]["markup"])[0][0][1] == f"t:chk:sol:{SOL}"


class Notifier:
    def __init__(self, buttons):
        self.calls, self.supports_buttons = [], buttons

    async def send(self, message, html=False, chat_ids=None, **kw):
        self.calls.append(kw)
        return True


async def test_token_alerts_carry_the_token_to_the_notifier_when_it_supports_buttons(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database.migrate import ensure_schema

    url = f"sqlite+aiosqlite:///{tmp_path / 'a.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    event = {"type": "GMGN_HOT_TOKEN", "chain": "sol", "address": SOL, "symbol": "AAA", "text": "heat 70"}
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        with_buttons, without = Notifier(True), Notifier(False)
        await AlertService(notifier=with_buttons).create_provider_alert(s, dict(event), event_id="1")
        await AlertService(notifier=without).create_provider_alert(s, dict(event), event_id="2")
        await s.commit()
    assert with_buttons.calls == [{"token": ("sol", SOL)}] and without.calls == [{}]       # a plain notifier is never given an unknown argument
    await engine.dispose()


# ---------------------------------------------------------------- pressing the buttons

REPORT = {"chain": "sol", "address": SOL, "symbol": "AAA", "name": "Aaa", "holder_count": 321, "price_usd": 0.5, "market_cap_usd": 1e6,
          "liquidity_usd": 1e5, "volume_24h_usd": 5e4, "security": {}, "verdict": {"level": "caution", "label": "CAUTION", "reasons": ["x"]},
          "gate": {"status": "ok", "reasons": []}, "holders_error": None,
          "holders": analyze_holders([
              {"address": "A" * 40, "amount_percentage": 0.12, "tags": [], "maker_token_tags": [], "transfer_in": True, "token_transfer_in": {"address": "S" * 40}},
              {"address": "B" * 40, "amount_percentage": 0.08, "tags": [], "maker_token_tags": [], "buy_volume_cur": 100},
              {"address": "C" * 40, "amount_percentage": 0.05, "tags": [], "maker_token_tags": ["bundler"], "buy_volume_cur": 50}])}


class Clicker:
    def __init__(self, monkeypatch, hub):
        self.hub, self.bot = hub, Bot(f"123456:{'A' * 35}")
        self.dispatcher = hub.build_dispatcher()
        self.sent, self.toasts, self.photos, self.inspected, self._id = [], [], [], [], 0

        async def answer(message_self, text, **kw):
            self.sent.append({"text": text, "markup": kw.get("reply_markup")})

        async def cb_answer(query_self, text=None, show_alert=None, **kw):
            self.toasts.append((text, show_alert))

        monkeypatch.setattr(Message, "answer", answer)
        monkeypatch.setattr(CallbackQuery, "answer", cb_answer)

    def press(self, username, data):
        async def go():
            self._id += 1
            uid = abs(hash(username)) % 10**9 + 10**6
            message = Message(message_id=self._id, date=datetime.now(UTC), text="x", chat=Chat(id=uid, type="private"),
                              from_user=User(id=uid, is_bot=True, first_name="bot"))
            query = CallbackQuery(id=str(self._id), from_user=User(id=uid, is_bot=False, first_name="x", username=username), chat_instance="c",
                                  message=message, data=data)
            self.sent.clear(), self.toasts.clear()
            await self.dispatcher.feed_update(self.bot, Update(update_id=self._id, callback_query=query))

        return go()


def hub():
    h = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"))
    return h


async def test_check_and_holders_buttons_inspect_that_exact_token(monkeypatch):
    calls = []

    async def fake_inspect(client, cfg, address, chain=None, holders_limit=100):
        calls.append((address, chain))
        return REPORT

    monkeypatch.setattr("app.services.inspector.inspect_token", fake_inspect)
    c = Clicker(monkeypatch, hub())
    await c.press("boss_user", f"t:chk:sol:{SOL}")
    assert calls == [(SOL, "sol")] and "AAA" in c.sent[0]["text"] and c.toasts[0][0] == "Checking…"
    assert labels(c.sent[0]["markup"])[0][1][0] == "👥 Holders"                     # the result has the buttons too: keep exploring
    await c.press("boss_user", f"t:hol:sol:{SOL}")
    text = c.sent[0]["text"]
    assert "Holders · AAA" in text and "321 holders" in text and "Received, not bought" in text and "12.0%" in text
    assert "from <code>SSSSSS…SSSS</code>" in text and "bundler" in text and "Biggest holders" in text


async def test_chart_buttons_ask_for_exactly_the_chosen_timeframe(monkeypatch):
    asked = []

    async def fake_chart(client, chain, address, res):
        asked.append((chain, address, res))
        raise RuntimeError("stop after the request")

    monkeypatch.setattr("app.services.charts.get_chart", fake_chart)
    c = Clicker(monkeypatch, hub())
    for button, res in (("c5m", "5m"), ("c15m", "15m"), ("c1h", "1h")):
        await c.press("boss_user", f"t:{button}:sol:{SOL}")
        assert asked[-1] == ("sol", SOL, res)
    assert [a[2] for a in asked] == ["5m", "15m", "1h"]
    assert "Could not read the chart" in c.sent[-1]["text"]


async def test_chart_menu_button_offers_the_timeframes(monkeypatch):
    c = Clicker(monkeypatch, hub())
    await c.press("boss_user", f"t:cm:bsc:{EVM}")
    assert "Which timeframe" in c.sent[0]["text"]
    assert [d for _, d in labels(c.sent[0]["markup"])[0]] == [f"t:c5m:bsc:{EVM}", f"t:c15m:bsc:{EVM}", f"t:c1h:bsc:{EVM}"]


async def test_trades_button_shows_the_real_trades(monkeypatch, tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database.migrate import ensure_schema
    from app.database.models import SmartMoneyTrade

    url = f"sqlite+aiosqlite:///{tmp_path / 't.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        s.add(SmartMoneyTrade(trade_key="k1", chain="sol", source="smartmoney", wallet="W1", side="buy", token_address=SOL, token_symbol="AAA",
                              amount_usd=900, price_usd=1.0, is_open_or_close=0, tx_hash="t1", wallet_tags=["smart_degen"],
                              traded_at=datetime.now(UTC) - timedelta(minutes=5)))
        await s.commit()
    h = hub()
    h._session_factory = factory
    c = Clicker(monkeypatch, h)
    await c.press("boss_user", f"t:trd:sol:{SOL}")
    assert "Real trades" in c.sent[0]["text"] and "1</b> real trades" in c.sent[0]["text"] and labels(c.sent[0]["markup"])[0][0][0] == "🔍 Check"
    await engine.dispose()


async def test_strangers_and_forged_buttons_are_refused(monkeypatch):
    called = []

    async def fake_inspect(client, cfg, address, chain=None, holders_limit=100):
        called.append(address)
        return REPORT

    monkeypatch.setattr("app.services.inspector.inspect_token", fake_inspect)
    c = Clicker(monkeypatch, hub())
    await c.press("stranger_x", f"t:chk:sol:{SOL}")
    assert c.toasts[0] == ("You are not on the access list.", True) and c.sent == [] and called == []
    for bad in ("t:chk:sol:../../etc/passwd", "t:chk:mars:" + SOL, "t:rm:sol:" + SOL, "t:chk:sol", "t:chk:sol:" + "A" * 3):
        await c.press("boss_user", bad)
        assert c.toasts[0][0] == "Unknown button." and c.sent == [] and called == [], bad


async def test_pressing_twice_while_working_does_not_start_a_second_request(monkeypatch):
    import asyncio

    started = []
    release = asyncio.Event()

    async def slow_inspect(client, cfg, address, chain=None, holders_limit=100):
        started.append(address)
        await release.wait()
        return REPORT

    monkeypatch.setattr("app.services.inspector.inspect_token", slow_inspect)
    c = Clicker(monkeypatch, hub())
    first = asyncio.create_task(c.press("boss_user", f"t:chk:sol:{SOL}"))
    await asyncio.sleep(0.05)
    await c.press("boss_user", f"t:chk:sol:{SOL}")
    assert c.toasts[0][0] == "Still working on that one…" and len(started) == 1
    release.set()
    await first
    assert bot_module.CHAINS and len(started) == 1


def test_holders_message_handles_missing_holder_data():
    msg = format_holders({"chain": "sol", "address": SOL, "symbol": "AAA", "holder_count": 5, "holders": None, "holders_error": "rate limit"})
    assert "no holder list" in msg and "rate limit" in msg and "5 holders" in msg
