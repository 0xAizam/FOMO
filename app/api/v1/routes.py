"""/api/v1 endpoints. Phase 1a ships the infrastructure plus the endpoints whose data already exists;
wallets, lifecycle, consensus, signals and bots are added by the later phases under the same rules
(envelope, pagination, validation, authentication)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import (
    Access,
    ApiError,
    Page,
    Principal,
    ok,
    paged,
    pagination,
    parse_time,
    require_access,
)
from app.config.settings import get_settings
from app.database.migrate import schema_status
from app.database.models import Alert
from app.database.session import get_session
from app.services import provider_health, watchlist_service
from app.services import smart_money as sm

router = APIRouter(prefix="/api/v1", dependencies=[Access], tags=["v1"])

CHAIN_PATTERN = "^(sol|bsc|base|eth|robinhood|elysium|arc|stable)$"
WINDOWS = {"1h": 60, "6h": 360, "24h": 1440, "7d": 10_080, "30d": 43_200}


def _age(updated: datetime | None) -> int | None:
    return int((datetime.now(UTC) - updated).total_seconds()) if updated else None


@router.get("/health", summary="Service, schema and data-freshness status")
async def health(session: AsyncSession = Depends(get_session)):
    settings = get_settings()
    schema = await schema_status()
    freshness = []
    for key, label in (("hot_tokens", "token discovery"), ("smart_money_tokens", "smart-money aggregation")):
        payload, updated = await sm.load_snapshot(session, key)
        freshness.append({
            "source": label, "updated_at": updated, "age_seconds": _age(updated),
            "records": len(payload) if isinstance(payload, list) else None,
            "fresh": _age(updated) is not None and _age(updated) < 600,
        })
    latest = await session.scalar(select(func.max(sm.SmartMoneyTrade.traded_at)))
    total = await session.scalar(select(func.count()).select_from(sm.SmartMoneyTrade)) or 0
    freshness.append({
        "source": "smart-money trades (stored history)", "updated_at": latest,
        "age_seconds": _age(latest.replace(tzinfo=UTC) if latest and latest.tzinfo is None else latest),
        "records": total, "fresh": None,
    })
    providers = [
        {"name": "gmgn", "enabled": settings.gmgn_enabled, "configured": _gmgn_configured(),
         "note": "one shared API key; roughly 1 request/second, shared by every user of this deployment"},
        {"name": "public_feeds", "enabled": settings.public_feeds_enabled, "configured": True,
         "note": "GeckoTerminal + DexScreener, keyless, rate limited by the providers"},
    ]
    return ok({
        "status": "ok" if schema.get("up_to_date") else "degraded",
        "schema": schema, "chains": settings.chain_list, "providers": providers, "data_freshness": freshness,
        "provider_health": await provider_health.combined(session),
        "history": {"smart_money_retention": "forever" if settings.smart_money_retention_hours == 0
                    else f"{settings.smart_money_retention_hours}h"},
    })


@router.get("/providers/health", summary="Health of every data provider (success rate, latency, failures, failovers)")
async def providers_health(session: AsyncSession = Depends(get_session)):
    items = await provider_health.combined(session)
    return ok(items, note="Counters cover the time since each process started. 'idle' means no recent requests; error TYPES only, never URLs.")


def _gmgn_configured() -> bool:
    from app.providers.gmgn import _api_key_present

    return _api_key_present()


# ------------------------------------------------------------------ tokens

TOKEN_SORTS = {"heat", "market_cap_usd", "liquidity_usd", "volume_usd", "change_1h", "change_5m"}


@router.get("/tokens", summary="Ranked hot tokens (Token Radar) with advanced filters")
async def list_tokens(
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    min_heat: float = Query(0, ge=0, le=100),
    min_liquidity_usd: float = Query(0, ge=0),
    min_market_cap_usd: float = Query(0, ge=0),
    verified_only: bool = Query(False, description="only tokens whose security was actually checked"),
    q: str | None = Query(None, max_length=80, description="symbol or address contains"),
    max_market_cap_usd: float | None = Query(None, ge=0), min_volume_usd: float | None = Query(None, ge=0),
    min_holders: int | None = Query(None, ge=0), max_age_hours: float | None = Query(None, gt=0),
    min_buy_sell_ratio: float | None = Query(None, ge=0), min_smart_buyers: int | None = Query(None, ge=0),
    min_smart_level: str | None = Query(None, pattern="^(weak|medium|strong|very_strong)$"),
    min_net_inflow_usd: float | None = None, max_rug_ratio: float | None = Query(None, ge=0, le=1),
    exclude_flagged: bool = False, lifecycle: str | None = Query(None, max_length=200, description="comma list of lifecycle stages"),
    preset: str | None = Query(None, description="a preset from /discovery/presets (explicit parameters win)"),
    saved: int | None = Query(None, description="id of one of your saved filters (explicit parameters win)"),
    sort: str = Query("heat", pattern="^(" + "|".join(sorted(TOKEN_SORTS)) + ")$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    page: Page = Depends(pagination),
    principal: Principal = Depends(require_access),
    session: AsyncSession = Depends(get_session),
):
    from sqlalchemy import select as sa_select

    from app.database.models import SavedFilter, TokenLifecycleEvent
    from app.services import discovery_filters as df

    explicit = {"chain": chain, "min_heat": min_heat, "min_liquidity_usd": min_liquidity_usd, "min_market_cap_usd": min_market_cap_usd,
                "verified_only": verified_only, "q": q, "max_market_cap_usd": max_market_cap_usd, "min_volume_usd": min_volume_usd,
                "min_holders": min_holders, "max_age_hours": max_age_hours, "min_buy_sell_ratio": min_buy_sell_ratio,
                "min_smart_buyers": min_smart_buyers, "min_smart_level": min_smart_level, "min_net_inflow_usd": min_net_inflow_usd,
                "max_rug_ratio": max_rug_ratio, "exclude_flagged": exclude_flagged, "lifecycle": lifecycle}
    base: dict = {}
    if preset:
        if preset not in df.PRESETS:
            raise ApiError(422, "validation_error", "unknown preset; see /api/v1/discovery/presets")
        base.update(df.PRESETS[preset]["params"])
    if saved is not None:
        row = await session.get(SavedFilter, saved)
        if row is None or row.owner_user_id != principal.user_id:
            raise ApiError(404, "not_found", "unknown saved filter")
        base.update(row.params)
    try:
        filters = df.normalize({**base, **{k: v for k, v in explicit.items() if v not in (None, "", False, 0)}})
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    rows, updated = await sm.load_snapshot(session, "hot_tokens")
    rows = list(rows or [])
    stages: dict = {}
    if filters.get("lifecycle"):
        events = (await session.scalars(sa_select(TokenLifecycleEvent).order_by(TokenLifecycleEvent.at))).all()
        stages = {(e.chain, e.token_address.lower()): e.stage for e in events}  # the latest event per token wins
    rows, dropped = df.apply_filters(rows, filters, stages)
    known = sorted((r for r in rows if r.get(sort) is not None), key=lambda r: r[sort], reverse=(order == "desc"))
    rows = known + [r for r in rows if r.get(sort) is None]  # missing values always last
    return paged(rows, page, as_of=updated, age_seconds=_age(updated), filters_applied=filters, dropped_missing=dropped,
                 source="gmgn trending + public feeds, scored by FOMO (filters read the stored snapshot: no provider requests)")


@router.get("/tokens/{address}/risk", summary="Safety verdict and holder-distribution risk for one contract")
async def token_risk(
    address: str,
    chain: str = Query("auto", pattern="^(auto|sol|bsc|base|eth|robinhood|arc|stable)$"),
):
    from app.providers.gmgn import GmgnClient, GmgnProviderError
    from app.services.inspector import inspect_token

    settings = get_settings()
    if not settings.gmgn_enabled:
        raise ApiError(503, "provider_unavailable", "GMGN is disabled (GMGN_ENABLED=false); no data source for this.")
    client = GmgnClient(command=settings.gmgn_cli_command, request_timeout_seconds=settings.gmgn_request_timeout_seconds,
                        auto_install=False)
    try:
        report = await inspect_token(client, settings, address, None if chain == "auto" else chain)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    except GmgnProviderError as exc:
        text = str(exc)
        status, code = (429, "rate_limited") if "rate limit" in text.lower() else (404, "not_found")
        raise ApiError(status, code, f"Could not read that token: {text}") from exc
    finally:
        await client.aclose()
    holders = report.get("holders")
    return ok({
        "chain": report["chain"], "address": report["address"], "symbol": report.get("symbol"),
        "verdict": report["verdict"], "security_gate": report["gate"], "security": report["security"],
        "holder_count": report.get("holder_count"),
        "holder_risk": holders["risk"] if holders else None,
        "holder_metrics": holders["metrics"] if holders else None,
        "limitations": [
            "A clean result means no red flag was found, never that the token is safe.",
            "Holder analysis covers the top 100 holders only (GMGN limit)."
            + ("" if holders else " No holder list was returned for this token."),
        ],
    }, source="gmgn")


# ------------------------------------------------------------------ smart money

LEVELS = list(sm.LEVELS)


@router.get("/smart-money", summary="Tokens smart-money / KOL wallets are buying, by window")
async def smart_money_tokens(
    window: str = Query("24h", pattern="^(1h|6h|24h|7d|30d)$"),
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    min_level: str = Query("weak", pattern="^(weak|medium|strong|very_strong)$"),
    page: Page = Depends(pagination),
    session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    trades = await sm.recent_trades(session, WINDOWS[window], chain)
    rows = sm.aggregate_tokens(
        trades, min_trade_usd=settings.smart_money_min_trade_usd, cluster_min=settings.smart_money_cluster_min_wallets,
    )
    floor = LEVELS.index(min_level)
    rows = [r for r in rows if LEVELS.index(r["level"]) >= floor]
    oldest = await session.scalar(select(func.min(sm.SmartMoneyTrade.traded_at)))
    return paged(rows, page, window=window, history_starts_at=oldest,
                 note="Windows longer than the stored history only cover the period since history_starts_at.")


@router.get("/smart-money/events", summary="Stored smart-money / KOL trades (permanent history)")
async def smart_money_events(
    chain: str | None = Query(None, pattern=CHAIN_PATTERN),
    token: str | None = Query(None, max_length=80, description="token contract address"),
    wallet: str | None = Query(None, max_length=80),
    side: str | None = Query(None, pattern="^(buy|sell)$"),
    since: str | None = Query(None, description="ISO-8601, inclusive"),
    until: str | None = Query(None, description="ISO-8601, inclusive"),
    min_usd: float | None = Query(None, ge=0),
    include_hidden: bool = Query(False, description="include tokenized stocks and tokens that failed the safety gate"),
    page: Page = Depends(pagination),
    session: AsyncSession = Depends(get_session),
):
    rows, total = await sm.query_events(
        session, chain=chain, token=token, wallet=wallet, side=side, since=parse_time(since, "since"),
        until=parse_time(until, "until"), min_usd=min_usd, include_hidden=include_hidden,
        limit=page.limit, offset=page.offset,
    )
    return paged(rows, page, total=total, source="gmgn track smartmoney/kol, stored locally")


# ------------------------------------------------------------------ alerts

@router.get("/alerts", summary="Alert history")
async def alert_history(
    type: str | None = Query(None, max_length=80, description="e.g. GMGN_SMART_MONEY, GMGN_HOT_TOKEN"),
    since: str | None = Query(None),
    page: Page = Depends(pagination),
    session: AsyncSession = Depends(get_session),
):
    conditions = []
    if type:
        conditions.append(Alert.alert_type == type.upper())
    start = parse_time(since, "since")
    if start:
        conditions.append(Alert.created_at >= start)
    total = await session.scalar(select(func.count()).select_from(Alert).where(*conditions)) or 0
    rows = (await session.scalars(
        select(Alert).where(*conditions).order_by(Alert.created_at.desc(), Alert.id.desc())
        .limit(page.limit).offset(page.offset)
    )).all()
    items = [{
        "id": a.id, "type": a.alert_type, "created_at": a.created_at, "sent": a.sent_at is not None,
        "sent_at": a.sent_at, "payload": a.payload,
    } for a in rows]
    return paged(items, page, total=int(total))


# ------------------------------------------------------------------ watchlists

def _watch_item(item) -> dict[str, Any]:
    payload = item.payload or {}
    return {
        "chain": item.chain, "address": item.address, "symbol": item.symbol or payload.get("symbol"),
        "note": item.note, "added_at": item.created_at,
        "market": {k: payload.get(k) for k in (
            "price_usd", "change_5m", "change_1h", "market_cap_usd", "liquidity_usd", "volume_usd", "holders",
            "smart_degen_count")},
        "refreshed_at": payload.get("refreshed_at"),
    }


@router.get("/watchlists", summary="The watchlist (a single default list until multi-user lands)")
async def get_watchlist(page: Page = Depends(pagination), session: AsyncSession = Depends(get_session)):
    items = [_watch_item(i) for i in await watchlist_service.list_items(session)]
    return paged(items, page, list="default")


@router.post("/watchlists/items", status_code=201, summary="Add a token (chain=auto detects the network)")
async def add_watch_item(
    address: str = Query(..., min_length=20, max_length=80),
    chain: str = Query("auto", pattern="^(auto|sol|bsc|base|eth|robinhood|elysium|arc|stable)$"),
    symbol: str | None = Query(None, max_length=80),
    note: str | None = Query(None, max_length=500),
    session: AsyncSession = Depends(get_session),
):
    if chain == "auto":
        from app.services.inspector import resolve_token

        found = await resolve_token(address)
        if not found:
            raise ApiError(404, "not_found", "Could not find that contract on any supported network.")
        chain, symbol = found["chain"], symbol or found.get("symbol")
    item = await watchlist_service.add_token(session, chain, address, symbol, note)
    await session.commit()
    return ok(_watch_item(item))


@router.delete("/watchlists/items/{chain}/{address}", summary="Remove a token")
async def remove_watch_item(chain: str, address: str, session: AsyncSession = Depends(get_session)):
    removed = await watchlist_service.remove_token(session, chain, address)
    await session.commit()
    if not removed:
        raise ApiError(404, "not_found", "That token is not on the watchlist.")
    return ok({"removed": True})
