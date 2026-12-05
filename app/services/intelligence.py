"""Phase 2 Intelligence Engine: clusters, consensus, lifecycle and the combined risk engine.

Everything is computed from stored data (smart_money_trades, wallet_trades, wallets, wallet_performance,
early_entries, token_meta); the risk engine additionally needs one live token inspection.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import trade_quality
from app.analyzers.clusters import build_clusters
from app.analyzers.consensus import compute_consensus, wallet_weight
from app.analyzers.lifecycle import classify_lifecycle
from app.analyzers.risk_checks import build_checks
from app.analyzers.risk_checks import summarize as summarize_checks
from app.analyzers.risk_engine import assess
from app.database.models import (
    SmartMoneyTrade,
    TokenMeta,
    Wallet,
    WalletCluster,
    WalletClusterMember,
    WalletPerformance,
    WalletTrade,
)
from app.services.early_entries import wallet_entry_summary
from app.services.smart_money import trade_to_dict

LOGGER = logging.getLogger(__name__)
CLUSTER_LOOKBACK_DAYS = 90


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# ------------------------------------------------------------------ clusters

async def refresh_clusters(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Rebuild every chain's clusters from the stored data (replace-all in one transaction)."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=CLUSTER_LOOKBACK_DAYS)
    wallets = (await session.scalars(select(Wallet))).all()
    by_chain: dict[str, list[Wallet]] = {}
    for w in wallets:
        by_chain.setdefault(w.chain, []).append(w)
    smart = (await session.execute(
        select(SmartMoneyTrade.chain, SmartMoneyTrade.wallet, SmartMoneyTrade.token_address, SmartMoneyTrade.traded_at)
        .where(SmartMoneyTrade.side == "buy", SmartMoneyTrade.traded_at >= since))).all()
    own = (await session.execute(
        select(WalletTrade.chain, WalletTrade.wallet, WalletTrade.token_address, WalletTrade.traded_at)
        .where(WalletTrade.side == "buy", WalletTrade.traded_at >= since))).all()
    moves = (await session.execute(
        select(WalletTrade.chain, WalletTrade.wallet, WalletTrade.counterparty)
        .where(WalletTrade.side.in_(("transfer_in", "transfer_out")), WalletTrade.counterparty.is_not(None)))).all()
    buys: dict[str, set[tuple[str, str, datetime]]] = {}
    for chain, wallet, token, at in [*smart, *own]:
        buys.setdefault(chain, set()).add((wallet, token, _aware(at)))
    transfers: dict[str, list[tuple[str, str]]] = {}
    for chain, wallet, other in moves:
        transfers.setdefault(chain, []).append((wallet, other))

    await session.execute(delete(WalletClusterMember))
    await session.execute(delete(WalletCluster))
    total = members = 0
    for chain, rows in by_chain.items():
        clusters = build_clusters(
            [{"address": w.address, "funded_by": w.funded_by} for w in rows],
            sorted(buys.get(chain, ()), key=lambda b: b[2]), transfers.get(chain, []))
        for c in clusters:
            row = WalletCluster(chain=chain, key=c["key"], size=c["size"], confidence=c["confidence"],
                                evidence=c["evidence"], computed_at=now)
            session.add(row)
            await session.flush()
            session.add_all(WalletClusterMember(cluster_id=row.id, chain=chain, wallet=a) for a in c["members"])
            total += 1
            members += c["size"]
    await session.commit()
    return {"clusters": total, "wallets_in_clusters": members}


def cluster_dict(row: WalletCluster, members: list[str]) -> dict[str, Any]:
    return {"chain": row.chain, "key": row.key, "size": row.size, "confidence": row.confidence,
            "evidence": row.evidence or [], "members": sorted(members), "computed_at": _aware(row.computed_at)}


async def cluster_map(session: AsyncSession, chain: str) -> dict[str, str]:
    """wallet -> cluster key for one chain."""
    rows = (await session.execute(
        select(WalletClusterMember.wallet, WalletCluster.key)
        .join(WalletCluster, WalletCluster.id == WalletClusterMember.cluster_id)
        .where(WalletClusterMember.chain == chain))).all()
    return {wallet: key for wallet, key in rows}


# ------------------------------------------------------------------ wallet weights

async def wallet_weights(session: AsyncSession, chain: str, wallets: list[str],
                         cache: dict[tuple[str, str], float | None] | None = None) -> dict[str, float | None]:
    """Weight per wallet from its latest stored 'all' performance and early-entry score (None = unknown).
    ``cache`` lets a loop over many tokens (the signal scan) compute each wallet once."""
    out: dict[str, float | None] = {}
    for address in wallets:
        if cache is not None and (chain, address) in cache:
            out[address] = cache[(chain, address)]
            continue
        perf = await session.scalar(select(WalletPerformance).where(
            WalletPerformance.chain == chain, WalletPerformance.wallet == address, WalletPerformance.window == "all"
        ).order_by(WalletPerformance.computed_at.desc()).limit(1))
        early = (await wallet_entry_summary(session, chain, address)).get("score")
        assessment = (perf.metrics or {}).get("assessment") if perf else None
        out[address] = wallet_weight(assessment, perf.reliability if perf else None, early)
        if cache is not None:
            cache[(chain, address)] = out[address]
    return out


# ------------------------------------------------------------------ token lookups

async def token_trades_raw(session: AsyncSession, chain: str | None, token: str) -> tuple[str | None, list[dict[str, Any]]]:
    """Every stored smart-money trade of the token, fake ones included."""
    query = select(SmartMoneyTrade).where(func.lower(SmartMoneyTrade.token_address) == token.lower())
    if chain:
        query = query.where(SmartMoneyTrade.chain == chain)
    rows = (await session.scalars(query)).all()
    chains = sorted({r.chain for r in rows})
    if len(chains) > 1:
        raise ValueError(f"this address has smart-money trades on several chains ({', '.join(chains)}): pass ?chain=")
    return (chains[0] if chains else chain), [trade_to_dict(r) for r in rows]


async def token_trades(session: AsyncSession, chain: str | None, token: str) -> tuple[str | None, list[dict[str, Any]]]:
    """The REAL trades of the token: wash trades, round trips, bad prints, duplicates and empty rows are left out of every analysis."""
    chain, trades = await token_trades_raw(session, chain, token)
    return chain, trade_quality.real_only(trades)


async def token_consensus(
    session: AsyncSession, chain: str | None, token: str, window_hours: float, now: datetime | None = None,
    weight_cache: dict[tuple[str, str], float | None] | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    chain, trades = await token_trades(session, chain, token)
    if not chain or not trades:
        return {"chain": chain, "token_address": token, "stored_trades": 0, "consensus": None}
    wallets = sorted({t["wallet"] for t in trades})
    clusters = await cluster_map(session, chain)
    weights = await wallet_weights(session, chain, wallets, weight_cache)
    result = compute_consensus(trades, now, window_hours, weights=weights, cluster_of=clusters)
    return {"chain": chain, "token_address": token, "symbol": next((t["token_symbol"] for t in trades if t["token_symbol"]), None),
            "stored_trades": len(trades), "consensus": result}


def smart_stats(consensus: dict[str, Any], weights: dict[str, float | None], clusters: dict[str, str]) -> dict[str, Any]:
    """Input of the risk engine's smart-money group, derived from a consensus result."""
    buyers = consensus["buyer_wallets"]
    voters = {clusters.get(w) or w for w in weights if w not in consensus["exited_wallets"]}
    rated = [v for v in weights.values() if v is not None]
    return {
        "buyers": buyers, "sellers": consensus["seller_wallets"], "exits": len(consensus["exited_wallets"]),
        "net_pressure": consensus["net_pressure"],
        "buyers_in_one_cluster": buyers >= 2 and consensus["independent_buyers"] == 1,
        "rated_poor_share": (sum(1 for v in rated if v < 1.0) / len(rated)) if rated else None,
        "_voters": len(voters),
    }


