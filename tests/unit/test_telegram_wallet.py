from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.migrate import ensure_schema
from app.database.models import Wallet, WalletSnapshot, WalletTrade
from app.telegram.bot import TelegramHub
from tests.unit.test_telegram_hub import Conversation, settings

NOW = datetime.now(UTC)
W = "WalletTG" + "1" * 32


async def make_env(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'tg.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        s.add(Wallet(chain="sol", address=W, name="Whale TG", source="smartmoney", history_complete=True, tracked=True))
        for i in range(6):
            for side, usd, h in (("buy", 10, 100 - i), ("sell", 14, 90 - i)):
                s.add(WalletTrade(trade_key=f"{side}{i}", chain="sol", wallet=W, token_address=f"T{i}", token_symbol=f"T{i}",
                                  side=side, token_amount=10, price_usd=usd / 10, usd_value=usd, fee_usd=0,
                                  traded_at=NOW - timedelta(hours=h)))
        s.add(WalletSnapshot(chain="sol", wallet=W, captured_at=NOW, period="all", source="gmgn_profits",
                             realized_profit_usd=500, realized_cost_usd=2000, unrealized_profit_usd=20, total_profit_usd=520,
                             total_cost_usd=2100, buys=60, sells=58))
        s.add(WalletSnapshot(chain="sol", wallet=W, captured_at=NOW, period="30d", source="gmgn_stats",
                             realized_profit_usd=100, win_rate=0.55, token_count=40, buys=10, sells=9))
        await s.commit()
    return engine, factory


async def test_wallet_command_summarises_provider_and_computed_numbers(tmp_path, monkeypatch):
    engine, factory = await make_env(tmp_path)
    hub = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"), factory)
    chat = Conversation(monkeypatch, hub)
    reply = await chat.say("boss_user", f"/wallet {W}")
    assert "Whale TG" in reply and "tracked" in reply and "Provider (GMGN, all-time)" in reply
    assert "$520" in reply and "ROI 25%" in reply and "30d win rate 55%" in reply
    assert "Computed" in reply and "realized $24" in reply and "reliability <b>complete</b>" in reply
    assert "profitable" in reply and "excluded" in reply  # the honesty footer
    assert "private" in (await chat.say("stranger_x", f"/wallet {W}")).lower()
    await engine.dispose()


async def test_wallet_command_errors_are_friendly(tmp_path, monkeypatch):
    engine, factory = await make_env(tmp_path)
    evm = "0x" + "ef" * 20
    async with factory() as s:
        for chain in ("bsc", "base"):
            s.add(Wallet(chain=chain, address=evm, source="smartmoney"))
        await s.commit()
    hub = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"), factory)
    chat = Conversation(monkeypatch, hub)
    assert "Usage" in await chat.say("boss_user", "/wallet")
    assert "Usage" in await chat.say("boss_user", "/wallet short")
    assert "Unknown wallet" in await chat.say("boss_user", "/wallet " + "Z" * 40)
    assert "several chains" in await chat.say("boss_user", f"/wallet {evm}")
    assert "Whale" not in await chat.say("boss_user", f"/wallet {evm} base")
    await engine.dispose()


async def test_track_and_untrack_commands(tmp_path, monkeypatch):
    engine, factory = await make_env(tmp_path)
    hub = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"), factory)
    chat = Conversation(monkeypatch, hub)
    new = "NewWallet" + "9" * 31
    assert "Usage" in await chat.say("boss_user", f"/track {new}")                    # chain is required
    assert "no wallet data" in await chat.say("boss_user", f"/track {new} elysium")
    assert "Tracking started" in await chat.say("boss_user", f"/track {new} sol")
    async with factory() as s:
        wallet = (await s.scalars(select(Wallet).where(Wallet.address == new))).one()
        assert wallet.tracked is True and wallet.source == "tracked"
    assert "Stopped tracking" in await chat.say("boss_user", f"/untrack {new} sol")
    async with factory() as s:
        assert (await s.scalars(select(Wallet).where(Wallet.address == new))).one().tracked is False
    assert "not known" in await chat.say("boss_user", "/untrack " + "Q" * 40 + " sol")
    await engine.dispose()
