"""Intelligence Engine endpoints (/api/v1): consensus, lifecycle, risk engine, wallet clusters."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, Page, ok, paged, pagination
from app.config.settings import get_settings
from app.database.models import WalletCluster, WalletClusterMember
from app.database.session import get_session
from app.services import intelligence as intel
from app.services import token_intel
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["intelligence"])

CHAIN_PATTERN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"
WINDOW_HOURS = {"1h": 1, "6h": 6, "24h": 24, "7d": 168}


@router.get("/tokens/{address}/consensus", summary="Smart-money consensus: independent, credibility-weighted votes")
async def token_consensus(
    address: str, window: str = Query("24h", pattern="^(1h|6h|24h|7d)$"),
    chain: str | None = Query(None, pattern=CHAIN_PATTERN), session: AsyncSession = Depends(get_session),
):
    try:
        data = await intel.token_consensus(session, chain, address, WINDOW_HOURS[window])
    except ValueError as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    if data["consensus"] is None:
        raise ApiError(404, "not_found", "No smart-money trades are stored for this token.")
    return ok(wi._json_safe(data), source="stored smart-money trades, wallet track records and clusters",
              note="Wallets in one cluster count as one vote; wallets without a track record weigh a neutral 1.0.")


@router.get("/tokens/{address}/lifecycle", summary="Lifecycle stage of one token")
async def token_lifecycle(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    live: bool = Query(False, description="also read liquidity / volume / price from GMGN (costs provider requests)"),
    session: AsyncSession = Depends(get_session),
):
    report = None
    if live:
        report = await _inspect(address, chain)
        chain = report["chain"]
    try:
        data = await intel.token_lifecycle(session, chain, address, live=report)
    except ValueError as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    if data["chain"] is None and not live:
        raise ApiError(404, "not_found", "No stored data for this token. Try live=true.")
    return ok(wi._json_safe(data), source="stored smart-money trades" + (" + live GMGN token info" if live else ""))


async def _inspect(address: str, chain: str | None):
    from app.providers.gmgn import GmgnClient, GmgnProviderError
    from app.services.inspector import inspect_token

    settings = get_settings()
    if not settings.gmgn_enabled:
        raise ApiError(503, "provider_unavailable", "GMGN is disabled (GMGN_ENABLED=false); no live data source.")
    client = GmgnClient(command=settings.gmgn_cli_command, request_timeout_seconds=settings.gmgn_request_timeout_seconds,
                        auto_install=False)
    try:
        return await inspect_token(client, settings, address, None if not chain or chain == "auto" else chain)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    except GmgnProviderError as exc:
        text = str(exc)
        status, code = (429, "rate_limited") if "rate limit" in text.lower() else (404, "not_found")
        raise ApiError(status, code, f"Could not read that token: {text}") from exc
    finally:
        await client.aclose()


@router.get("/tokens/{address}/risk-engine", summary="Four-group risk assessment (contract, liquidity, holders, smart money)")
async def token_risk_engine(
    address: str, chain: str = Query("auto", pattern="^(auto|sol|bsc|base|eth|robinhood|arc|stable|elysium)$"),
    session: AsyncSession = Depends(get_session),
):
    report = await _inspect(address, chain)
    data = await intel.token_risk_engine(session, report)
    data["limitations"] = [
        "A low result means no red flag was found, never that the token is safe.",
        "A group without data is reported as unknown and is never counted as safe.",
        "Holder analysis covers the top 100 holders only (GMGN limit).",
    ]
    return ok(wi._json_safe(data), source="gmgn + stored smart-money data")


# ------------------------------------------------------------------ clusters

@router.get("/clusters", summary="Wallet clusters (wallets that probably act together)")
async def list_clusters(
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    confidence: str | None = Query(None, pattern="^(high|medium|low)$"),
    min_size: int = Query(2, ge=2, le=500),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    query = select(WalletCluster).where(WalletCluster.size >= min_size)
    if chain:
        query = query.where(WalletCluster.chain == chain)
    if confidence:
        query = query.where(WalletCluster.confidence == confidence)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.scalars(query.order_by(WalletCluster.size.desc(), WalletCluster.key).offset(page.offset).limit(page.limit))).all()
    items = []
    for row in rows:
        members = (await session.scalars(select(WalletClusterMember.wallet).where(WalletClusterMember.cluster_id == row.id))).all()
        items.append(wi._json_safe(intel.cluster_dict(row, list(members))))
    return paged(items, page, total=total, source="stored wallets, smart-money trades and activity",
                 note="Clusters are evidence-based hints (shared funder, direct transfers, repeated co-buying), not proof of ownership.")


@router.get("/wallets/{address}/cluster", summary="The cluster a wallet belongs to, if any")
async def wallet_cluster(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN), session: AsyncSession = Depends(get_session),
):
    try:
        chain = await wi.resolve_wallet_chain(session, address, chain)
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    member = await session.scalar(select(WalletClusterMember).where(
        WalletClusterMember.chain == chain, WalletClusterMember.wallet == address))
    if member is None:
        return ok({"chain": chain, "wallet": address, "cluster": None})
    row = await session.get(WalletCluster, member.cluster_id)
    members = (await session.scalars(select(WalletClusterMember.wallet).where(WalletClusterMember.cluster_id == row.id))).all()
    return ok(wi._json_safe({"chain": chain, "wallet": address, "cluster": intel.cluster_dict(row, list(members))}))


@router.post("/clusters/refresh", summary="Rebuild the clusters now (the worker also does this periodically)")
async def refresh_clusters(session: AsyncSession = Depends(get_session)):
    return ok(await intel.refresh_clusters(session))


# ------------------------------------------------------------------ token intelligence

@router.get("/tokens/{address}/history", summary="Recorded price / liquidity / holders of a token over time, with liquidity-removal and holder-growth verdicts")
async def token_history_series(address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN), hours: float = Query(48, ge=1, le=336),
                               session: AsyncSession = Depends(get_session)):
    from app.services import token_history

    series = await token_history.history(session, chain, address, hours)
    if not series:
        raise ApiError(404, "not_found", "No snapshots recorded for this token yet. The worker records the tokens it ranks every 10 minutes.")
    from app.analyzers import token_history as th

    return ok(wi._json_safe({"points": series, "analysis": th.summary(series, series[-1]["at"].__class__.now(series[-1]["at"].tzinfo))}),
              source="token_snapshots (recorded by the worker)",
              note="Verdicts need at least 3 snapshots over 30+ minutes; otherwise they are 'unknown'. Volume is not analysed: the provider's volume fields are not comparable over time.")


@router.get("/tokens/{address}/lifecycle/history", summary="Stored lifecycle stage changes of a token")
async def lifecycle_history(address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN), limit: int = Query(100, ge=1, le=500),
                            session: AsyncSession = Depends(get_session)):
    return ok(wi._json_safe(await token_intel.lifecycle_history(session, chain, address, limit)),
              source="token_lifecycle_events (recorded by the worker for tokens with smart-money activity)")


@router.get("/tokens/{address}/intelligence", summary="The full token page: info, risk checks, smart money, lifecycle, signals")
async def token_intelligence(
    address: str, chain: str = Query("auto", pattern="^(auto|sol|bsc|base|eth|robinhood|arc|stable|elysium)$"),
    live: bool = Query(False, description="also read GMGN info / security / holders (costs provider requests)"),
    session: AsyncSession = Depends(get_session),
):
    report = await _inspect(address, chain) if live else None
    try:
        profile = await token_intel.token_profile(session, None if chain == "auto" else chain, address, report)
    except ValueError as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    if not live and profile["chain"] is None:
        raise ApiError(404, "not_found", "No stored data for this token. Try live=true.")
    return ok(wi._json_safe(profile), source="gmgn (when live) + stored smart-money, signals and lifecycle data")


@router.get("/compare/tokens", summary="Compare up to 6 tokens side by side")
async def compare_tokens(
    items: str = Query(..., description="comma-separated chain:address pairs, e.g. sol:Mint...,bsc:0x...", max_length=800),
    live: bool = False, session: AsyncSession = Depends(get_session),
):
    pairs = []
    for raw in [i.strip() for i in items.split(",") if i.strip()]:
        chain, _, address = raw.partition(":")
        if not address:
            chain, address = "", raw
        pairs.append((chain or None, address))
    if not 1 <= len(pairs) <= 6:
        raise ApiError(422, "validation_error", "Give between 1 and 6 tokens.")
    reports = {}
    if live:
        for chain, address in pairs:
            reports[address] = await _inspect(address, chain)
    return ok(wi._json_safe(await token_intel.compare(session, pairs, reports)), source="stored data" + (" + live GMGN" if live else ""))


@router.get("/lifecycle/changes", summary="Recent lifecycle stage changes across all tokens")
async def lifecycle_changes(
    stage: str | None = Query(None, max_length=30), chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    only_changes: bool = Query(True, description="skip the first recorded stage of a token"),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    from app.database.models import TokenLifecycleEvent

    query = select(TokenLifecycleEvent)
    if stage:
        query = query.where(TokenLifecycleEvent.stage == stage)
    if chain:
        query = query.where(TokenLifecycleEvent.chain == chain)
    if only_changes:
        query = query.where(TokenLifecycleEvent.previous_stage.is_not(None))
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await session.scalars(query.order_by(TokenLifecycleEvent.at.desc()).offset(page.offset).limit(page.limit))).all()
    return paged(wi._json_safe([token_intel.event_dict(e) for e in rows]), page, total=total, source="token_lifecycle_events")


@router.get("/tokens/{address}/trades", summary="The REAL buys and sells of a token (fake trades are hidden and counted)")
async def token_trades(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    side: str | None = Query(None, pattern="^(buy|sell)$"),
    show_filtered: bool = Query(False, description="also list the hidden trades with the reason each was hidden"),
    min_usd: float = Query(50, ge=0), page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    from app.analyzers import trade_quality

    try:
        chain, trades = await intel.token_trades_raw(session, chain, address)
    except ValueError as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    if not trades:
        raise ApiError(404, "not_found", "No smart-money trades are stored for this token.")
    real, filtered, counts = trade_quality.split(trades, min_usd)
    rows = real + (filtered if show_filtered else [])
    if side:
        rows = [t for t in rows if t["side"] == side]
    rows.sort(key=lambda t: t["traded_at"], reverse=True)
    items = [{"time": t["traded_at"], "side": t["side"], "usd": t.get("amount_usd"), "price_usd": t.get("price_usd"), "wallet": t["wallet"],
              "wallet_name": t.get("wallet_name"), "wallet_tags": t.get("wallet_tags") or [], "source": t.get("source"),
              "closes_position": t.get("is_open_or_close") == 1 and t["side"] == "sell", "tx_hash": t.get("tx_hash"),
              "filtered_reasons": t.get("filtered_reasons", [])} for t in rows]
    return paged(wi._json_safe(items[page.offset:page.offset + page.limit]), page, total=len(items), chain=chain, token_address=address,
                 summary=trade_quality.summarize(real, filtered, counts),
                 source="stored GMGN smart-money / KOL trades",
                 note="Only trades by GMGN-tagged smart-money / KOL wallets are recorded; this is not every trade of the token. "
                      "Hidden: wash-trader wallets, same-wallet round trips within 2 minutes, price outliers, duplicates, empty rows and trades under min_usd.")
