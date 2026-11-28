import asyncio

from app.collectors.mock import MockCollector
from app.database.migrate import ensure_schema
from app.database.session import SessionLocal, engine
from app.providers.mock import MockProvider
from app.services.ingestion_service import IngestionService


async def main() -> None:
    await ensure_schema()
    async with SessionLocal() as session:
        await IngestionService(MockCollector(MockProvider())).collect_leaderboard(session)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
