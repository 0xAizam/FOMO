"""Token history: the worker records price / liquidity / holders of the tokens it ranks, so liquidity removal and holder growth can be detected.

Snapshots are stored at most once per token per ``MIN_GAP`` and kept ``RETENTION_DAYS`` days.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import token_history as th
from app.database.models import TokenSnapshot
from app.services.smart_money import load_snapshot
from app.services.wallet_intel import _aware, _dec

LOGGER = logging.getLogger(__name__)
MIN_GAP = timedelta(minutes=10)
RETENTION_DAYS = 14
MAX_PER_PASS = 200


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def record_snapshots(session: AsyncSession, rows: list[dict[str, Any]], source: str = "hot_tokens", now: datetime | None = None) -> int:
    """Store one snapshot per token (if the last one is older than MIN_GAP). Returns how many rows were added."""
    now = now or datetime.now(UTC)
    rows = [r for r in rows if r.get("chain") and r.get("address")][:MAX_PER_PASS]
    if not rows:
        return 0
    addresses = [r["address"] for r in rows]
    last = {(c, a.lower()): _aware(at) for c, a, at in (await session.execute(
        select(TokenSnapshot.chain, TokenSnapshot.token_address, func.max(TokenSnapshot.at))
        .where(TokenSnapshot.token_address.in_(addresses)).group_by(TokenSnapshot.chain, TokenSnapshot.token_address))).all()}
    added = 0
    for r in rows:
        key = (r["chain"], r["address"].lower())
        if key in last and now - last[key] < MIN_GAP:
            continue
        values = {"price": _num(r.get("price_usd")), "mcap": _num(r.get("market_cap_usd")), "liq": _num(r.get("liquidity_usd")),
                  "vol": _num(r.get("volume_usd")), "holders": r.get("holders") if isinstance(r.get("holders"), int) else None}
        if all(v is None for v in values.values()):
            continue
        session.add(TokenSnapshot(chain=r["chain"], token_address=r["address"], at=now, price_usd=_dec(values["price"]) if values["price"] else None,
                                  market_cap_usd=_dec(values["mcap"]) if values["mcap"] is not None else None,
                                  liquidity_usd=_dec(values["liq"]) if values["liq"] is not None else None,
                                  volume_usd=_dec(values["vol"]) if values["vol"] is not None else None, holders=values["holders"], source=source))
        added += 1
    await session.commit()
    return added


async def record_from_hot_list(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    rows, _ = await load_snapshot(session, "hot_tokens")
    added = await record_snapshots(session, list(rows or []), "hot_tokens", now)
    cutoff = (now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)
    removed = (await session.execute(delete(TokenSnapshot).where(TokenSnapshot.at < cutoff))).rowcount or 0
    await session.commit()
    return {"added": added, "pruned": removed}


def snapshot_dict(s: TokenSnapshot) -> dict[str, Any]:
    def f(v):
        return float(v) if v is not None else None

    return {"at": _aware(s.at), "price_usd": f(s.price_usd), "market_cap_usd": f(s.market_cap_usd), "liquidity_usd": f(s.liquidity_usd),
            "volume_usd": f(s.volume_usd), "holders": s.holders, "source": s.source}


async def history(session: AsyncSession, chain: str | None, address: str, hours: float = 48, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(UTC)
    query = select(TokenSnapshot).where(func.lower(TokenSnapshot.token_address) == address.lower(), TokenSnapshot.at >= now - timedelta(hours=hours))
    if chain:
        query = query.where(TokenSnapshot.chain == chain)
    return [snapshot_dict(s) for s in (await session.scalars(query.order_by(TokenSnapshot.at))).all()]


async def analysis(session: AsyncSession, chain: str | None, address: str, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    return th.summary(await history(session, chain, address, 48, now), now)


async def liquidity_drops(session: AsyncSession, since: datetime, now: datetime | None = None) -> list[dict[str, Any]]:
    """Tokens whose liquidity fell >= 30 % from the 24h peak, judged on snapshots taken after ``since`` (used by the alert rules)."""
    now = now or datetime.now(UTC)
    rows = (await session.scalars(select(TokenSnapshot).where(TokenSnapshot.at >= now - timedelta(hours=24), TokenSnapshot.liquidity_usd.is_not(None))
                                  .order_by(TokenSnapshot.at))).all()
    per: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in rows:
        per.setdefault((s.chain, s.token_address), []).append(snapshot_dict(s))
    out = []
    for (chain, token), snaps in per.items():
        verdict = th.liquidity_removal(snaps, now)
        if verdict["status"] in ("confirmed", "potential") and snaps[-1]["at"] >= since:
            out.append({"chain": chain, "token": token, **verdict, "latest_at": snaps[-1]["at"]})
    return out
