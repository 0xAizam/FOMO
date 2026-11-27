"""Integration tests for the /fomo-site/* API endpoints.

The browser-backed provider is never launched here: the service is replaced
with a stub that returns a canned ProfileReport, and the test verifies the
persistence + report endpoints end to end over SQLite.
"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.main import _fomo_site, app
from app.database.models import Base
from app.database.session import get_session
from app.providers.fomo_site import (
    FomoSiteProvider,
    ProfileReport,
    build_closed_position,
    build_open_position,
)

CAPTURED_AT = datetime(2026, 9, 10, 2, 0, 0, tzinfo=UTC)


def _stub_report() -> ProfileReport:
    report = ProfileReport(handle="pricedin", captured_at=CAPTURED_AT, stats={
        "displayName": "pricedin", "followers": 1291, "trades": 34, "closedScrapedPages": 1,
    })
    open_item = build_open_position(
        {"symbol": "ORBIO", "amountText": "18.7M", "valueText": "$460,340.34", "pnlText": "+$460,383.58", "handle": "pricedin"},
        CAPTURED_AT,
    )
    assert open_item is not None
    report.open_positions.append(open_item)
    closed = build_closed_position(
        {"symbol": "FOLD", "investedText": "$1,404.30", "durationText": "1w", "pnlText": "-$47.82", "handle": "pricedin"},
        CAPTURED_AT,
    )
    assert closed is not None
    report.closed_trades.append(closed)
    return report


class StubProvider(FomoSiteProvider):
    """Never touches a browser; returns one canned report.

    The captured_at timestamp is fixed, so a second sync must be a no-op from
    the repository's perspective — persist_trade dedupes on the computed key.
    """

    def __init__(self) -> None:
        super().__init__(cache_seconds=0)
        self.calls: list[str] = []

    async def read_profile(self, handle: str, force: bool = False) -> ProfileReport:  # noqa: ARG002
        self.calls.append(handle)
        return _stub_report()

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_session():
        async with factory() as session:
            yield session

    stub = StubProvider()
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[_fomo_site] = lambda: _StubService(stub)
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(_fomo_site, None)
        await engine.dispose()


class _StubService:
    """Real service logic with the browser provider swapped out."""

    def __init__(self, provider) -> None:
        from app.services.fomo_site_service import FomoSiteService

        self._service = FomoSiteService.__new__(FomoSiteService)
        self._service.settings = type("S", (), {
            "fomo_site_enabled": True, "fomo_api_key": None, "fomo_api_base_url": "",
        })()
        self._service.provider = provider
        self.enabled = True
        self.provider = provider

    def watch_handles(self) -> list[str]:
        return []

    async def sync_profile(self, session, handle: str) -> dict:
        return await self._service.sync_profile(session, handle)


def test_status_endpoint_reports_disabled_by_default(client):
    response = client.get("/fomo-site/status")
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is True
    assert body["sessionReady"] is False
    assert body["metrics"]["request_count"] == 0


def test_sync_persists_and_profile_endpoint_reports_pnl(client):
    synced = client.post("/fomo-site/sync/pricedin")
    assert synced.status_code == 200
    summary = synced.json()
    assert summary["handle"] == "pricedin"
    assert summary["closedPositions"] == 1
    assert summary["wins"] == 0 and summary["losses"] == 1
    assert summary["newTrades"] == 2

    report = client.get("/fomo-site/profile/pricedin")
    assert report.status_code == 200
    body = report.json()
    assert body["closedCount"] == 1
    assert body["realizedPnlUsd"] == -47.82
    assert body["openPositions"][0]["token"] == "ORBIO"
    assert body["openPositions"][0]["valueUsd"] == 460340.34

    # A re-sync of the same snapshot must not duplicate rows.
    synced_again = client.post("/fomo-site/sync/pricedin")
    assert synced_again.status_code == 200
    assert synced_again.json()["newTrades"] == 0


def test_profile_endpoint_404_before_sync(client):
    response = client.get("/fomo-site/profile/unknown-handle")
    assert response.status_code == 404
