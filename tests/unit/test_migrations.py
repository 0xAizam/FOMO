"""Alembic is the only way the schema changes: fresh installs, legacy databases, idempotence."""

import sqlite3

import pytest
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from app.database.migrate import (
    backup_sqlite,
    ensure_schema,
    head_revision,
    schema_status,
    sqlite_path,
    table_names,
)
from app.database.models import Base


def url(path) -> str:
    return f"sqlite+aiosqlite:///{path}"


async def describe(db_url: str) -> dict:
    """tables -> (columns, index/unique-constraint names) as the database really has them."""
    engine = create_async_engine(db_url)
    try:
        async with engine.connect() as connection:
            def read(sync):
                insp = inspect(sync)
                out = {}
                for table in insp.get_table_names():
                    if table == "alembic_version":
                        continue
                    out[table] = (
                        {c["name"] for c in insp.get_columns(table)},
                        {i["name"] for i in insp.get_indexes(table) if i["name"]},
                    )
                return out

            return await connection.run_sync(read)
    finally:
        await engine.dispose()


async def test_fresh_database_migrates_to_head_and_matches_the_models(tmp_path):
    db = url(tmp_path / "fresh.db")
    result = await ensure_schema(db, backup=False)
    assert result["changed"] and result["to"] == head_revision()
    schema = await describe(db)
    assert set(schema) == set(Base.metadata.tables)  # no missing and no extra table
    for name, table in Base.metadata.tables.items():
        columns, indexes = schema[name]
        assert columns == set(table.columns.keys()), f"column drift in {name}"
        declared = {i.name for i in table.indexes if i.name}
        assert declared <= indexes, f"{name}: model indexes missing from migrations: {declared - indexes}"


async def test_running_it_again_is_a_no_op(tmp_path):
    db = url(tmp_path / "twice.db")
    await ensure_schema(db, backup=False)
    again = await ensure_schema(db, backup=False)
    assert again["changed"] is False and again["from"] == again["to"] == head_revision()
    status = await schema_status(db)
    assert status["up_to_date"] and status["current"] == head_revision()


async def test_a_legacy_database_created_by_create_all_is_upgraded_without_losing_data(tmp_path, monkeypatch):
    """Exactly what existing users have: tables from create_all, no (or an old) alembic_version."""
    path = tmp_path / "legacy.db"
    engine = create_async_engine(url(path))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()
    con = sqlite3.connect(path)
    con.execute("insert into watchlist (chain, address, symbol) values ('sol', 'MintAAA', 'KEEP')")
    con.execute("insert into smart_money_trades (trade_key, chain, source, wallet, side, token_address, traded_at)"
                " values ('k1', 'sol', 'smartmoney', 'w', 'buy', 'MintAAA', '2026-01-01 00:00:00')")
    con.commit()
    con.close()

    from app.config.settings import Settings

    monkeypatch.setattr("app.database.migrate.get_settings", lambda: Settings(
        _env_file=None, database_url=url(path), migration_backup=True))
    result = await ensure_schema(url(path))
    assert result["changed"] and result["backup"]  # a copy was made before touching the data
    con = sqlite3.connect(path)
    assert con.execute("select symbol from watchlist").fetchall() == [("KEEP",)]
    assert con.execute("select count(*) from smart_money_trades").fetchone() == (1,)
    assert con.execute("select version_num from alembic_version").fetchone() == (head_revision(),)
    con.close()
    # the backup is a real, readable copy of the data as it was
    backup = sqlite3.connect(result["backup"])
    assert backup.execute("select symbol from watchlist").fetchall() == [("KEEP",)]
    backup.close()


async def test_a_database_stamped_at_an_old_revision_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    engine = create_async_engine(url(path))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()
    con = sqlite3.connect(path)
    con.execute("create table alembic_version (version_num varchar(32) not null primary key)")
    con.execute("insert into alembic_version values ('0005_trader_wallets')")  # the user's real state
    con.commit()
    con.close()
    result = await ensure_schema(url(path), backup=False)
    assert result["from"] == "0005_trader_wallets" and result["to"] == head_revision()


async def test_downgrade_then_upgrade_round_trips(tmp_path):
    from alembic import command
    from app.database.migrate import alembic_config

    db = url(tmp_path / "round.db")
    await ensure_schema(db, backup=False)
    config = alembic_config(db)
    import asyncio

    await asyncio.to_thread(command.downgrade, config, "0006_smart_money_trades")
    assert "watchlist" not in await table_names(db)
    await asyncio.to_thread(command.upgrade, config, "head")
    assert "watchlist" in await table_names(db)


def test_backup_keeps_only_the_newest_copies(tmp_path):
    path = tmp_path / "keep.db"
    con = sqlite3.connect(path)
    con.execute("create table t (x)")
    con.commit()
    con.close()
    import os
    import time

    made = []
    for i in range(5):
        made.append(backup_sqlite(path, f"rev{i}"))
        os.utime(made[-1], (time.time() + i, time.time() + i))
    remaining = list((tmp_path / "backups").glob("keep-before-*.db"))
    assert len(remaining) == 3
    assert backup_sqlite(tmp_path / "missing.db", "x") is None


def test_sqlite_path_parsing():
    assert str(sqlite_path("sqlite+aiosqlite:///./fomo.db")).replace("\\", "/") == "fomo.db" or \
        str(sqlite_path("sqlite+aiosqlite:///./fomo.db")).endswith("fomo.db")
    assert sqlite_path("sqlite+aiosqlite:///:memory:") is None
    assert sqlite_path("postgresql+asyncpg://u:p@h/db") is None


async def test_memory_database_is_refused_loudly():
    with pytest.raises(ValueError):
        await ensure_schema("sqlite+aiosqlite:///:memory:")


async def test_backups_can_be_switched_off(tmp_path, monkeypatch):
    from app.config.settings import Settings

    path = tmp_path / "nobackup.db"
    engine = create_async_engine(url(path))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()
    monkeypatch.setattr("app.database.migrate.get_settings", lambda: Settings(
        _env_file=None, database_url=url(path), migration_backup=False))
    result = await ensure_schema(url(path))
    assert result["changed"] and result["backup"] is None
    assert not (tmp_path / "backups").exists()