async def token_lifecycle(
    session: AsyncSession, chain: str | None, token: str, live: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Lifecycle from stored data; ``live`` (an inspector report) adds liquidity, volume and the 24h change."""
    now = now or datetime.now(UTC)
    chain, trades = await token_trades(session, chain, token)
    meta = None
    if chain:
        meta = await session.scalar(select(TokenMeta).where(TokenMeta.chain == chain, func.lower(TokenMeta.address) == token.lower()))
    created = _aware(meta.created_at) if meta and meta.created_at else None
    if live and live.get("created_at"):
        try:
            created = created or datetime.fromtimestamp(float(live["created_at"]), UTC)
        except (TypeError, ValueError, OSError):
            pass
    priced = [t for t in trades if t.get("price_usd")]
    prices = [t["price_usd"] for t in priced]
    price_now = (live or {}).get("price_usd") or (max(priced, key=lambda t: t["traded_at"])["price_usd"] if priced else None)
    peak = max(prices + ([price_now] if price_now else [])) if prices or price_now else None
    day = [t for t in trades if now - timedelta(hours=24) < t["traded_at"] <= now and (t.get("amount_usd") or 0) >= 50]
    buy_w = {t["wallet"] for t in day if t["side"] == "buy"}
    sell_w = {t["wallet"] for t in day if t["side"] == "sell"}
    flow = sum(t["amount_usd"] if t["side"] == "buy" else -t["amount_usd"] for t in day) if day else None
    exits = len({t["wallet"] for t in day if t["side"] == "sell" and t.get("is_open_or_close") == 1})
    result = classify_lifecycle(
        age_hours=(now - created).total_seconds() / 3600 if created else None,
        price_now=price_now, peak_price=peak, liquidity_usd=(live or {}).get("liquidity_usd"),
        volume_24h_usd=(live or {}).get("volume_24h_usd"), smart_net_flow_usd=flow,
        smart_buyers=len(buy_w), smart_sellers=len(sell_w - buy_w), smart_exits=exits,
        change_24h_pct=None,
    )
    result.update({"chain": chain, "token_address": token, "created_at": created, "live": bool(live),
                   "price_source": "live token info" if live and live.get("price_usd") else "last stored smart-money trade price",
                   "peak_source": "highest price seen in stored smart-money trades (not the full chart)"})
    return result


async def token_risk_engine(
    session: AsyncSession, report: dict[str, Any], now: datetime | None = None,
) -> dict[str, Any]:
    """Combine an inspector report (live) with the stored smart-money behaviour for the same token."""
    now = now or datetime.now(UTC)
    chain, address = report["chain"], report["address"]
    consensus = await token_consensus(session, chain, address, 24 * 7, now)
    smart = None
    if consensus["consensus"]:
        c = consensus["consensus"]
        _, trades = await token_trades(session, chain, address)
        wallets = sorted({t["wallet"] for t in trades})
        weights = await wallet_weights(session, chain, wallets)
        smart = smart_stats(c, weights, await cluster_map(session, chain))
    created = report.get("created_at")
    age = None
    try:
        age = (now - datetime.fromtimestamp(float(created), UTC)).total_seconds() / 3600 if created else None
    except (TypeError, ValueError, OSError):
        pass
    market = {"liquidity_usd": report.get("liquidity_usd"), "market_cap_usd": report.get("market_cap_usd"),
              "volume_24h_usd": report.get("volume_24h_usd"), "age_hours": age,
              "change_1h_pct": (report.get("change") or {}).get("1h")}
    out = assess(gate=report.get("gate"), security=report.get("security") or {}, market=market,
                 holders=report.get("holders"), smart=smart)
    from app.services import token_history

    checks = build_checks(report, smart, now, await token_history.analysis(session, chain, address, now))
    out.update({"chain": chain, "token_address": address, "symbol": report.get("symbol"),
                "smart_money_window_hours": 168, "checks": checks, "check_summary": summarize_checks(checks)})
    return out
