from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config.settings import get_settings

settings = get_settings()
engine = create_async_engine(settings.database_url, pool_pre_ping=True)

# The desktop app runs the API and the worker against the same SQLite file;
# a write from one side while the other reads made `/fomo-site/sync` fail
# with "database is locked" (HTTP 500) and the UI row stuck on "waiting".
# SQLite's busy_timeout makes the connection wait for the lock instead, and
# WAL lets readers and the writer proceed concurrently.
if settings.database_url.startswith("sqlite"):
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout = 45000")  # background writers overlap; waiting beats failing a whole pass
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.close()

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
