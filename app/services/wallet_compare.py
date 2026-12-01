"""Wallet strategy comparison, cross-chain wallet identity and a fixed-size signal portfolio simulation (all from stored data)."""

from __future__ import annotations

import statistics
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import wallet_behavior as wb
from app.database.models import Signal, TraderProfile, Wallet, WalletClusterMember, WalletTrade
from app.services import early_entries as ee
from app.services import wallet_intel as wi
from app.services.signals import signal_dict

HORIZON_COLUMN = {"15m": "return_15m", "1h": "return_1h", "6h": "return_6h", "24h": "return_24h", "7d": "return_7d"}


async def compare_wallets(session: AsyncSession, items: list[tuple[str | None, str]], now: datetime | None = None) -> list[dict[str, Any]]:
    """One row per wallet: style, computed performance, provider PnL, early-entry and timing scores - side by side."""
    now = now or datetime.now(UTC)
    rows = []
    for chain, address in items:
        try:
            chain = await wi.resolve_wallet_chain(session, address, chain)
        except (wi.AmbiguousWallet, LookupError) as exc:
            rows.append({"wallet": address, "error": str(exc)})
            continue
        wallet = await wi.get_wallet(session, chain, address)
        if wallet is None:
            rows.append({"chain": chain, "wallet": address, "error": "wallet is not in the registry (no stored data)"})
            continue
        report = await wi.compute_performance(session, wallet, persist=False)
        raw = [wi.trade_row_dict(t) for t in (await session.scalars(select(WalletTrade).where(
            WalletTrade.chain == chain, WalletTrade.wallet == address).order_by(WalletTrade.traded_at))).all()]
        early = await ee.wallet_entry_summary(session, chain, address)
        style = wb.classify_style(raw)
        timing = await session.scalar(select(TraderProfile).where(TraderProfile.chain == chain, TraderProfile.wallet == address)
                                      .order_by(TraderProfile.computed_on.desc()).limit(1))
        provider = (await wi.provider_snapshots(session, chain, address)).get("all", {}).get("gmgn_profits", {})
        w30, wall = report["windows"]["30d"], report["windows"]["all"]

        def pick(w):
            return {k: w.get(k) for k in ("realized_pnl_usd", "roi", "win_rate", "token_win_rate", "tokens_closed", "avg_hold_seconds",
                                          "max_drawdown_usd", "trades_total", "reliability", "assessment")}

        rows.append({
            "chain": chain, "wallet": address, "name": wallet.name, "tracked": bool(wallet.tracked), "stored_trades": len(raw),
            "history_complete": bool(wallet.history_complete), "style": style["style"], "style_confidence": style["confidence"],
            "computed_30d": pick(w30), "computed_all": pick(wall), "provider_total_profit_usd": provider.get("total_profit_usd"),
            "early_entry_score": early.get("score"), "early_entries_scored": early.get("entries_scored"),
            "timing_score": float(timing.score) if timing and timing.score is not None else None, "timing_qualifies": bool(timing and timing.qualifies),
            "rank_score": (wb.rank_score({**w30, "reliability": w30["reliability"]}, early.get("score")) or {}).get("score"),
        })
    return rows


