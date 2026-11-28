from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.copy import CopyError, copy_database
from app.database.migrate import ensure_schema
from app.database.models import Bot, Signal, SmartMoneyTrade, User, WatchlistItem

NOW = datetime.now(UTC).replace(microsecond=0)


async def make_source(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'src.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        s.add_all([
            User(username="alice", password_hash="scrypt$x", role="admin"),
            Bot(name="b", token_encrypted="enc", token_fingerprint="f" * 64, owner_user_id=1),
            WatchlistItem(chain="sol", address="TOK", symbol="T", payload={"a": [1, 2], "b": {"c": 1.5}}),
            *[SmartMoneyTrade(trade_key=f"k{i}", chain="sol", source="smartmoney", wallet=f"W{i}", side="buy", token_address="TOK",
                              amount_usd=100 + i, price_usd=0.5, is_open_or_close=0, traded_at=NOW - timedelta(minutes=i))
              for i in range(2500)],                                 # more than one batch
            Signal(signal_key="sig", chain="sol", token_address="TOK", detected_at=NOW, level="strong", score=70,
                   independent_buyers=3, entry_price=0.5, status="pending", payload={"reasons": ["x"]}),
        ])
        await s.commit()
    await engine.dispose()
    return url


async def test_copy_moves_every_row_and_verifies_counts(tmp_path):
    src = await make_source(tmp_path)
    dst = f"sqlite+aiosqlite:///{tmp_path / 'dst.db'}"
    counts = await copy_database(src, dst)
    assert counts["smart_money_trades"] == 2500 and counts["users"] == 1 and counts["signals"] == 1 and counts["bots"] == 1
    engine = create_async_engine(dst)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        assert len((await s.scalars(select(SmartMoneyTrade))).all()) == 2500
        assert (await s.scalars(select(WatchlistItem))).one().payload == {"a": [1, 2], "b": {"c": 1.5}}
        signal = (await s.scalars(select(Signal))).one()
        assert float(signal.entry_price) == 0.5 and signal.payload == {"reasons": ["x"]}
        assert (await s.scalars(select(Bot))).one().owner_user_id == 1
    await engine.dispose()


async def test_copy_refuses_a_destination_with_data_and_the_same_database(tmp_path):
    src = await make_source(tmp_path)
    dst = f"sqlite+aiosqlite:///{tmp_path / 'dst.db'}"
    await copy_database(src, dst)
    with pytest.raises(CopyError, match="already has data"):
        await copy_database(src, dst)
    with pytest.raises(CopyError, match="same database"):
        await copy_database(src, src)
    engine = create_async_engine(dst)           # the failed attempts changed nothing
    async with async_sessionmaker(engine)() as s:
        assert len((await s.scalars(select(SmartMoneyTrade))).all()) == 2500
    await engine.dispose()


async def test_copy_of_an_empty_database_works(tmp_path):
    src = f"sqlite+aiosqlite:///{tmp_path / 'empty.db'}"
    await ensure_schema(src, backup=False)
    counts = await copy_database(src, f"sqlite+aiosqlite:///{tmp_path / 'out.db'}")
    assert sum(counts.values()) == 0
