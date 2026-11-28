"""Wallet Intelligence, early entries and the smart-money timeline (/api/v1)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers.wallet_pnl import WINDOWS as PNL_WINDOWS
from app.api.v1.common import Access, ApiError, Page, ok, paged, pagination, parse_time
from app.config.settings import get_settings
from app.database.models import (
    EarlyEntry,
    Wallet,
    WalletPerformance,
    WalletPosition,
    WalletSnapshot,
    WalletTrade,
)
from app.database.session import get_session
from app.services import early_entries as ee
from app.services import smart_timeline
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["wallets"])

CHAIN_PATTERN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"
WINDOW_PATTERN = "^(" + "|".join(PNL_WINDOWS) + ")$"
LIMITATIONS = [
    "Computed performance uses the trades stored for this wallet; coverage.history_complete says whether they reach "
    "back to its first trade. Sells without a recorded purchase are excluded, never counted as profit.",
    "Unrealized PnL needs a current price per open token (from the latest holdings snapshot); unpriced tokens are listed.",
    "Provider-reported numbers (GMGN) cover 1d / 7d / 30d / all; 24h and 90d exist only as computed values.",
    "A wallet is never called profitable from trading volume: a verdict needs enough closed positions.",
]


async def _resolve(session: AsyncSession, address: str, chain: str | None) -> str:
    try:
        return await wi.resolve_wallet_chain(session, address, chain)
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", f"{exc}. Track it first: POST /api/v1/wallets/tracked") from exc


async def _wallet(session: AsyncSession, address: str, chain: str | None) -> Wallet:
    chain = await _resolve(session, address, chain)
    wallet = await wi.get_wallet(session, chain, address)
    if wallet is None:
        raise ApiError(404, "not_found", "Unknown wallet. Track it first: POST /api/v1/wallets/tracked")
    return wallet


# ------------------------------------------------------------------ list / track

WALLET_SORTS = {"total_profit", "realized_30d", "roi_30d", "last_trade", "first_seen"}


@router.get("/wallets", summary="Known wallets with provider-reported PnL")
async def list_wallets(
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    tracked: bool | None = Query(None),
    q: str | None = Query(None, max_length=80, description="address or name contains"),
    min_total_profit_usd: float | None = Query(None, description="provider all-time total profit"),
    sort: str = Query("total_profit", pattern="^(" + "|".join(sorted(WALLET_SORTS)) + ")$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    page: Page = Depends(pagination),
    session: AsyncSession = Depends(get_session),
):
    query = select(Wallet)
    if chain:
        query = query.where(Wallet.chain == chain)
    if tracked is not None:
        query = query.where(Wallet.tracked == tracked)
    if q:
        like = f"%{q.lower()}%"
        query = query.where(func.lower(Wallet.address).like(like) | func.lower(func.coalesce(Wallet.name, "")).like(like))
    wallets = (await session.scalars(query)).all()
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for period in ("all", "30d"):
        newest = (select(WalletSnapshot.chain, WalletSnapshot.wallet, func.max(WalletSnapshot.captured_at).label("t"))
                  .where(WalletSnapshot.period == period, WalletSnapshot.source == "gmgn_profits")
                  .group_by(WalletSnapshot.chain, WalletSnapshot.wallet).subquery())
        rows = (await session.scalars(select(WalletSnapshot).join(newest, (WalletSnapshot.chain == newest.c.chain) & (
            WalletSnapshot.wallet == newest.c.wallet) & (WalletSnapshot.captured_at == newest.c.t)).where(
            WalletSnapshot.period == period, WalletSnapshot.source == "gmgn_profits"))).all()
        for r in rows:
            cost = r.realized_cost_usd
            latest[(r.chain, r.wallet, period)] = {
                "realized_profit_usd": float(r.realized_profit_usd) if r.realized_profit_usd is not None else None,
                "unrealized_profit_usd": float(r.unrealized_profit_usd) if r.unrealized_profit_usd is not None else None,
                "total_profit_usd": float(r.total_profit_usd) if r.total_profit_usd is not None else None,
                "roi": float(r.realized_profit_usd / cost) if r.realized_profit_usd is not None and cost else None,
                "buys": r.buys, "sells": r.sells, "captured_at": wi._aware(r.captured_at),
            }
    items = []
    for w in wallets:
        provider = {p: latest.get((w.chain, w.address, p)) for p in ("all", "30d")}
        total = (provider["all"] or {}).get("total_profit_usd")
        if min_total_profit_usd is not None and (total is None or total < min_total_profit_usd):
            continue
        items.append({**wi.wallet_dict(w), "provider": provider})

    def key(item):
        p = item["provider"]
        values = {
            "total_profit": (p["all"] or {}).get("total_profit_usd"), "realized_30d": (p["30d"] or {}).get("realized_profit_usd"),
            "roi_30d": (p["30d"] or {}).get("roi"),
            "last_trade": item["last_trade_at"].timestamp() if item["last_trade_at"] else None,
            "first_seen": item["first_seen_at"].timestamp() if item["first_seen_at"] else None,
        }
        return values[sort]

    known = sorted((i for i in items if key(i) is not None), key=key, reverse=(order == "desc"))
    items = known + [i for i in items if key(i) is None]  # wallets without data last
    return paged(items, page, source="gmgn portfolio profits (provider-reported); computed metrics are on the wallet page")


@router.post("/wallets/tracked", status_code=201, summary="Track a wallet (synced in depth by the worker)")
async def track_wallet(
    address: str = Query(..., min_length=20, max_length=100, pattern="^[A-Za-z0-9]+$"),
    chain: str = Query(..., pattern=CHAIN_PATTERN),
    session: AsyncSession = Depends(get_session),
):
    if chain not in get_settings().gmgn_chain_list:
        raise ApiError(422, "unsupported_chain", f"{chain} has no wallet data in the configured providers (GMGN).")
    wallet = await wi.set_tracked(session, chain, address, True)
    return ok(wi.wallet_dict(wallet), note="The worker syncs trades, PnL snapshots and positions within a few minutes.")


@router.delete("/wallets/tracked/{chain}/{address}", summary="Stop tracking a wallet (stored history is kept)")
async def untrack_wallet(chain: str, address: str, session: AsyncSession = Depends(get_session)):
    wallet = await wi.get_wallet(session, chain, address)
    if wallet is None:
        raise ApiError(404, "not_found", "Unknown wallet.")
    wallet.tracked = False
    await session.commit()
    return ok({"tracked": False})


# ------------------------------------------------------------------ profile / performance

@router.get("/wallets/{address}", summary="Wallet profile: provider PnL, computed performance, positions, early entries")
async def wallet_profile(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    session: AsyncSession = Depends(get_session),
):
    wallet = await _wallet(session, address, chain)
    report = await wi.compute_performance(session, wallet, persist=False)
    positions = (await session.scalars(select(WalletPosition).where(
        WalletPosition.chain == wallet.chain, WalletPosition.wallet == wallet.address
    ).order_by(WalletPosition.usd_value.desc()).limit(50))).all()
    return ok({
        "wallet": wi.wallet_dict(wallet),
        "provider": await wi.provider_snapshots(session, wallet.chain, wallet.address),
        "computed": {k: report[k] for k in ("windows", "unrealized", "coverage")},
        "positions": [{
            "token_address": p.token_address, "symbol": p.token_symbol,
            "balance": float(p.balance) if p.balance is not None else None,
            "usd_value": float(p.usd_value) if p.usd_value is not None else None,
            "bought_cost_usd": float(p.bought_cost_usd) if p.bought_cost_usd is not None else None,
            "realized_profit_usd": float(p.realized_profit_usd) if p.realized_profit_usd is not None else None,
            "unrealized_profit_usd": float(p.unrealized_profit_usd) if p.unrealized_profit_usd is not None else None,
            "total_profit_usd": float(p.total_profit_usd) if p.total_profit_usd is not None else None,
            "start_holding_at": wi._aware(p.start_holding_at), "updated_at": wi._aware(p.updated_at),
        } for p in positions],
        "early_entries": await ee.wallet_entry_summary(session, wallet.chain, wallet.address),
        "limitations": LIMITATIONS,
    }, source="gmgn (portfolio profits/stats/holdings/activity) + local replay of stored trades")


@router.get("/wallets/{address}/performance", summary="Computed performance for one window (FIFO, partial sells, fees)")
async def wallet_performance(
    address: str, window: str = Query("all", pattern=WINDOW_PATTERN),
    chain: str | None = Query(None, pattern=CHAIN_PATTERN), session: AsyncSession = Depends(get_session),
):
    wallet = await _wallet(session, address, chain)
    report = await wi.compute_performance(session, wallet, persist=False)
    data = {
        "wallet": {"chain": wallet.chain, "address": wallet.address}, "window": window, "metrics": report["windows"][window],
        "unrealized": report["unrealized"], "coverage": report["coverage"], "limitations": LIMITATIONS,
    }
    if window == "all":
        data.update({"curve": report["curve"], "tokens": report["tokens"][:100], "open_positions": report["open_positions"][:50]})
    return ok(data)


@router.get("/wallets/{address}/history", summary="Stored snapshots: provider PnL over time, or the computed metrics' history")
async def wallet_history(
    address: str,
    kind: str = Query("provider", pattern="^(provider|computed)$"),
    period: str = Query("all", pattern="^(1d|7d|30d|all|24h|90d)$"),
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    wallet = await _wallet(session, address, chain)
    if kind == "provider":
        if period in ("24h", "90d"):
            raise ApiError(422, "validation_error", "provider snapshots exist for 1d, 7d, 30d and all")
        conditions = [WalletSnapshot.chain == wallet.chain, WalletSnapshot.wallet == wallet.address,
                      WalletSnapshot.period == period, WalletSnapshot.source == "gmgn_profits"]
        total = await session.scalar(select(func.count()).select_from(WalletSnapshot).where(*conditions)) or 0
        rows = (await session.scalars(select(WalletSnapshot).where(*conditions).order_by(
            WalletSnapshot.captured_at.desc()).limit(page.limit).offset(page.offset))).all()
        items = [{"captured_at": wi._aware(r.captured_at), "realized_profit_usd": r.realized_profit_usd,
                  "unrealized_profit_usd": r.unrealized_profit_usd, "total_profit_usd": r.total_profit_usd,
                  "total_cost_usd": r.total_cost_usd, "buys": r.buys, "sells": r.sells} for r in rows]
        return paged(wi._json_safe(items), page, total=int(total), kind="provider", period=period)
    if period in ("1d",):
        raise ApiError(422, "validation_error", "computed history exists for 24h, 7d, 30d, 90d and all")
    window = {"1d": "24h"}.get(period, period)
    conditions = [WalletPerformance.chain == wallet.chain, WalletPerformance.wallet == wallet.address,
                  WalletPerformance.window == window]
    total = await session.scalar(select(func.count()).select_from(WalletPerformance).where(*conditions)) or 0
    rows = (await session.scalars(select(WalletPerformance).where(*conditions).order_by(
        WalletPerformance.computed_at.desc()).limit(page.limit).offset(page.offset))).all()
    items = [{"computed_at": wi._aware(r.computed_at), "reliability": r.reliability, "metrics": r.metrics} for r in rows]
    return paged(wi._json_safe(items), page, total=int(total), kind="computed", window=window)


@router.get("/wallets/{address}/trades", summary="Stored wallet trades (permanent history)")
async def wallet_trades(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    token: str | None = Query(None, max_length=120),
    side: str | None = Query(None, pattern="^(buy|sell|transfer_in|transfer_out)$"),
    since: str | None = Query(None), until: str | None = Query(None),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    wallet = await _wallet(session, address, chain)
    conditions = [WalletTrade.chain == wallet.chain, WalletTrade.wallet == wallet.address]
    if token:
        conditions.append(func.lower(WalletTrade.token_address) == token.lower())
    if side:
        conditions.append(WalletTrade.side == side)
    if (start := parse_time(since, "since")):
        conditions.append(WalletTrade.traded_at >= start)
    if (end := parse_time(until, "until")):
        conditions.append(WalletTrade.traded_at <= end)
    total = await session.scalar(select(func.count()).select_from(WalletTrade).where(*conditions)) or 0
    rows = (await session.scalars(select(WalletTrade).where(*conditions).order_by(
        WalletTrade.traded_at.desc(), WalletTrade.id.desc()).limit(page.limit).offset(page.offset))).all()
    items = [{**wi.trade_row_dict(t), "source": t.source} for t in rows]
    return paged(wi._json_safe(items), page, total=int(total), coverage={
        "history_complete": bool(wallet.history_complete), "from": wi._utc(wallet.history_oldest_ts),
        "to": wi._utc(wallet.history_newest_ts)})


# ------------------------------------------------------------------ early entries

@router.get("/early-entries", summary="Early entries (wallet bought a young token) and smart exits")
async def list_early_entries(
    chain: str | None = Query(None, pattern=CHAIN_PATTERN), wallet: str | None = Query(None, max_length=120),
    token: str | None = Query(None, max_length=120), kind: str = Query("entry", pattern="^(entry|exit)$"),
    status: str | None = Query(None, pattern="^(pending|partial|complete|nodata)$"),
    min_score: float | None = Query(None, ge=0, le=100),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    conditions = [EarlyEntry.kind == kind]
    if chain:
        conditions.append(EarlyEntry.chain == chain)
    if wallet:
        conditions.append(func.lower(EarlyEntry.wallet) == wallet.lower())
    if token:
        conditions.append(func.lower(EarlyEntry.token_address) == token.lower())
    if status:
        conditions.append(EarlyEntry.status == status)
    if min_score is not None:
        conditions.append(EarlyEntry.score >= min_score)
    total = await session.scalar(select(func.count()).select_from(EarlyEntry).where(*conditions)) or 0
    rows = (await session.scalars(select(EarlyEntry).where(*conditions).order_by(
        EarlyEntry.event_at.desc(), EarlyEntry.id.desc()).limit(page.limit).offset(page.offset))).all()
    return paged(wi._json_safe([ee.entry_dict(r) for r in rows]), page, total=int(total),
                 note="Outcomes use only candles after the entry and only horizons that have matured; "
                      "score is null until a horizon matures. Entries need a known token creation time.")


@router.get("/wallets/{address}/early-entries", summary="One wallet's early entries, exits and Early Entry Score")
async def wallet_early_entries(
    address: str, chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    page: Page = Depends(pagination), session: AsyncSession = Depends(get_session),
):
    wallet = await _wallet(session, address, chain)
    conditions = [EarlyEntry.chain == wallet.chain, EarlyEntry.wallet == wallet.address]
    total = await session.scalar(select(func.count()).select_from(EarlyEntry).where(*conditions)) or 0
    rows = (await session.scalars(select(EarlyEntry).where(*conditions).order_by(
        EarlyEntry.event_at.desc()).limit(page.limit).offset(page.offset))).all()
    return paged(wi._json_safe([ee.entry_dict(r) for r in rows]), page, total=int(total),
                 summary=wi._json_safe(await ee.wallet_entry_summary(session, wallet.chain, wallet.address)))


# ------------------------------------------------------------------ smart-money timeline

@router.get("/tokens/{address}/smart-money-timeline", summary="Smart-money activity timeline of one token")
async def token_timeline(
    address: str, window: str = Query("24h", pattern="^(1h|6h|24h|7d|30d)$"),
    chain: str | None = Query(None, pattern=CHAIN_PATTERN), session: AsyncSession = Depends(get_session),
):
    try:
        data = await smart_timeline.token_timeline(
            session, chain, address, window, cluster_min=get_settings().smart_money_cluster_min_wallets)
    except ValueError as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    if data["history_starts_at"] is None:
        raise ApiError(404, "not_found", "No smart-money trades are stored for this token.")
    return ok(wi._json_safe(data), source="gmgn track smartmoney/kol, stored locally",
              note="Windows longer than the stored history only cover the period since history_starts_at.")