async def identity(session: AsyncSession, address: str, chain: str | None = None) -> dict[str, Any]:
    """Where else does this wallet appear, and which wallets share its funder? Evidence only - never a claim of common ownership."""
    chain = await wi.resolve_wallet_chain(session, address, chain)
    wallet = await wi.get_wallet(session, chain, address)
    same_address = []
    if address.lower().startswith("0x"):                                  # an EVM address is the same key on every EVM chain
        for w in (await session.scalars(select(Wallet).where(func.lower(Wallet.address) == address.lower(), Wallet.chain != chain))).all():
            same_address.append({"chain": w.chain, "address": w.address, "name": w.name, "tracked": bool(w.tracked), "last_trade_at": wi._aware(w.last_trade_at)})
    shared_funder = []
    if wallet.funded_by:
        for w in (await session.scalars(select(Wallet).where(Wallet.funded_by == wallet.funded_by, Wallet.id != wallet.id).limit(30))).all():
            shared_funder.append({"chain": w.chain, "address": w.address, "name": w.name})
    funded = [{"chain": w.chain, "address": w.address, "name": w.name} for w in (await session.scalars(
        select(Wallet).where(Wallet.funded_by == address).limit(30))).all()]
    member = await session.scalar(select(WalletClusterMember).where(WalletClusterMember.chain == chain, WalletClusterMember.wallet == address))
    return wi._json_safe({
        "chain": chain, "wallet": address, "name": wallet.name, "funded_by": wallet.funded_by, "same_address_on_other_chains": same_address,
        "wallets_with_the_same_funder": shared_funder, "wallets_this_one_funded": funded, "cluster_key": None if member is None else member.cluster_id,
        "note": ("Evidence, not proof: an identical EVM address means the same key, a shared funder or a funding transfer only suggests a common operator. "
                 "Solana and EVM wallets cannot be linked by address; links across ecosystems would need on-chain bridge data the app does not have."),
    })


def simulate(signals: list[dict[str, Any]], size_usd: float, horizon: str, cost_pct: float) -> dict[str, Any]:
    """Put a fixed amount into every signal at its recorded entry price and sell at the chosen horizon - from what the stored signals actually did.

    Assumptions (also returned): each signal gets its own ``size_usd`` (no compounding, no limit on simultaneous positions), entry at the
    stored reference price, exit at the stored horizon price, ``cost_pct`` round-trip cost, signals without an entry price or horizon price are
    NOT guessed - they are counted as ``no_data`` and shown as a worst case (a total loss of that stake)."""
    key = HORIZON_COLUMN[horizon]
    ordered = sorted(signals, key=lambda s: s["detected_at"])
    equity, curve, wins, rets = 0.0, [], 0, []
    peak, max_dd, no_data = 0.0, 0.0, 0
    for s in ordered:
        r = s.get(key)
        if r is None:
            no_data += 1
            continue
        pnl = size_usd * r
        equity += pnl
        rets.append(r)
        wins += 1 if pnl > 0 else 0
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)
        curve.append({"at": s["detected_at"], "token": s.get("token_symbol") or s["token_address"][:8], "return": round(r, 4), "pnl_usd": round(pnl, 2),
                      "equity_usd": round(equity, 2)})
    n = len(rets)
    return {
        "horizon": horizon, "size_usd": size_usd, "cost_pct": cost_pct, "signals_total": len(ordered), "positions": n, "no_data": no_data,
        "wins": wins, "win_rate": round(wins / n, 4) if n else None, "total_pnl_usd": round(equity, 2),
        "capital_deployed_usd": round(n * size_usd, 2), "return_on_capital": round(equity / (n * size_usd), 4) if n else None,
        "median_return": round(statistics.median(rets), 4) if rets else None, "best": round(max(rets), 4) if rets else None,
        "worst": round(min(rets), 4) if rets else None, "max_drawdown_usd": round(max_dd, 2),
        "worst_case_pnl_if_no_data_lost_everything_usd": round(equity - no_data * size_usd, 2),
        "curve": curve[-300:],
        "assumptions": [f"{size_usd:g} USD per signal, entry at the stored reference price, exit at the {horizon} price, {cost_pct:g}% round-trip cost deducted.",
                        "No compounding and no limit on simultaneous positions; slippage on thin tokens can be far worse than the stated cost.",
                        "Signals with no entry or horizon price are not guessed: see no_data and the worst-case line.",
                        "Past results of a small sample say little about the future. Not financial advice."],
    }


async def simulate_signals(session: AsyncSession, since: datetime, horizon: str, size_usd: float, cost_pct: float, min_level: str | None = None) -> dict[str, Any]:
    from app.analyzers.consensus import LEVELS

    rows = [signal_dict(s, cost_pct) for s in (await session.scalars(select(Signal).where(Signal.detected_at >= since))).all()]
    if min_level:
        rows = [r for r in rows if LEVELS.index(r["level"]) >= LEVELS.index(min_level)]
    return simulate(rows, size_usd, horizon, cost_pct)
