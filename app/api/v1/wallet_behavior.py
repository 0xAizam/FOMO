"""Wallet behaviour and computed ranking endpoints (/api/v1). Registered BEFORE the wallets router so
``/wallets/ranking`` is not read as an address."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import wallet_behavior as wb
from app.analyzers.wallet_pnl import WINDOWS as PNL_WINDOWS
from app.api.v1.common import Access, ApiError, Page, ok, paged, pagination
from app.database.models import EarlyEntry, Wallet, WalletPerformance, WalletTrade
from app.database.session import get_session
from app.services import early_entries as ee
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["wallets"])
CHAIN_PATTERN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"


@router.get("/wallets/ranking", summary="Wallets ranked by COMPUTED performance (never by volume)")
async def wallet_ranking(
    window: str = Query("30d", pattern="^(" + "|".join(PNL_WINDOWS) + ")$"),
    chain: str | None = Query(None, pattern=CHAIN_PATTERN), min_closed_tokens: int = Query(3, ge=1, le=1000),
    tracked: bool | None = None, page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    latest = (select(WalletPerformance.chain, WalletPerformance.wallet, func.max(WalletPerformance.computed_at).label("at"))
              .where(WalletPerformance.window == window).group_by(WalletPerformance.chain, WalletPerformance.wallet).subquery())
    query = select(WalletPerformance).join(latest, (WalletPerformance.chain == latest.c.chain) & (WalletPerformance.wallet == latest.c.wallet)
                                           & (WalletPerformance.computed_at == latest.c.at)).where(WalletPerformance.window == window)
    if chain:
        query = query.where(WalletPerformance.chain == chain)
    rows = (await session.scalars(query)).all()
    wallets = {(w.chain, w.address): w for w in (await session.scalars(select(Wallet))).all()}
    ranked, excluded = [], 0
    for r in rows:
        wallet = wallets.get((r.chain, r.wallet))
        if tracked is not None and (wallet is None or bool(wallet.tracked) != tracked):
            continue
        metrics = {**(r.metrics or {}), "reliability": r.reliability}
        if (metrics.get("tokens_closed") or 0) < min_closed_tokens:
            excluded += 1
            continue
        early = (await ee.wallet_entry_summary(session, r.chain, r.wallet)).get("score")
        scored = wb.rank_score(metrics, early)
        if scored is None:
            excluded += 1
            continue
        ranked.append({"chain": r.chain, "wallet": r.wallet, "name": wallet.name if wallet else None, "tracked": bool(wallet and wallet.tracked),
                       "window": window, "rank_score": scored["score"], "components": scored["components"], "reliability": r.reliability,
                       "realized_pnl_usd": metrics.get("realized_pnl_usd"), "roi": metrics.get("roi"),
                       "token_win_rate": metrics.get("token_win_rate"), "tokens_closed": metrics.get("tokens_closed"),
                       "computed_at": wi._aware(r.computed_at)})
    ranked.sort(key=lambda x: -x["rank_score"])
    for i, item in enumerate(ranked, 1):
        item["rank"] = i
    return paged(wi._json_safe(ranked), page, source="stored computed performance (wallet_performance)",
                 excluded_for_insufficient_data=excluded,
                 note="Only wallets with enough closed positions are ranked; small samples are pulled toward 50 %. Volume is never used.")


@router.get("/wallets/{address}/behavior", summary="Trading style, token phases, behaviour change and anomalies")
async def wallet_behavior(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN), session: AsyncSession = Depends(get_session),
):
    try:
        chain = await wi.resolve_wallet_chain(session, address, chain)
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    now = datetime.now(UTC)
    rows = (await session.scalars(select(WalletTrade).where(WalletTrade.chain == chain, WalletTrade.wallet == address)
                                  .order_by(WalletTrade.traded_at))).all()
    raw = [wi.trade_row_dict(t) for t in rows]
    bought = len({t["token_address"] for t in raw if t["side"] == "buy" and t["traded_at"] >= now - timedelta(days=90)})
    early_n = await session.scalar(select(func.count()).select_from(EarlyEntry).where(
        EarlyEntry.kind == "entry", EarlyEntry.chain == chain, EarlyEntry.wallet == address)) or 0
    share = round(min(early_n / bought, 1.0), 3) if bought else None
    return _wrap(chain, address, now, raw, share)


def _wrap(chain, address, now, raw, share):
    return ok(wi._json_safe({
        "chain": chain, "wallet": address, "stored_trades": len(raw), "as_of": now,
        "style": wb.classify_style(raw, share),
        "token_phases": wb.token_phases(raw, now)[:30],
        "behavior_change": wb.behavior_change(raw, now),
        "anomalies": wb.anomalies(raw, now),
        "limitations": ["Everything is computed from the trades stored for this wallet (see coverage in the wallet profile).",
                        "Labels describe stored behaviour, they are not predictions; insufficient data is reported, not guessed."],
    }), source="stored wallet trades")
