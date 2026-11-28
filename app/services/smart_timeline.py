"""Smart Money Activity Timeline for one token, built from the permanently stored trades.

Per time bucket: how many smart/KOL wallets bought and sold, how much money moved, which wallets are NEW
(their first stored buy of this token), which wallets fully exited, and whether the bucket was a buying
cluster. Dollar figures are the provider's USD value of each trade; wallet "balance changes" are net USD
flows (token quantities are not stored for the smart-money feed, so none are invented).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import trade_quality
from app.database.models import SmartMoneyTrade
from app.services.smart_money import trade_to_dict

# window -> (minutes, bucket minutes)
WINDOWS: dict[str, tuple[int, int]] = {
    "1h": (60, 5), "6h": (360, 30), "24h": (1440, 60), "7d": (10_080, 360), "30d": (43_200, 1440),
}


def build_timeline(
    trades: list[dict[str, Any]], window: str, now: datetime | None = None, cluster_min: int = 3,
) -> dict[str, Any]:
    """``trades`` = EVERY stored trade of the token (first-seen detection needs the whole history)."""
    minutes, bucket_minutes = WINDOWS[window]
    now = now or datetime.now(UTC)
    start = now - timedelta(minutes=minutes)
    ordered = sorted(trades, key=lambda t: t["traded_at"])
    first_buy: dict[str, datetime] = {}
    for t in ordered:
        if t["side"] == "buy" and t["wallet"] not in first_buy:
            first_buy[t["wallet"]] = t["traded_at"]

    step = timedelta(minutes=bucket_minutes)
    count = minutes // bucket_minutes
    buckets = [{
        "start": start + i * step, "end": start + (i + 1) * step, "buys": 0, "sells": 0, "buy_usd": 0.0, "sell_usd": 0.0,
        "_buyers": set(), "_sellers": set(), "_new": set(), "_exits": set(),
    } for i in range(count)]
    wallets: dict[str, dict[str, Any]] = defaultdict(lambda: {"buy_usd": 0.0, "sell_usd": 0.0, "trades": 0, "first": None, "last": None})
    for t in ordered:
        at = t["traded_at"]
        if at < start or at > now:
            continue
        idx = min(int((at - start) / step), count - 1)
        b, usd = buckets[idx], t.get("amount_usd") or 0.0
        w = wallets[t["wallet"]]
        w["trades"] += 1
        w["first"] = w["first"] or at
        w["last"] = at
        if t["side"] == "buy":
            b["buys"] += 1
            b["buy_usd"] += usd
            b["_buyers"].add(t["wallet"])
            w["buy_usd"] += usd
            if first_buy.get(t["wallet"]) == at:
                b["_new"].add(t["wallet"])
        else:
            b["sells"] += 1
            b["sell_usd"] += usd
            b["_sellers"].add(t["wallet"])
            w["sell_usd"] += usd
            if t.get("is_open_or_close") == 1:
                b["_exits"].add(t["wallet"])

    out_buckets = []
    for b in buckets:
        out_buckets.append({
            "start": b["start"], "end": b["end"], "buys": b["buys"], "sells": b["sells"],
            "buyers": len(b["_buyers"]), "sellers": len(b["_sellers"]),
            "buy_usd": round(b["buy_usd"], 2), "sell_usd": round(b["sell_usd"], 2),
            "net_usd": round(b["buy_usd"] - b["sell_usd"], 2),
            "new_buyers": sorted(b["_new"]), "exits": sorted(b["_exits"]),
            "buy_cluster": len(b["_buyers"]) >= cluster_min,
        })
    buy_usd = sum(b["buy_usd"] for b in out_buckets)
    sell_usd = sum(b["sell_usd"] for b in out_buckets)
    buyers = {w for b in buckets for w in b["_buyers"]}
    sellers = {w for b in buckets for w in b["_sellers"]}
    new_entrants = sorted({w for b in buckets for w in b["_new"]})
    exited = sorted({w for b in buckets for w in b["_exits"]})
    moved = buy_usd + sell_usd
    balance_changes = sorted(
        ({"wallet": a, "net_usd": round(v["buy_usd"] - v["sell_usd"], 2), "bought_usd": round(v["buy_usd"], 2),
          "sold_usd": round(v["sell_usd"], 2), "trades": v["trades"], "first_trade_at": v["first"], "last_trade_at": v["last"]}
         for a, v in wallets.items()),
        key=lambda r: -abs(r["net_usd"]),
    )
    return {
        "window": window, "bucket_minutes": bucket_minutes, "from": start, "to": now,
        "history_starts_at": ordered[0]["traded_at"] if ordered else None,
        "summary": {
            "unique_buyers": len(buyers), "unique_sellers": len(sellers),
            "buy_usd": round(buy_usd, 2), "sell_usd": round(sell_usd, 2), "net_inflow_usd": round(buy_usd - sell_usd, 2),
            "net_pressure": round((buy_usd - sell_usd) / moved, 4) if moved else None,
            "new_entrants": len(new_entrants), "exits": len(exited), "buy_clusters": sum(1 for b in out_buckets if b["buy_cluster"]),
        },
        "new_entrants": new_entrants, "exited_wallets": exited,
        "buckets": out_buckets, "wallet_balance_changes": balance_changes[:50],
    }


async def token_timeline(
    session: AsyncSession, chain: str | None, token: str, window: str, cluster_min: int = 3,
) -> dict[str, Any]:
    query = select(SmartMoneyTrade).where(func.lower(SmartMoneyTrade.token_address) == token.lower())
    if chain:
        query = query.where(SmartMoneyTrade.chain == chain)
    rows = (await session.scalars(query)).all()
    chains = sorted({r.chain for r in rows})
    if len(chains) > 1:
        raise ValueError(f"this address has smart-money trades on several chains ({', '.join(chains)}): pass ?chain=")
    trades = trade_quality.real_only([trade_to_dict(r) for r in rows])
    result = build_timeline(trades, window, cluster_min=cluster_min)
    result["chain"] = chains[0] if chains else chain
    result["token_address"] = token
    result["symbol"] = next((t["token_symbol"] for t in trades if t.get("token_symbol")), None)
    return result
