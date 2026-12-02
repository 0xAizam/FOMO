"""Complete token list per chain (/api/v1/chains/{chain}/tokens), for chains without GMGN data such as Elysium."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, ok
from app.database.session import get_session
from app.services import chain_catalog
from app.services import elysium as ely
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["chains"])


@router.get("/chains/elysium/tokens", summary="Every Elysium token with holders (Elyscan), holder growth, and 24h wallet flow")
async def elysium_tokens(limit: int = Query(200, ge=1, le=1000), min_liquidity: float = Query(0, ge=0),
                         q: str | None = Query(None, max_length=60), session: AsyncSession = Depends(get_session)):
    data = await ely.tokens(session, limit, min_liquidity, q)
    return ok(wi._json_safe(data), source="GeckoTerminal pools and trades, Elyscan token summaries")


@router.get("/chains/elysium/tokens/{address}", summary="One Elysium token: top buyers/sellers 24h, hourly flow, holder history, recent trades")
async def elysium_token(address: str, session: AsyncSession = Depends(get_session)):
    data = await ely.token_detail(session, address)
    if data is None:
        raise ApiError(404, "not_found", "token not in the Elysium list and no trades stored")
    return ok(wi._json_safe(data), source="GeckoTerminal trades, Elyscan token summaries")


@router.get("/chains/elysium/traders", summary="Elysium wallets ranked by profit on the trades we saw")
async def elysium_traders(days: int = Query(7, ge=1, le=30), limit: int = Query(100, ge=1, le=500), session: AsyncSession = Depends(get_session)):
    return ok(wi._json_safe(await ely.traders(session, days, limit)), source="GeckoTerminal trades (USD floor applies)")


@router.get("/chains/elysium/status", summary="Elysium sources: Elyscan, RPC head, trade coverage")
async def elysium_status(session: AsyncSession = Depends(get_session)):
    return ok(wi._json_safe(await ely.status(session)))


@router.get("/chains/{chain}/tokens", summary="Every token GeckoTerminal lists for a chain without GMGN data (deepest pool per token)")
async def chain_tokens(chain: str, limit: int = Query(200, ge=1, le=1000), min_liquidity: float = Query(0, ge=0),
                       q: str | None = Query(None, max_length=60), session: AsyncSession = Depends(get_session)):
    data = await chain_catalog.tokens(session, chain.lower(), limit, min_liquidity, q)
    return ok(wi._json_safe(data), source="GeckoTerminal pools (top by liquidity + newest), refreshed every 10 minutes")
