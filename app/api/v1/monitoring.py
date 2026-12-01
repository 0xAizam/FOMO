"""Production monitoring endpoints (/api/v1/monitoring and /api/v1/metrics) - administrators and the local owner only."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Principal, ok, require_staff
from app.database.session import get_session
from app.services import monitoring
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", tags=["monitoring"])


@router.get("/monitoring", summary="Worker heartbeat, feed freshness, queues, providers, schema, database size and the reasons for any warning")
async def monitoring_status(_: Principal = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    return ok(wi._json_safe(await monitoring.collect(session)),
              note="status is 'degraded' with the reasons listed when the worker is silent, a feed is stale, deliveries gave up, a provider is down or the schema is behind.")


@router.get("/metrics", summary="The same numbers in Prometheus text format", response_class=PlainTextResponse)
async def metrics(_: Principal = Depends(require_staff), session: AsyncSession = Depends(get_session)):
    return PlainTextResponse(monitoring.prometheus(await monitoring.collect(session)), media_type="text/plain; version=0.0.4")
