"""Tokenized stocks (e.g. ANT = Anthropic) must never be listed, signalled or sent to Telegram - on any code path."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import (
    AlertDelivery,
    FeedSnapshot,
    Signal,
    SmartMoneyTrade,
    TokenLifecycleEvent,
)
from app.services import alert_rules, bot_crypto, discovery, signals, token_intel
from app.services import bots as bot_service
from app.services.smart_money import STOCKS_KEY, recent_trades
from app.services.stocks import is_tokenized_stock, parse_symbols, split_excludes

NOW = datetime.now(UTC)
ROBINHOOD_ANT = "0xbbb6c29bcc3a1028a2b54310df73f4f7a3bcb373"
SOL_ANT = "ANTBTZQ1EUuTxUs3tfeampxdqTWPHmwyJmcWj4xoAyNe"
MEME_ANT = "8SwBkE1SDXtit9S9J5A6qXmupbS54AkmrsAsdVkBHAFw"           # a real memecoin that happens to be called ANT
TOKEN = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", signal_min_level="weak", signal_min_independent=2)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr("app.services.smart_money.get_settings", lambda: SETTINGS)


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'st.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def trades(token, chain, symbol="ANT", n=3):
    return [SmartMoneyTrade(trade_key=f"{token}{i}", chain=chain, source="smartmoney", wallet=f"W{i}", side="buy", token_address=token,
                            token_symbol=symbol, amount_usd=2000, price_usd=1.0, is_open_or_close=0,
                            traded_at=NOW - timedelta(minutes=30 - i * 5)) for i in range(n)]


# ---------------------------------------------------------------- the rule itself

def test_ant_on_the_equity_chain_is_a_stock_but_the_memecoin_ant_is_not():
    assert is_tokenized_stock("robinhood", "ANT", None, ROBINHOOD_ANT)                       # unnamed trade rows: the ticker list covers it
    assert not is_tokenized_stock("sol", "ANT", None, MEME_ANT)                              # same ticker, other chain: a memecoin
    assert is_tokenized_stock("sol", "ANT", "Anthropic - Backpack Securities", SOL_ANT)       # a name decides when there is one
    assert is_tokenized_stock("robinhood", "ANT", "Anthropic, PBC Class A Common Stock - Robinhood Token", ROBINHOOD_ANT)
    assert not is_tokenized_stock("bsc", "ANT", "Anthropic", "0xb4f9d1b2cad3646d15797de462e5d773194d7777")   # a BSC memecoin named like the company


def test_exclude_entries_can_be_scoped_to_a_chain_or_an_address():
    extra = parse_symbols("TSLA, sol:ANT, 0xBBB6c29bCc3a1028A2B54310DF73F4F7A3bcB373, " + SOL_ANT)
    assert extra == {"TSLA", "sol:ANT", "0xBBB6c29bCc3a1028A2B54310DF73F4F7A3bcB373", SOL_ANT}     # addresses keep their case
    assert is_tokenized_stock("sol", "ANT", None, MEME_ANT, (), extra)                              # chain-scoped hit
    assert not is_tokenized_stock("bsc", "ANT", None, "0x1", (), extra)                             # other chain untouched
    assert is_tokenized_stock("robinhood", "WHATEVER", None, ROBINHOOD_ANT, (), extra)              # by address, any case
    assert is_tokenized_stock("sol", "XYZ", None, SOL_ANT, (), extra) and is_tokenized_stock("eth", "TSLA", None, "0x2", (), extra)
    symbols, pairs, addresses = split_excludes(extra)
    assert symbols == {"TSLA"} and pairs == {("sol", "ANT")} and ROBINHOOD_ANT in addresses and SOL_ANT.lower() in addresses


# ---------------------------------------------------------------- learning the name of an unnamed token

class FakePublic:
    def __init__(self, names):
        self.names, self.calls = names, []

    async def find_token(self, address):
        self.calls.append(address)
        name = self.names.get(address.lower())
        return {"chain": "sol", "address": address, "symbol": "ANT", "name": name} if name else None


async def test_nameless_tokens_are_identified_through_dexscreener_whatever_their_ticker(factory):
    public = FakePublic({SOL_ANT.lower(): "Anthropic - Backpack Securities", MEME_ANT.lower(): "AntCoin"})
    pool = {("sol", SOL_ANT): {"chain": "sol", "address": SOL_ANT, "symbol": "ANT", "smart_money": {"buyers": 3}},
            ("sol", MEME_ANT): {"chain": "sol", "address": MEME_ANT, "symbol": "ANT"},
            ("sol", "Named" + "x" * 30): {"chain": "sol", "address": "Named" + "x" * 30, "symbol": "NMD", "name": "Already named"}}
    async with factory() as s:
        found = await discovery.resolve_unnamed_by_dexscreener(s, public, pool, known=set())
        assert found == {SOL_ANT.lower()}                                # the stock is learned, the memecoin is not
        assert pool[("sol", MEME_ANT)]["name"] == "AntCoin" and public.calls[0] == SOL_ANT       # smart-money tokens are looked up first
        public.calls.clear()
        assert await discovery.resolve_unnamed_by_dexscreener(s, public, pool, known=set()) == set()
        assert public.calls == []                                        # each address is looked up once per 6 hours
    assert await discovery.resolve_unnamed_by_dexscreener(None, None, {}, set()) == set()


async def test_lookup_failures_do_not_block_the_cycle_and_are_retried(factory):
    class Broken:
        calls = 0

        async def find_token(self, address):
            Broken.calls += 1
            raise RuntimeError("down")

    pool = {("sol", SOL_ANT): {"chain": "sol", "address": SOL_ANT, "symbol": "ANT"}}
    async with factory() as s:
        assert await discovery.resolve_unnamed_by_dexscreener(s, Broken(), pool, set()) == set()
        assert await discovery.resolve_unnamed_by_dexscreener(s, Broken(), pool, set()) == set() and Broken.calls == 2


# ---------------------------------------------------------------- every consumer of the stored trades

async def test_lists_signals_alerts_and_lifecycle_all_skip_a_learned_stock(factory):
    async with factory() as s:
        s.add_all(trades(SOL_ANT, "sol") + trades(MEME_ANT, "sol", symbol="ANT") + [FeedSnapshot(key=STOCKS_KEY, payload=[SOL_ANT.lower()])])
        await s.commit()
        listed = {t["token_address"] for t in await recent_trades(s, 120)}
        assert MEME_ANT in listed and SOL_ANT not in listed                                  # the lists

        created = await signals.scan(s, SETTINGS, NOW)
        assert [x.token_address for x in (await s.scalars(select(Signal))).all()] == [MEME_ANT] and created["created"] == 1   # signals

        rec = await token_intel.record_lifecycle(s)
        assert {e.token_address for e in (await s.scalars(select(TokenLifecycleEvent))).all()} <= {MEME_ANT} and rec["checked"] == 1   # lifecycle

        bot = await bot_service.add_bot(s, "B", TOKEN)
        user = await bot_service.add_user(s, bot.id, "friend_one")
        user.chat_id = 7
        for kind, params in (("smart_money_buy", {"min_usd": 100}), ("multi_smart_buys", {"min_wallets": 2}), ("whale_accumulation", {"min_net_usd": 100}),
                             ("consensus_signal", {"min_level": "weak"})):
            rule = await bot_service.add_rule(s, bot.id, kind, kind, params)
            rule.created_at = NOW - timedelta(hours=2)
        s.add(Signal(signal_key="old-stock-signal", chain="sol", token_address=SOL_ANT, token_symbol="ANT", detected_at=NOW, level="strong", score=80,
                     independent_buyers=4, status="pending", payload={"reasons": []}))
        await s.commit()
        sent = []

        async def send(bot_id, chat_id, text):
            sent.append(text)
            return True

        await alert_rules.dispatch(s, send, now=NOW)
        assert sent and all(SOL_ANT not in t for t in sent) and any(MEME_ANT in t for t in sent)      # alerts: the memecoin yes, the stock never
        delivered = (await s.scalars(select(AlertDelivery))).all()
        assert all(d.subject != f"sol:{SOL_ANT}" for d in delivered)


async def test_the_equity_chain_ticker_rule_also_blocks_unlearned_stocks_everywhere(factory):
    async with factory() as s:
        s.add_all(trades(ROBINHOOD_ANT, "robinhood"))
        await s.commit()
        assert await recent_trades(s, 120) == []
        assert (await signals.scan(s, SETTINGS, NOW))["created"] == 0
        assert (await token_intel.record_lifecycle(s))["checked"] == 0


async def test_exclude_symbols_with_a_chain_scope_applies_to_signals(factory, monkeypatch):
    scoped = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", signal_min_level="weak", signal_min_independent=2,
                      exclude_symbols="sol:ANT")
    monkeypatch.setattr("app.services.smart_money.get_settings", lambda: scoped)
    async with factory() as s:
        s.add_all(trades(MEME_ANT, "sol") + trades("0xb4f9d1b2cad3646d15797de462e5d773194d7777", "bsc", symbol="ANT"))
        await s.commit()
        await signals.scan(s, scoped, NOW)
        assert [x.chain for x in (await s.scalars(select(Signal))).all()] == ["bsc"]
