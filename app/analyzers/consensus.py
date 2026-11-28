"""Smart-money consensus for one token (pure functions, no I/O).

Consensus asks "how many INDEPENDENT, credible wallets agree on this token?":

* wallets in the same cluster (shared funder, co-buying, direct transfers) count as ONE vote;
* every wallet's vote is weighted by its stored track record (``wallet_weight``); wallets without a track
  record weigh a neutral 1.0 and are reported as ``unrated_wallets`` - never silently trusted;
* the score is additive and every point carries its reason.

``now`` is a parameter and only trades at or before it are read, so the same function can be replayed in the
past for backtesting without look-ahead (the caller must also pass weights computed as of that time).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

LEVELS = ("none", "weak", "moderate", "strong", "very_strong")
MIN_TRADE_USD = 50.0


def wallet_weight(assessment: str | None, reliability: str | None, early_score: float | None) -> float | None:
    """0.5 .. 1.5 from a wallet's computed track record; ``None`` when nothing reliable is known."""
    if assessment in (None, "insufficient_data") and early_score is None:
        return None
    weight = 1.0
    if assessment == "profitable":
        weight += 0.25 if reliability != "partial" else 0.15
    elif assessment == "unprofitable":
        weight -= 0.4
    if early_score is not None:
        weight += 0.2 if early_score >= 70 else -0.1 if early_score < 35 else 0.0
    return round(min(1.5, max(0.5, weight)), 3)


def _level(score: float, independent: int) -> str:
    if independent < 1 or score < 20:
        return "none" if independent < 1 else "weak"
    if independent < 2:
        return "weak"
    if score >= 80 and independent >= 4:
        return "very_strong"
    if score >= 60 and independent >= 3:
        return "strong"
    if score >= 40:
        return "moderate"
    return "weak"


def compute_consensus(
    trades: list[dict[str, Any]],
    now: datetime,
    window_hours: float = 24,
    weights: dict[str, float | None] | None = None,
    cluster_of: dict[str, str | None] | None = None,
    min_trade_usd: float = MIN_TRADE_USD,
) -> dict[str, Any]:
    """``trades``: stored smart-money trades of ONE token (dicts with wallet, side, amount_usd, traded_at,
    is_open_or_close). Only trades inside ``(now - window, now]`` are used."""
    weights = weights or {}
    cluster_of = cluster_of or {}
    start = now - timedelta(hours=window_hours)
    rows = [t for t in trades if start < t["traded_at"] <= now and (t.get("amount_usd") or 0) >= min_trade_usd]
    buys = [t for t in rows if t["side"] == "buy"]
    sells = [t for t in rows if t["side"] == "sell"]

    def voter(wallet: str) -> str:
        return cluster_of.get(wallet) or f"w:{wallet}"

    def weight(wallet: str) -> float:
        value = weights.get(wallet)
        return 1.0 if value is None else value

    buy_usd = sum(t["amount_usd"] for t in buys)
    sell_usd = sum(t["amount_usd"] for t in sells)
    buyer_wallets = {t["wallet"] for t in buys}
    seller_wallets = {t["wallet"] for t in sells}
    # one vote per cluster (the strongest member's weight), one per lone wallet
    buy_votes: dict[str, float] = {}
    for w in buyer_wallets:
        buy_votes[voter(w)] = max(buy_votes.get(voter(w), 0.0), weight(w))
    sell_votes: dict[str, float] = {}
    for w in seller_wallets - buyer_wallets:  # a wallet that both bought and sold in the window is net-buying below
        sell_votes[voter(w)] = max(sell_votes.get(voter(w), 0.0), weight(w))
    flows: dict[str, float] = defaultdict(float)
    for t in rows:
        flows[t["wallet"]] += t["amount_usd"] if t["side"] == "buy" else -t["amount_usd"]
    net_buyers = {w for w, v in flows.items() if v > 0}
    exits = {t["wallet"] for t in sells if t.get("is_open_or_close") == 1}

    independent = len({voter(w) for w in net_buyers})
    weighted = sum(buy_votes[voter(w)] for w in {voter(x): x for x in net_buyers}.values()) if net_buyers else 0.0
    sell_weighted = sum(sell_votes.values())
    agreement = weighted / (weighted + sell_weighted) if weighted + sell_weighted else None
    moved = buy_usd + sell_usd
    pressure = (buy_usd - sell_usd) / moved if moved else None
    buy_times = sorted(t["traded_at"] for t in buys)
    spread_h = (buy_times[-1] - buy_times[0]).total_seconds() / 3600 if len(buy_times) > 1 else 0.0
    last_buy_age_h = (now - buy_times[-1]).total_seconds() / 3600 if buy_times else None
    by_wallet_buy: dict[str, float] = defaultdict(float)
    for t in buys:
        by_wallet_buy[t["wallet"]] += t["amount_usd"]
    top_share = max(by_wallet_buy.values()) / buy_usd if buy_usd else None
    unrated = sorted(w for w in net_buyers if weights.get(w) is None)

    score, reasons = 0.0, []

    def add(points: float, text: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"{points:+.0f} {text}")

    if independent:
        add(min(40.0, 10.0 * weighted), f"{independent} independent net-buying voter(s), weighted {weighted:.1f}")
    if agreement is not None and independent:
        add(round(25 * agreement, 1), f"{agreement:.0%} of weighted votes are buyers")
    if pressure is not None and pressure > 0:
        add(round(15 * pressure, 1), f"net buying pressure {pressure:.0%} of volume")
    if last_buy_age_h is not None and independent:
        if last_buy_age_h <= window_hours * 0.25:
            add(10, f"latest buy {last_buy_age_h:.1f}h ago (fresh)")
        elif last_buy_age_h <= window_hours * 0.6:
            add(5, f"latest buy {last_buy_age_h:.1f}h ago")
    if independent >= 3 and spread_h >= 0.25:
        add(10, f"buys spread over {spread_h:.1f}h, not a single burst")
    if top_share is not None and top_share > 0.7 and independent >= 2:
        add(-10, f"one wallet is {top_share:.0%} of all buy volume")
    if exits:
        add(-min(20.0, 5.0 * len(exits)), f"{len(exits)} wallet(s) fully exited")
    score = round(max(0.0, min(100.0, score)), 1)
    caveats = []
    if len(rows) < len(trades):
        caveats.append("Trades outside the window or below the minimum size were ignored.")
    if unrated:
        caveats.append(f"{len(unrated)} buying wallet(s) have no reliable track record and count as neutral.")
    if not rows:
        caveats.append("No stored smart-money trades in this window.")
    return {
        "window_hours": window_hours, "as_of": now, "score": score, "level": _level(score, independent),
        "independent_buyers": independent, "buyer_wallets": len(net_buyers), "seller_wallets": len(seller_wallets),
        "weighted_votes": round(weighted, 3), "agreement": None if agreement is None else round(agreement, 4),
        "buy_usd": round(buy_usd, 2), "sell_usd": round(sell_usd, 2),
        "net_pressure": None if pressure is None else round(pressure, 4),
        "exited_wallets": sorted(exits), "unrated_wallets": unrated, "buyer_list": sorted(net_buyers),
        "clustered_wallets": sorted(w for w in net_buyers if cluster_of.get(w)),
        "first_buy_at": buy_times[0] if buy_times else None, "last_buy_at": buy_times[-1] if buy_times else None,
        "reasons": reasons, "caveats": caveats,
    }
