"""The good-traders database: closed positions with their outcome, and a daily profile per wallet.

Question it answers: *which wallets enter before pumps and exit before dumps, consistently enough to trust?*

* ``trader_positions`` - every closed position of a wallet (from its stored trades, FIFO per token), flagged ``pre_pump`` (the price rose >= 50 %
  within 24 h of the entry), ``pre_dump_exit`` (the price fell >= 30 % within 24 h of the exit) and ``capture_ratio`` (exit price / the top).
  Outcomes use candle extremes from the early-entry tracker when they exist, otherwise prices OBSERVED in stored trades; if neither is enough the
  flag stays NULL (unknown), and a "no" is only recorded once the 24 h window has fully passed.
* ``trader_profiles`` - one row per wallet per day: counts, rates with sample sizes, a 0-100 score, a ``qualifies`` flag; the history makes
  as-of queries possible (what did we know on that day?).
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import trader_quality as tq
from app.database.models import (
    EarlyEntry,
    SmartMoneyTrade,
    TraderPosition,
    TraderProfile,
    Wallet,
    WalletTrade,
)
from app.services.wallet_intel import _aware, _dec, trade_row_dict

LOGGER = logging.getLogger(__name__)
MIN_TRADES = 6
MATCH_SECONDS = 600
CHUNK = 300


async def observed_prices(session: AsyncSession, chain: str, tokens: list[str], since: datetime) -> dict[str, list[tuple[float, float]]]:
    """(timestamp, price) points seen in the stored smart-money and wallet trades of the given tokens."""
    out: dict[str, list[tuple[float, float]]] = {t: [] for t in tokens}
    for start in range(0, len(tokens), CHUNK):
        part = tokens[start:start + CHUNK]
        for model in (SmartMoneyTrade, WalletTrade):
            rows = await session.execute(select(model.token_address, model.traded_at, model.price_usd).where(
                model.chain == chain, model.token_address.in_(part), model.traded_at >= since, model.price_usd.is_not(None)))
            for token, at, price in rows.all():
                if price and float(price) > 0:
                    out[token].append((_aware(at).timestamp(), float(price)))
    return out


def _near(rows: list[EarlyEntry], ts: float) -> EarlyEntry | None:
    best = None
    for r in rows:
        gap = abs(_aware(r.event_at).timestamp() - ts)
        if gap <= MATCH_SECONDS and (best is None or gap < abs(_aware(best.event_at).timestamp() - ts)):
            best = r
    return best


async def refresh_wallet_positions(session: AsyncSession, wallet: Wallet, now: datetime | None = None) -> list[dict[str, Any]]:
    """Recompute and store the closed positions of one wallet; returns them merged with their outcome."""
    now = now or datetime.now(UTC)
    trades = (await session.scalars(select(WalletTrade).where(WalletTrade.chain == wallet.chain, WalletTrade.wallet == wallet.address)
                                    .order_by(WalletTrade.traded_at))).all()
    if len(trades) < MIN_TRADES:
        return []
    positions, _ = tq.positions_from_trades([trade_row_dict(t) for t in trades])
    if not positions:
        return []
    tokens = sorted({p["token"] for p in positions})
    since = datetime.fromtimestamp(min(p["opened_ts"] for p in positions) - 3600, UTC)
    series = await observed_prices(session, wallet.chain, tokens, since)
    early = (await session.scalars(select(EarlyEntry).where(EarlyEntry.chain == wallet.chain, EarlyEntry.wallet == wallet.address))).all()
    entries: dict[str, list[EarlyEntry]] = {}
    exits: dict[str, list[EarlyEntry]] = {}
    for e in early:
        (entries if e.kind == "entry" else exits).setdefault(e.token_address, []).append(e)
    stored = {(p.token_address, int(_aware(p.opened_at).timestamp())): p for p in (await session.scalars(select(TraderPosition).where(
        TraderPosition.chain == wallet.chain, TraderPosition.wallet == wallet.address))).all()}
    merged = []
    for pos in positions:
        e_in = _near(entries.get(pos["token"], []), pos["opened_ts"])
        e_out = _near(exits.get(pos["token"], []), pos["closed_ts"])
        peak = float(e_in.max_price_after) if e_in and e_in.status == "complete" and e_in.max_price_after else None
        low = float(e_out.min_price_after) if e_out and e_out.status == "complete" and e_out.min_price_after else None
        result = tq.evaluate_position(pos, series.get(pos["token"], []), now.timestamp(), peak, low, "candles")
        item = {**pos, **result}
        merged.append(item)
        key = (pos["token"], int(pos["opened_ts"]))  # whole seconds: float noise made known rows look new and hit the UNIQUE index
        row = stored.get(key)
        if row is None:
            row = TraderPosition(chain=wallet.chain, wallet=wallet.address, token_address=pos["token"],
                                 opened_at=datetime.fromtimestamp(int(pos["opened_ts"]), UTC))
            session.add(row)
            stored[key] = row
        row.token_symbol, row.closed_at = pos["symbol"], datetime.fromtimestamp(pos["closed_ts"], UTC)
        row.cost_usd, row.proceeds_usd, row.pnl_usd = _dec(pos["cost"]), _dec(pos["proceeds"]), _dec(pos["pnl"])
        row.roi = _dec(pos["roi"]) if pos["roi"] is not None else None
        row.hold_seconds = pos["hold_seconds"]
        row.entry_price = _dec(pos["entry_price"]) if pos["entry_price"] else None
        row.exit_price = _dec(pos["exit_price"]) if pos["exit_price"] else None
        row.peak_after_entry = _dec(result["peak_after_entry"]) if result["peak_after_entry"] else None
        row.min_after_exit = _dec(result["min_after_exit"]) if result["min_after_exit"] else None
        row.price_points, row.outcome_source = result["price_points"], result["outcome_source"]
        row.pre_pump, row.pre_dump_exit = result["pre_pump"], result["pre_dump_exit"]
        row.capture_ratio = _dec(result["capture_ratio"]) if result["capture_ratio"] is not None else None
        row.evaluated_at = now
    await session.commit()
    return merged


async def population(session: AsyncSession) -> dict[str, float]:
    """The average wallet's pump / dump rates from the latest stored profiles (shrinkage target)."""
    latest = (await session.scalars(select(func.max(TraderProfile.computed_on)))).first()
    if not latest:
        return dict(tq.DEFAULT_BASELINE)
    rows = (await session.scalars(select(TraderProfile).where(TraderProfile.computed_on == latest))).all()
    return tq.population_baseline([{"metrics": r.metrics} for r in rows if r.metrics and "pre_pump_entries" in r.metrics])


