"""Alembic environment.

The database URL comes from, in order: ``config.attributes["database_url"]`` (set by
``app.database.migrate`` when migrations run at application startup or in tests) or the
application settings (``DATABASE_URL``, used by the plain ``alembic upgrade head`` command).
Async drivers (aiosqlite / asyncpg) are used as-is, so no extra sync driver such as psycopg2 is needed.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from app.config.settings import get_settings
from app.database.models import Base

config = context.config
# The command line uses alembic.ini logging; programmatic runs have no ini file and must not
# touch the application's logging configuration.
if config.config_file_name and config.get_section("loggers"):
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def database_url() -> str:
    return config.attributes.get("database_url") or get_settings().database_url


def run_migrations_offline() -> None:
    url = database_url().replace("+asyncpg", "").replace("+aiosqlite", "")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async(url: str) -> None:
    from sqlalchemy import pool
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    url = database_url()
    if "+aiosqlite" in url or "+asyncpg" in url:
        asyncio.run(_run_async(url))
        return
    from sqlalchemy import create_engine, pool

    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        _run(connection)
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
