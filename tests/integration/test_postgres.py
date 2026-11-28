"""PostgreSQL integration tests. Skipped unless TEST_POSTGRES_URL is set, e.g.

    TEST_POSTGRES_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/fomo_test pytest tests/integration

CI runs them against a PostgreSQL service container (see .github/workflows/ci.yml). The database is emptied first,
so point it at a throwaway database only.
"""

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.copy import copy_database
from app.database.migrate import ensure_schema, head_revision, schema_status
from app.database.models import Base, Bot, Signal, SmartMoneyTrade, User, Wallet

URL = os.environ.get("TEST_POSTGRES_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL is not set")
NOW = datetime.now(UTC).replace(microsecond=0)


async def wipe():
    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


@pytest.fixture
async def factory():
    await wipe()
    await ensure_schema(URL, backup=False)
    engine = create_async_engine(URL)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_migrations_reach_head_and_cover_every_model(factory):
    status = await schema_status(URL)
    assert status["up_to_date"] and status["current"] == head_revision()
    engine = create_async_engine(URL)
    async with engine.connect() as conn:
        tables = set((await conn.execute(text("select table_name from information_schema.tables where table_schema='public'"))).scalars())
    await engine.dispose()
    assert {t.name for t in Base.metadata.sorted_tables} <= tables
    assert (await ensure_schema(URL, backup=False))["changed"] is False       # idempotent


async def test_core_services_work_on_postgres(factory):
    from app.services import accounts, intelligence, signals

    async with factory() as s:
        s.add_all([Wallet(chain="sol", address=f"W{i}", funded_by="FUND") for i in range(3)])
        s.add_all([SmartMoneyTrade(trade_key=f"k{i}", chain="sol", source="smartmoney", wallet=f"W{i}", side="buy", token_address="TOKPG",
                                   token_symbol="PG", amount_usd=700, price_usd=0.01, is_open_or_close=0,
                                   traded_at=NOW - timedelta(minutes=40 - i * 10)) for i in range(4)])
        await s.commit()
        assert (await intelligence.refresh_clusters(s))["clusters"] == 1
        settings = Settings(_env_file=None, database_url=URL, signal_min_independent=2)
        assert (await signals.scan(s, settings, NOW))["created"] == 1
        assert (await signals.run_backtest(s, now=NOW, days=3))["coverage"]["tokens_replayed"] == 1
        user = await accounts.create_user(s, "alice", "correct horse battery", "admin")
        token, _ = await accounts.login(s, "alice", "correct horse battery")
        assert (await accounts.resolve_token(s, token))[0].id == user.id


async def test_copy_from_sqlite_keeps_data_and_sequences(factory, tmp_path):
    src = f"sqlite+aiosqlite:///{tmp_path / 'src.db'}"
    await ensure_schema(src, backup=False)
    engine = create_async_engine(src)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add_all([User(username="alice", password_hash="x"), Signal(signal_key="s", chain="sol", token_address="T", detected_at=NOW,
                                                                      level="strong", score=70, independent_buyers=3, status="pending")])
        await s.commit()
    await engine.dispose()
    await wipe()
    counts = await copy_database(src, URL)
    assert counts["users"] == 1 and counts["signals"] == 1
    engine = create_async_engine(URL)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add(User(username="bob", password_hash="y"))        # would collide on id=1 if the sequence were not advanced
        s.add(Bot(name="b", token_encrypted="e", token_fingerprint="f" * 64))
        await s.commit()
        assert {u.username for u in (await s.scalars(select(User))).all()} == {"alice", "bob"}
        assert (await s.scalars(select(Signal))).one().detected_at.tzinfo is not None
    await engine.dispose()