async def refresh_wallet(session: AsyncSession, wallet: Wallet, baseline: dict[str, float] | None = None,
                         now: datetime | None = None) -> dict[str, Any] | None:
    """Positions + today's profile for one wallet. None when the wallet has too little stored history."""
    now = now or datetime.now(UTC)
    merged = await refresh_wallet_positions(session, wallet, now)
    if not merged:
        return None
    profile = tq.build_profile(merged, baseline or await population(session), now.timestamp())
    today = now.strftime("%Y-%m-%d")
    row = await session.scalar(select(TraderProfile).where(TraderProfile.chain == wallet.chain, TraderProfile.wallet == wallet.address,
                                                          TraderProfile.computed_on == today))
    metrics = {**profile["metrics"], "components": profile["components"], "warnings": profile["warnings"]}
    if row is None:
        session.add(TraderProfile(chain=wallet.chain, wallet=wallet.address, computed_on=today, computed_at=now, score=_dec(profile["score"]) if profile["score"] is not None else None,
                                  qualifies=profile["qualifies"], positions=profile["positions"], metrics=metrics))
    else:
        row.computed_at, row.qualifies, row.positions, row.metrics = now, profile["qualifies"], profile["positions"], metrics
        row.score = _dec(profile["score"]) if profile["score"] is not None else None
    await session.commit()
    return profile


async def run_pass(session: AsyncSession, budget: int = 15, now: datetime | None = None) -> dict[str, int]:
    """Refresh the wallets whose profile is oldest (tracked wallets first). Database work only - no provider requests."""
    now = now or datetime.now(UTC)
    candidates = (await session.execute(select(WalletTrade.chain, WalletTrade.wallet).group_by(WalletTrade.chain, WalletTrade.wallet)
                                        .having(func.count() >= MIN_TRADES))).all()
    if not candidates:
        return {"wallets": 0, "profiles": 0, "qualifying": 0}
    last: dict[tuple[str, str], datetime] = {}
    for chain, wallet, at in (await session.execute(select(TraderProfile.chain, TraderProfile.wallet, func.max(TraderProfile.computed_at))
                                                    .group_by(TraderProfile.chain, TraderProfile.wallet))).all():
        last[(chain, wallet)] = _aware(at)
    tracked = {(w.chain, w.address) for w in (await session.scalars(select(Wallet).where(Wallet.tracked.is_(True)))).all()}
    oldest = datetime.min.replace(tzinfo=UTC)
    order = sorted(candidates, key=lambda c: ((c[0], c[1]) not in tracked, last.get((c[0], c[1]), oldest)))
    baseline = await population(session)
    done = qualifying = 0
    for chain, address in order[:budget]:
        wallet = await session.scalar(select(Wallet).where(Wallet.chain == chain, Wallet.address == address))
        if wallet is None:
            continue
        profile = await refresh_wallet(session, wallet, baseline, now)
        if profile is not None:
            done += 1
            qualifying += 1 if profile["qualifies"] else 0
    return {"wallets": len(candidates), "profiles": done, "qualifying": qualifying}


