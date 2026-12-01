"""Good-traders database endpoints (/api/v1/traders): wallets that enter before pumps and exit before dumps."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, Page, ok, paged, pagination
from app.database.models import TraderPosition, TraderProfile
from app.database.session import get_session
from app.services import trader_db
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["traders"])
CHAIN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"
DAY = "^\\d{4}-\\d{2}-\\d{2}$"
NOTE = ("A wallet 'qualifies' only with enough closed positions (8), judged entries (5) and judged exits (3), a positive net PnL and a score of at least 55. "
        "Outcomes use candle extremes when the early-entry tracker has them, otherwise prices observed in stored trades; unknown stays unknown.")


@router.get("/traders/good", summary="Wallets that enter before pumps and exit before dumps (best score first)")
async def good_traders(
    chain: str | None = Query(None, pattern=CHAIN), min_positions: int = Query(0, ge=0, le=10_000), min_score: float = Query(0, ge=0, le=100),
    qualifies_only: bool = Query(True, description="false lists every wallet with a profile, including thin-data ones"),
    as_of: str | None = Query(None, pattern=DAY, description="YYYY-MM-DD: use the latest profile on or before that day"),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    rows = await trader_db.good_traders(session, chain, min_positions, min_score, qualifies_only, as_of)
    return paged(wi._json_safe(rows[page.offset:page.offset + page.limit]), page, total=len(rows), note=NOTE, as_of=as_of,
                 source="trader_profiles (computed from stored wallet trades)")


@router.get("/traders/good.csv", summary="The same list as CSV (for spreadsheets and other tools)", response_class=PlainTextResponse)
async def good_traders_csv(
    chain: str | None = Query(None, pattern=CHAIN), min_positions: int = Query(0, ge=0), min_score: float = Query(0, ge=0, le=100),
    qualifies_only: bool = True, as_of: str | None = Query(None, pattern=DAY), session: AsyncSession = Depends(get_session),
):
    rows = await trader_db.good_traders(session, chain, min_positions, min_score, qualifies_only, as_of)
    return PlainTextResponse(trader_db.to_csv(rows), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=good_traders.csv"})


@router.get("/traders/{address}/profile", summary="One wallet's timing profile today and its history")
async def trader_profile(address: str, chain: str | None = Query(None, pattern=CHAIN), history: int = Query(30, ge=1, le=365),
                         session: AsyncSession = Depends(get_session)):
    try:
        chain = await wi.resolve_wallet_chain(session, address, chain)
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    rows = (await session.scalars(select(TraderProfile).where(TraderProfile.chain == chain, TraderProfile.wallet == address)
                                  .order_by(TraderProfile.computed_on.desc()).limit(history))).all()
    if not rows:
        raise ApiError(404, "not_found", "No timing profile yet: the wallet needs at least 6 stored trades and a worker pass.")
    return ok(wi._json_safe({"latest": trader_db.profile_dict(rows[0]), "history": [{"computed_on": r.computed_on, "score": float(r.score) if r.score is not None else None,
                                                                                    "qualifies": bool(r.qualifies), "positions": r.positions} for r in rows]}),
              note=NOTE)


@router.get("/traders/{address}/positions", summary="Every closed position of a wallet with pump / dump / capture outcome")
async def trader_positions(
    address: str, chain: str | None = Query(None, pattern=CHAIN), pre_pump: bool | None = None, pre_dump_exit: bool | None = None,
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    try:
        chain = await wi.resolve_wallet_chain(session, address, chain)
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    query = select(TraderPosition).where(TraderPosition.chain == chain, TraderPosition.wallet == address)
    if pre_pump is not None:
        query = query.where(TraderPosition.pre_pump.is_(pre_pump))
    if pre_dump_exit is not None:
        query = query.where(TraderPosition.pre_dump_exit.is_(pre_dump_exit))
    rows = (await session.scalars(query.order_by(TraderPosition.closed_at.desc()))).all()
    return paged(wi._json_safe([trader_db.position_dict(r) for r in rows[page.offset:page.offset + page.limit]]), page, total=len(rows),
                 note="pre_pump / pre_dump_exit are null when the price data does not allow a verdict yet.")
