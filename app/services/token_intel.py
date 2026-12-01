"""Token intelligence: the combined page of one token, lifecycle history and comparison of several tokens."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    EarlyEntry,
    Signal,
    SmartMoneyTrade,
    TokenLifecycleEvent,
    WatchlistItem,
)
from app.services import data_quality, smart_timeline, token_history
from app.services import early_entries as ee
from app.services import intelligence as intel
from app.services import signals as signal_service
from app.services.safety import cache_key
from app.services.smart_money import SECURITY_KEY, load_snapshot, stock_predicate

LOGGER = logging.getLogger(__name__)
RECORD_LIMIT = 200


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# ------------------------------------------------------------------ lifecycle history

async def record_lifecycle(session: AsyncSession, now: datetime | None = None, limit: int = RECORD_LIMIT) -> dict[str, int]:
    """Store a lifecycle event for every token whose stage changed (or that has no event yet).

    Covers tokens with smart-money trades in the last 24 hours. Uses stored data only (no provider calls); tokens the
    safety gate blocked are recorded as ``high_risk``."""
    now = now or datetime.now(UTC)
    tokens = (await session.execute(
        select(SmartMoneyTrade.chain, SmartMoneyTrade.token_address, func.max(SmartMoneyTrade.traded_at), func.max(SmartMoneyTrade.token_symbol))
        .where(SmartMoneyTrade.traded_at >= now - timedelta(hours=24)).group_by(SmartMoneyTrade.chain, SmartMoneyTrade.token_address)
        .order_by(func.max(SmartMoneyTrade.traded_at).desc()).limit(limit))).all()
    blocked, _ = await load_snapshot(session, SECURITY_KEY)
    blocked = blocked or {}
    recorded = checked = 0
    hidden = await stock_predicate(session)
    for chain, token, _, listed_symbol in tokens:
        if hidden(chain, listed_symbol, token):
            continue
        checked += 1
        data = await intel.token_lifecycle(session, chain, token, now=now)
        risk_level = "critical" if (blocked.get(cache_key(chain, token)) or {}).get("status") == "blocked" else None
        if risk_level:
            data["stage"], data["evidence"], data["confidence"] = "high_risk", ["blocked by the safety gate"], "high"
        last = await session.scalar(select(TokenLifecycleEvent).where(
            TokenLifecycleEvent.chain == chain, TokenLifecycleEvent.token_address == token
        ).order_by(TokenLifecycleEvent.at.desc()).limit(1))
        if data["stage"] == "unknown" or (last and last.stage == data["stage"]):
            continue
        symbol = await session.scalar(select(SmartMoneyTrade.token_symbol).where(
            SmartMoneyTrade.chain == chain, SmartMoneyTrade.token_address == token, SmartMoneyTrade.token_symbol.is_not(None)).limit(1))
        session.add(TokenLifecycleEvent(chain=chain, token_address=token, token_symbol=symbol, stage=data["stage"],
                                        previous_stage=last.stage if last else None, confidence=data["confidence"],
                                        evidence=data["evidence"], at=now))
        recorded += 1
    await session.commit()
    return {"checked": checked, "recorded": recorded}


def event_dict(e: TokenLifecycleEvent) -> dict[str, Any]:
    return {"chain": e.chain, "token_address": e.token_address, "symbol": e.token_symbol, "stage": e.stage,
            "previous_stage": e.previous_stage, "confidence": e.confidence, "evidence": e.evidence or [], "at": _aware(e.at)}


async def lifecycle_history(session: AsyncSession, chain: str | None, token: str, limit: int = 100) -> list[dict[str, Any]]:
    query = select(TokenLifecycleEvent).where(func.lower(TokenLifecycleEvent.token_address) == token.lower())
    if chain:
        query = query.where(TokenLifecycleEvent.chain == chain)
    rows = (await session.scalars(query.order_by(TokenLifecycleEvent.at.desc()).limit(limit))).all()
    return [event_dict(e) for e in rows]


# ------------------------------------------------------------------ the token page

def _info(report: dict[str, Any]) -> dict[str, Any]:
    keys = ("chain", "address", "name", "symbol", "launchpad", "created_at", "price_usd", "market_cap_usd", "fdv_usd", "liquidity_usd",
            "volume_24h_usd", "holder_count", "change", "activity_24h", "links", "security")
    info = {k: report.get(k) for k in keys}
    act = report.get("activity_24h") or {}
    buys, sells = act.get("buys"), act.get("sells")
    info["buy_sell_ratio"] = round(buys / sells, 3) if buys is not None and sells else None
    return info


async def token_profile(session: AsyncSession, chain: str | None, address: str, report: dict[str, Any] | None = None,
                        now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    if report:
        chain = report["chain"]
    chain, trades = await intel.token_trades(session, chain, address)
    profile: dict[str, Any] = {"chain": chain, "token_address": address, "as_of": now, "live": bool(report),
                               "info": _info(report) if report else None, "missing": []}
    if not report:
        profile["missing"] += ["info", "security checks", "holders", "risk engine (need live=true: GMGN requests)"]
    quality: dict[str, Any] = {}
    if report:
        info_values = {k: report.get(k) for k in ("price_usd", "market_cap_usd", "fdv_usd", "liquidity_usd", "volume_24h_usd", "holder_count", "created_at")}
        info_values["security"] = report.get("security") or None
        info_values["holders_list"] = report.get("holders")
        quality["info"] = data_quality.describe("gmgn token info / security / holders", now, info_values, live=True, now=now)
    if report:
        engine = await intel.token_risk_engine(session, report, now)
        profile["risk"] = {k: engine[k] for k in ("overall", "level", "label", "coverage", "groups", "notes", "checks", "check_summary")}
        holders = report.get("holders")
        profile["holders"] = {"count": report.get("holder_count"), "metrics": holders["metrics"] if holders else None,
                              "top": (holders["nodes"][:10] if holders else []), "clusters": (holders["clusters"][:5] if holders else []),
                              "error": report.get("holders_error")}
    if chain and trades:
        profile["smart_money"] = {
            "consensus": (await intel.token_consensus(session, chain, address, 24, now))["consensus"],
            "timeline_24h": smart_timeline.build_timeline(trades, "24h", now)["summary"],
            "first_seen_at": min(t["traded_at"] for t in trades), "stored_trades": len(trades),
        }
    else:
        profile["smart_money"] = None
        profile["missing"].append("smart-money activity (no stored trades for this token)")
    lifecycle = await intel.token_lifecycle(session, chain, address, live=report, now=now)
    if trades:
        quality["smart_money"] = data_quality.describe("stored smart-money trades", max(t["traded_at"] for t in trades),
                                                       {"trades": len(trades) or None}, live=False, now=now)
    profile["data_quality"] = quality
    profile["lifecycle"] = {**lifecycle, "history": (await lifecycle_history(session, chain, address, 50))}
    sigs = (await session.scalars(select(Signal).where(Signal.chain == chain, func.lower(Signal.token_address) == address.lower())
                                  .order_by(Signal.detected_at.desc()).limit(20))).all() if chain else []
    profile["signals"] = [signal_service.signal_dict(s) for s in sigs]
    entries = (await session.scalars(select(EarlyEntry).where(
        EarlyEntry.kind == "entry", EarlyEntry.chain == chain, func.lower(EarlyEntry.token_address) == address.lower())
        .order_by(EarlyEntry.event_at.desc()).limit(20))).all() if chain else []
    profile["early_entries"] = [ee.entry_dict(e) for e in entries]
    profile["price_history"] = {"source": "stored smart-money trade prices (observed points, not candles; use the chart endpoint for candles)",
                                "points": [{"t": t["traded_at"], "price_usd": t["price_usd"]} for t in sorted(trades, key=lambda t: t["traded_at"]) if t.get("price_usd")][-200:]}
    series = await token_history.history(session, chain, address, 48, now) if chain else []
    analysis = token_history.th.summary(series, now)
    step = max(1, len(series) // 100)
    profile["history"] = {"source": "snapshots recorded by the worker (the providers keep no history); starts when the app first ranked the token",
                          "points": series[::step], "analysis": analysis}
    if len(series) < 3:
        profile["missing"] += ["liquidity / holder history (fewer than 3 snapshots recorded so far)"]
    profile["missing"] += ["volume history (provider volume fields are not comparable over time)"]
    watched = await session.scalar(select(WatchlistItem.id).where(WatchlistItem.chain == chain, func.lower(WatchlistItem.address) == address.lower())) if chain else None
    profile["watchlisted"] = bool(watched)
    return profile


async def compare(session: AsyncSession, items: list[tuple[str | None, str]], reports: dict[str, dict[str, Any]] | None = None,
                  now: datetime | None = None) -> list[dict[str, Any]]:
    """Side-by-side rows. ``reports`` maps address -> live inspector report (optional)."""
    now = now or datetime.now(UTC)
    rows = []
    for chain, address in items:
        report = (reports or {}).get(address)
        try:
            profile = await token_profile(session, chain, address, report, now)
        except ValueError as exc:
            rows.append({"token_address": address, "error": str(exc)})
            continue
        info = profile.get("info") or {}
        consensus = (profile.get("smart_money") or {}).get("consensus") or {}
        rows.append({
            "chain": profile["chain"], "token_address": address, "symbol": info.get("symbol"),
            "price_usd": info.get("price_usd"), "market_cap_usd": info.get("market_cap_usd"), "fdv_usd": info.get("fdv_usd"),
            "liquidity_usd": info.get("liquidity_usd"), "volume_24h_usd": info.get("volume_24h_usd"), "holders": info.get("holder_count"),
            "buy_sell_ratio": info.get("buy_sell_ratio"),
            "risk_level": (profile.get("risk") or {}).get("level"), "risk_score": (profile.get("risk") or {}).get("overall"),
            "consensus_score": consensus.get("score"), "consensus_level": consensus.get("level"),
            "independent_buyers": consensus.get("independent_buyers"), "lifecycle": profile["lifecycle"]["stage"],
            "signals": len(profile["signals"]), "live": profile["live"],
        })
    return rows