# ------------------------------------------------------------------ reading

def profile_dict(row: TraderProfile, name: str | None = None, tracked: bool = False) -> dict[str, Any]:
    metrics = row.metrics or {}
    return {"chain": row.chain, "wallet": row.wallet, "name": name, "tracked": tracked, "computed_on": row.computed_on,
            "score": float(row.score) if row.score is not None else None, "qualifies": bool(row.qualifies), "positions": row.positions,
            "metrics": {k: v for k, v in metrics.items() if k not in ("components", "warnings")},
            "components": metrics.get("components", {}), "warnings": metrics.get("warnings", [])}


async def good_traders(session: AsyncSession, chain: str | None = None, min_positions: int = 0, min_score: float = 0,
                       qualifies_only: bool = True, as_of: str | None = None) -> list[dict[str, Any]]:
    """Latest profile (on or before ``as_of`` YYYY-MM-DD) of every wallet, best score first."""
    latest = select(TraderProfile.chain, TraderProfile.wallet, func.max(TraderProfile.computed_on).label("day"))
    if as_of:
        latest = latest.where(TraderProfile.computed_on <= as_of)
    latest = latest.group_by(TraderProfile.chain, TraderProfile.wallet).subquery()
    query = select(TraderProfile).join(latest, (TraderProfile.chain == latest.c.chain) & (TraderProfile.wallet == latest.c.wallet)
                                       & (TraderProfile.computed_on == latest.c.day))
    if chain:
        query = query.where(TraderProfile.chain == chain)
    if qualifies_only:
        query = query.where(TraderProfile.qualifies.is_(True))
    rows = [r for r in (await session.scalars(query)).all() if r.positions >= min_positions and (float(r.score or 0) >= min_score)]
    wallets = {(w.chain, w.address): w for w in (await session.scalars(select(Wallet))).all()}
    rows.sort(key=lambda r: -(float(r.score) if r.score is not None else -1))
    return [profile_dict(r, wallets[(r.chain, r.wallet)].name if (r.chain, r.wallet) in wallets else None,
                         bool(wallets.get((r.chain, r.wallet)) and wallets[(r.chain, r.wallet)].tracked)) for r in rows]


def position_dict(p: TraderPosition) -> dict[str, Any]:
    def f(v):
        return float(v) if v is not None else None

    return {"chain": p.chain, "wallet": p.wallet, "token_address": p.token_address, "token_symbol": p.token_symbol, "opened_at": _aware(p.opened_at),
            "closed_at": _aware(p.closed_at), "hold_seconds": p.hold_seconds, "cost_usd": f(p.cost_usd), "proceeds_usd": f(p.proceeds_usd),
            "pnl_usd": f(p.pnl_usd), "roi": f(p.roi), "entry_price": f(p.entry_price), "exit_price": f(p.exit_price),
            "peak_after_entry": f(p.peak_after_entry), "min_after_exit": f(p.min_after_exit), "pre_pump": p.pre_pump, "pre_dump_exit": p.pre_dump_exit,
            "capture_ratio": f(p.capture_ratio), "outcome_source": p.outcome_source, "price_points": p.price_points}


CSV_COLUMNS = ["chain", "wallet", "name", "score", "qualifies", "positions", "win_rate", "net_pnl_usd", "pre_pump_rate", "pre_pump_rate_lower_bound",
               "entries_judged", "pre_dump_rate", "pre_dump_rate_lower_bound", "exits_judged", "avg_capture_ratio", "median_hold_seconds", "computed_on"]


def to_csv(rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        m = r["metrics"]
        writer.writerow([r["chain"], r["wallet"], r.get("name") or "", r["score"], r["qualifies"], r["positions"], m.get("win_rate"), m.get("net_pnl_usd"),
                         m.get("pre_pump_rate"), m.get("pre_pump_rate_lower_bound"), m.get("entries_judged"), m.get("pre_dump_rate"),
                         m.get("pre_dump_rate_lower_bound"), m.get("exits_judged"), m.get("avg_capture_ratio"), m.get("median_hold_seconds"), r["computed_on"]])
    return buffer.getvalue()

