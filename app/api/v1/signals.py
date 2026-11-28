"""Signal intelligence endpoints (/api/v1): stored signals, accuracy, backtest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, Page, ok, paged, pagination, parse_time
from app.database.models import Signal
from app.database.session import get_session
from app.services import signals as sig
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["signals"])

CHAIN_PATTERN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"


@router.get("/signals", summary="Stored consensus signals and their outcome")
async def list_signals(
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    token: str | None = Query(None, max_length=80),
    level: str | None = Query(None, pattern="^(weak|moderate|strong|very_strong)$"),
    status: str | None = Query(None, pattern="^(pending|partial|complete|nodata)$"),
    since: str | None = None,
    cost_pct: float = Query(3.0, ge=0, le=50),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    query = select(Signal)
    if chain:
        query = query.where(Signal.chain == chain)
    if token:
        query = query.where(func.lower(Signal.token_address) == token.lower())
    if level:
        query = query.where(Signal.level == level)
    if status:
        query = query.where(Signal.status == status)
    if (start := parse_time(since, "since")):
        query = query.where(Signal.detected_at >= start)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.scalars(query.order_by(Signal.detected_at.desc()).offset(page.offset).limit(page.limit))).all()
    return paged(wi._json_safe([sig.signal_dict(s, cost_pct) for s in rows]), page, total=total,
                 source="stored consensus signals; outcomes from GMGN candles",
                 note="Returns are net of cost_pct round-trip cost. Outcomes fill in as 1h/6h/24h horizons mature.")


@router.get("/signals/accuracy", summary="Hit rates of the stored live signals")
async def signals_accuracy(
    days: int = Query(30, ge=1, le=365), cost_pct: float = Query(3.0, ge=0, le=50),
    session: AsyncSession = Depends(get_session),
):
    data = await sig.accuracy(session, datetime.now(UTC) - timedelta(days=days), cost_pct)
    return ok(wi._json_safe(data), source="stored signals")


@router.get("/signals/backtest", summary="Replay the stored history without look-ahead")
async def signals_backtest(
    days: int = Query(14, ge=1, le=180), chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    window_hours: float = Query(24, ge=1, le=168), min_level: str = Query("moderate", pattern="^(weak|moderate|strong|very_strong)$"),
    min_independent: int = Query(3, ge=1, le=20), cooldown_hours: float = Query(6, ge=0, le=168),
    entry_delay_minutes: float = Query(5, ge=0, le=240), cost_pct: float = Query(3.0, ge=0, le=50),
    session: AsyncSession = Depends(get_session),
):
    try:
        data = await sig.run_backtest(session, days=days, chain=chain, window_hours=window_hours, min_level=min_level,
                                      min_independent=min_independent, cooldown_hours=cooldown_hours,
                                      entry_delay_minutes=entry_delay_minutes, cost_pct=cost_pct)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    return ok(wi._json_safe(data), source="stored smart-money and wallet trades")
