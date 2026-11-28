"""Discovery helpers (/api/v1): presets, saved filters and favourite tokens (per account)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, Principal, ok, require_access
from app.config.settings import get_settings
from app.database.models import FavoriteToken, SavedFilter
from app.database.session import get_session
from app.services import discovery_filters as df
from app.services import plans
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["discovery"])
CHAIN_PATTERN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"


class FilterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    params: dict[str, Any]


class FavoriteIn(BaseModel):
    chain: str = Field(pattern=CHAIN_PATTERN)
    address: str = Field(min_length=20, max_length=100, pattern="^[A-Za-z0-9]+$")
    symbol: str | None = Field(None, max_length=100)
    note: str | None = Field(None, max_length=300)


@router.get("/discovery/presets", summary="Built-in filter presets and the list of available filters")
async def presets():
    return ok({"presets": [{"name": k, **v} for k, v in df.PRESETS.items()],
               "filters": [{"name": k, "type": t, "description": d} for k, (t, d) in df.FILTERS.items()]})


def _limit_reached(count: int, principal: Principal, key: str) -> bool:
    limit = plans.limit_for(principal, key, get_settings())
    return limit is not None and count >= limit


@router.get("/discovery/filters", summary="My saved filters")
async def list_filters(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(SavedFilter).where(SavedFilter.owner_user_id == principal.user_id).order_by(SavedFilter.id))).all()
    return ok(wi._json_safe([{"id": r.id, "name": r.name, "params": r.params, "created_at": r.created_at} for r in rows]))


@router.post("/discovery/filters", status_code=201, summary="Save a filter (validated)")
async def save_filter(body: FilterIn, principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    try:
        params = df.normalize(body.params)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    if not params:
        raise ApiError(422, "validation_error", "a saved filter needs at least one filter")
    count = await session.scalar(select(func.count()).select_from(SavedFilter).where(SavedFilter.owner_user_id == principal.user_id)) or 0
    if _limit_reached(count, principal, "saved_filters"):
        raise ApiError(422, "validation_error", f"Saved-filter limit reached ({plans.limit_for(principal, 'saved_filters', get_settings())} on the {principal.plan} plan).")
    if await session.scalar(select(SavedFilter.id).where(SavedFilter.owner_user_id == principal.user_id, SavedFilter.name == body.name.strip())):
        raise ApiError(422, "validation_error", "you already have a filter with that name")
    row = SavedFilter(owner_user_id=principal.user_id, name=body.name.strip(), params=params)
    session.add(row)
    await session.commit()
    return ok({"id": row.id, "name": row.name, "params": row.params})


@router.delete("/discovery/filters/{filter_id}", summary="Delete a saved filter")
async def delete_filter(filter_id: int, principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    row = await session.get(SavedFilter, filter_id)
    if row is None or row.owner_user_id != principal.user_id:
        raise ApiError(404, "not_found", "unknown saved filter")
    await session.delete(row)
    await session.commit()
    return ok({"deleted": filter_id})


@router.get("/favorites", summary="My favourite tokens")
async def list_favorites(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    rows = (await session.scalars(select(FavoriteToken).where(FavoriteToken.owner_user_id == principal.user_id).order_by(FavoriteToken.id))).all()
    return ok(wi._json_safe([{"chain": r.chain, "address": r.address, "symbol": r.symbol, "note": r.note, "created_at": r.created_at} for r in rows]))


@router.post("/favorites", status_code=201, summary="Mark a token as favourite")
async def add_favorite(body: FavoriteIn, principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    count = await session.scalar(select(func.count()).select_from(FavoriteToken).where(FavoriteToken.owner_user_id == principal.user_id)) or 0
    if _limit_reached(count, principal, "favorites"):
        raise ApiError(422, "validation_error", f"Favourites limit reached ({plans.limit_for(principal, 'favorites', get_settings())} on the {principal.plan} plan).")
    if await session.scalar(select(FavoriteToken.id).where(
            FavoriteToken.owner_user_id == principal.user_id, FavoriteToken.chain == body.chain,
            func.lower(FavoriteToken.address) == body.address.lower())):
        raise ApiError(422, "validation_error", "already a favourite")
    row = FavoriteToken(owner_user_id=principal.user_id, chain=body.chain, address=body.address, symbol=body.symbol, note=body.note)
    session.add(row)
    await session.commit()
    return ok({"chain": row.chain, "address": row.address, "symbol": row.symbol})


@router.delete("/favorites/{chain}/{address}", summary="Remove a favourite")
async def remove_favorite(chain: str, address: str, principal: Principal = Depends(require_access),
                          session: AsyncSession = Depends(get_session)):
    row = await session.scalar(select(FavoriteToken).where(
        FavoriteToken.owner_user_id == principal.user_id, FavoriteToken.chain == chain, func.lower(FavoriteToken.address) == address.lower()))
    if row is None:
        raise ApiError(404, "not_found", "not a favourite")
    await session.delete(row)
    await session.commit()
    return ok({"removed": address})
