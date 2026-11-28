"""Separate real trades from fake or meaningless ones (pure functions).

A trade is hidden (with a stated reason) when it is:

* ``wash_trader``  - made by a wallet GMGN tags as a wash trader;
* ``round_trip``   - the same wallet bought and sold the same token within 2 minutes for nearly the same amount (volume
                     painting: no position was ever taken);
* ``price_outlier``- its price is more than 10x above or below the token's median price (a bad print / manipulation);
* ``missing_data`` - no usable USD value or price;
* ``duplicate``    - the same transaction reported twice;
* ``dust``         - below the minimum size (only when a minimum is given).

Nothing is deleted: the stored data is untouched and the API can show what was filtered and why.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Any

ROUND_TRIP_SECONDS = 120
ROUND_TRIP_TOLERANCE = 0.20
OUTLIER_FACTOR = 10.0
MIN_PRICED_FOR_OUTLIER = 5
FAKE_TAGS = {"wash_trader"}


def _usd(trade: dict[str, Any]) -> float | None:
    value = trade.get("amount_usd")
    return float(value) if value is not None else None


def classify(trades: list[dict[str, Any]], min_usd: float = 0.0) -> list[list[str]]:
    """Reasons per trade, in the order of ``trades`` (an empty list = a real trade). Trades may be of several tokens."""
    reasons: list[list[str]] = [[] for _ in trades]
    by_token: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, t in enumerate(trades):
        by_token[(t.get("chain") or "", str(t.get("token_address") or "").lower())].append(i)
        tags = {str(x).lower() for x in (t.get("wallet_tags") or [])}
        if tags & FAKE_TAGS:
            reasons[i].append("wash_trader")
        usd, price = _usd(t), t.get("price_usd")
        if (usd is None or usd <= 0) and not price:
            reasons[i].append("missing_data")
        elif min_usd and usd is not None and usd < min_usd:
            reasons[i].append("dust")

    for indexes in by_token.values():
        seen: set[tuple] = set()
        for i in indexes:                                           # duplicates (same tx, wallet, side)
            t = trades[i]
            key = (t.get("tx_hash"), t.get("wallet"), t.get("side"))
            if t.get("tx_hash"):
                if key in seen:
                    reasons[i].append("duplicate")
                seen.add(key)
        prices = [float(trades[i]["price_usd"]) for i in indexes if trades[i].get("price_usd")]
        if len(prices) >= MIN_PRICED_FOR_OUTLIER:
            median = statistics.median(prices)
            for i in indexes:
                p = trades[i].get("price_usd")
                if p and median > 0 and (float(p) > median * OUTLIER_FACTOR or float(p) < median / OUTLIER_FACTOR):
                    reasons[i].append("price_outlier")
        per_wallet: dict[str, list[int]] = defaultdict(list)
        for i in indexes:
            per_wallet[trades[i].get("wallet") or ""].append(i)
        for wallet_indexes in per_wallet.values():
            buys = [i for i in wallet_indexes if trades[i].get("side") == "buy"]
            sells = [i for i in wallet_indexes if trades[i].get("side") == "sell"]
            for b in buys:
                for s in sells:
                    gap = abs((trades[s]["traded_at"] - trades[b]["traded_at"]).total_seconds())
                    ub, us = _usd(trades[b]), _usd(trades[s])
                    if gap <= ROUND_TRIP_SECONDS and ub and us and abs(ub - us) <= ROUND_TRIP_TOLERANCE * max(ub, us):
                        for i in (b, s):
                            if "round_trip" not in reasons[i]:
                                reasons[i].append("round_trip")
    return reasons


def split(trades: list[dict[str, Any]], min_usd: float = 0.0) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Counter]:
    """(real trades, filtered trades each with ``filtered_reasons``, count per reason)."""
    reasons = classify(trades, min_usd)
    real = [t for t, r in zip(trades, reasons, strict=True) if not r]
    filtered = [{**t, "filtered_reasons": r} for t, r in zip(trades, reasons, strict=True) if r]
    counts: Counter = Counter(reason for item in filtered for reason in item["filtered_reasons"])
    return real, filtered, counts


def real_only(trades: list[dict[str, Any]], min_usd: float = 0.0) -> list[dict[str, Any]]:
    return split(trades, min_usd)[0]


def summarize(real: list[dict[str, Any]], filtered: list[dict[str, Any]], counts: Counter) -> dict[str, Any]:
    buys = [t for t in real if t["side"] == "buy"]
    sells = [t for t in real if t["side"] == "sell"]
    buy_usd = sum(_usd(t) or 0 for t in buys)
    sell_usd = sum(_usd(t) or 0 for t in sells)
    return {
        "real_trades": len(real), "buys": len(buys), "sells": len(sells), "buy_usd": round(buy_usd, 2), "sell_usd": round(sell_usd, 2),
        "net_usd": round(buy_usd - sell_usd, 2), "unique_buyers": len({t["wallet"] for t in buys}), "unique_sellers": len({t["wallet"] for t in sells}),
        "hidden_trades": len(filtered), "hidden_by_reason": dict(counts),
    }
