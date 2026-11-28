"""Copy every table of one database into another (SQLite -> PostgreSQL migration, or a verified backup).

* the destination is brought to the head schema first (Alembic) and must be EMPTY: nothing is ever overwritten;
* naive timestamps (SQLite) are interpreted as UTC, which is how the application stores them;
* after the copy the row counts of every table are compared and a mismatch raises;
* on PostgreSQL the integer id sequences are moved past the copied ids so new inserts do not collide.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, inspect, pool, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.database.migrate import ensure_schema
from app.database.models import Base

LOGGER = logging.getLogger(__name__)
BATCH = 1000


class CopyError(RuntimeError):
    pass


def _fix(value: Any) -> Any:
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


async def _count(connection: AsyncConnection, table) -> int:
    return int((await connection.execute(select(func.count()).select_from(table))).scalar_one())


async def copy_database(source_url: str, destination_url: str) -> dict[str, int]:
    if source_url == destination_url:
        raise CopyError("source and destination are the same database")
    await ensure_schema(destination_url, backup=False)
    source = create_async_engine(source_url, poolclass=pool.NullPool)
    target = create_async_engine(destination_url, poolclass=pool.NullPool)
    copied: dict[str, int] = {}
    try:
        async with source.connect() as src, target.begin() as dst:
            existing = await src.run_sync(lambda c: set(inspect(c).get_table_names()))
            tables = [t for t in Base.metadata.sorted_tables if t.name in existing]
            filled = [t.name for t in Base.metadata.sorted_tables if await _count(dst, t)]
            if filled:
                raise CopyError("the destination already has data (" + ", ".join(filled[:5]) + "); use an empty database")
            for table in tables:
                total = 0
                result = await src.stream(select(table))
                async for partition in result.partitions(BATCH):
                    rows = [{k: _fix(v) for k, v in row._mapping.items()} for row in partition]
                    await dst.execute(table.insert(), rows)
                    total += len(rows)
                copied[table.name] = total
            if target.dialect.name == "postgresql":
                for table in tables:
                    if "id" in table.c and table.c.id.primary_key and copied.get(table.name):
                        await dst.execute(text(
                            f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), (SELECT MAX(id) FROM {table.name}))"))
            for table in tables:
                if await _count(dst, table) != copied[table.name]:
                    raise CopyError(f"row count mismatch in {table.name}")  # rolls the whole copy back
    finally:
        await source.dispose()
        await target.dispose()
    return copied
