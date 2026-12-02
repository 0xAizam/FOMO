"""Radar picks (/api/v1/picks): recommended tokens with targets and a stop, their track record and what the radar learned."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, ok
from app.database.models import Pick
from app.database.session import get_session
from app.services import picks as picks_service
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["picks"])
NOTE = ("Picks are statistical: several kinds of stored evidence lined up. Targets and stop come from how earlier picks moved. "
        "Not financial advice; check the token yourself before acting.")


@router.get("/picks", summary="Recommended tokens with entry, targets and stop (open first, newest first)")
async def list_picks(status: str | None = Query(None, pattern="^(open|closed)$"), limit: int = Query(30, ge=1, le=200), session: AsyncSession = Depends(get_session)):
    query = select(Pick).order_by(Pick.status.desc(), Pick.created_at.desc()).limit(limit)
    if status:
        query = query.where(Pick.status == status)
    rows = (await session.scalars(query)).all()
    return ok(wi._json_safe([picks_service.pick_dict(p) for p in rows]), note=NOTE, source="stored smart-money, risk, history and good-trader data")


@router.get("/history", summary="Every pick and consensus signal, newest first, with how each ended")
async def history(kind: str = Query("all", pattern="^(all|picks|signals)$"), outcome: str | None = Query(None, pattern="^(win|loss|open|nodata)$"),
                  limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), session: AsyncSession = Depends(get_session)):
    data = await picks_service.history(session, kind, outcome, limit, offset)
    return ok(wi._json_safe(data), note="A signal counts as a win when its best evaluated horizon is above entry after cost; a pick when it reached a target before its stop.")


@router.get("/picks/{pick_id}/story", summary="Why this pick was made, what happened, and why it hit its target or stop")
async def pick_story(pick_id: int, session: AsyncSession = Depends(get_session)):
    p = await session.get(Pick, pick_id)
    if p is None:
        raise ApiError(404, "not_found", "No such pick.")
    story = await picks_service.ensure_story(session, p)
    return ok(wi._json_safe({**picks_service.pick_dict(p), "story": story, "features": p.features}), note=NOTE)


@router.get("/picks/track-record", summary="How the picks actually did, by score and result, plus the learned model and lessons")
async def track_record(session: AsyncSession = Depends(get_session)):
    return ok(wi._json_safe(await picks_service.track_record(session)), source="stored picks and their candle-checked outcomes")


@router.get("/picks/{pick_id}", summary="One pick with every contribution to its score")
async def one_pick(pick_id: int, session: AsyncSession = Depends(get_session)):
    p = await session.get(Pick, pick_id)
    if p is None:
        raise ApiError(404, "not_found", "No such pick.")
    return ok(wi._json_safe({**picks_service.pick_dict(p), "features": p.features}), note=NOTE)
