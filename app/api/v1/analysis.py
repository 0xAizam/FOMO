"""Wallet comparison, cross-chain identity and signal portfolio simulation (/api/v1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, ok
from app.database.session import get_session
from app.services import wallet_compare
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["analysis"])
CHAIN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"


@router.get("/compare/wallets", summary="Compare up to 6 wallets side by side (style, performance, early-entry and timing scores)")
async def compare_wallets(items: str = Query(..., description="comma-separated chain:address pairs", max_length=800), session: AsyncSession = Depends(get_session)):
    pairs = []
    for raw in [i.strip() for i in items.split(",") if i.strip()]:
        chain, _, address = raw.partition(":")
        if not address:
            chain, address = "", raw
        pairs.append((chain or None, address))
    if not 1 <= len(pairs) <= 6:
        raise ApiError(422, "validation_error", "Give between 1 and 6 wallets.")
    return ok(wi._json_safe(await wallet_compare.compare_wallets(session, pairs)), source="stored wallet trades and snapshots",
              note="Numbers are only as complete as each wallet's stored history (history_complete, reliability).")


@router.get("/wallets/{address}/identity", summary="Same address on other chains, shared funders, funded wallets and cluster (evidence, not proof)")
async def wallet_identity(address: str, chain: str | None = Query(None, pattern=CHAIN), session: AsyncSession = Depends(get_session)):
    try:
        return ok(await wallet_compare.identity(session, address, chain), source="stored wallet registry, funding data and clusters")
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc


@router.get("/signals/simulate", summary="What a fixed amount per stored signal would have done (with the assumptions spelled out)")
async def simulate_signals(
    horizon: str = Query("24h", pattern="^(15m|1h|6h|24h|7d)$"), size_usd: float = Query(100, gt=0, le=1_000_000), cost_pct: float = Query(3.0, ge=0, le=50),
    days: int = Query(30, ge=1, le=365), min_level: str | None = Query(None, pattern="^(weak|moderate|strong|very_strong)$"),
    session: AsyncSession = Depends(get_session),
):
    data = await wallet_compare.simulate_signals(session, datetime.now(UTC) - timedelta(days=days), horizon, size_usd, cost_pct, min_level)
    return ok(wi._json_safe(data), source="stored signals and their evaluated outcomes")
